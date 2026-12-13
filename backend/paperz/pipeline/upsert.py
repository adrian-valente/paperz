"""Upsert and merge of paper rows (design §4.1 "Deduplication").

- :func:`upsert_paper` inserts a :class:`SourcePaper` as a new ``papers`` row, or updates the
  existing row found by :func:`~paperz.pipeline.dedup.find_existing`. It **never overwrites a
  non-empty field** — it only fills empty ones — and records the source of every field it sets
  in ``papers.field_sources`` (design §13.1), with one exception: metadata read off the paper's
  own landing page (``landing_page``) is replaced by a later catalogue or human record (see
  :func:`_outranks`); human edits are never overwritten. Insertion is race-safe: the INSERT carries
  ``ON CONFLICT DO NOTHING``, so when the API and the worker insert the same DOI concurrently,
  the loser re-reads the winner's row and updates that instead.
- :func:`merge_papers` folds a duplicate row (``drop``) into another (``keep``): every foreign
  key pointing at ``papers`` is repointed (introspected from the models), citations are
  de-duplicated per (citing, cited) pair, self-citations created by the merge are removed, the
  two open ``queue_items`` become one (max priority), the dropped paper's external
  IDs are written to ``paper_aliases`` so they still resolve, and ``keep`` ORs the ``in_library``
  flag.
"""

import asyncio
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from sqlalchemy import delete, func, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, QueueItemState, SourceName
from paperz.contracts.sources import FieldSources, IdKind, SourceAuthor, SourcePaper
from paperz.models import Base
from paperz.models.enums import artifact_kind, source_name
from paperz.models.papers import Artifact, Author, Citation, Paper, PaperAlias, PaperAuthor
from paperz.models.queue import QueueItem
from paperz.models.users import UserPaperState
from paperz.pipeline.citation_keys import ensure_citation_key
from paperz.pipeline.dedup import ID_COLUMNS, find_existing, normalize_title

__all__ = [
    "UpsertConflictError",
    "UpsertResult",
    "identifier_lock_key",
    "landing_url_lock_key",
    "merge_papers",
    "normalize_url",
    "paper_by_landing_url",
    "paper_foreign_keys",
    "upsert_paper",
]

#: Scalar ``papers`` columns :func:`upsert_paper` fills (never overwrites, except
#: ``landing_page`` values replaced by a catalogue or human record, see :func:`_outranks`).
_SCALAR_FIELDS = ("title", "abstract", "year", "venue", "publication_date")

#: The sources whose records replace metadata read off a paper's own landing page: the catalogues,
#: and a human-provided record.
_REPLACES_LANDING_PAGE = frozenset(
    {
        SourceName.HUMAN,
        SourceName.S2,
        SourceName.CROSSREF,
        SourceName.DATACITE,
        SourceName.ARXIV,
        SourceName.BIORXIV,
        SourceName.PUBMED,
    }
)


def _outranks(incoming: SourceName, current: SourceName | None) -> bool:
    """Whether an incoming ``source`` may overwrite a field currently attributed to ``current``.

    The one exception to the fill-only rule: a value read off the paper's own landing page
    (``landing_page``, the weakest source, used only when no catalogue knew the paper) is replaced
    by a later **catalogue** or **human** record. Every other value is kept: catalogue values
    among themselves (first source wins), metadata parsed from PDFs (``regex_extracted`` — GROBID
    references must never overwrite a catalogue title), human edits, and legacy rows without
    recorded provenance.
    """
    return current == SourceName.LANDING_PAGE and incoming in _REPLACES_LANDING_PAGE


#: How often to re-read after a lost insert race, and how long to wait between attempts.
_RACE_REREAD_ATTEMPTS = 20
_RACE_REREAD_DELAY_S = 0.05

#: Prefix of the transaction-scoped advisory-lock keys serializing upserts of one paper.
_LOCK_PREFIX = "paperz:upsert"

#: Default ports dropped by :func:`normalize_url` (per scheme).
_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_url(url: str) -> str:
    """Canonical form of a landing URL, so lookups and stored artifacts agree despite
    case/port/trailing-slash/fragment differences: scheme and host lowercased, default port
    (80/``http``, 443/``https``) dropped, a trailing slash on the path dropped, and the
    fragment removed. Query strings are kept verbatim (their order is significant)."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    host = (parts.hostname or "").lower()
    netloc = host
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        netloc = f"{host}:{port}"
    if parts.username is not None:
        userinfo = parts.username
        if parts.password is not None:
            userinfo = f"{userinfo}:{parts.password}"
        netloc = f"{userinfo}@{netloc}"
    path = parts.path
    if path == "/":
        path = ""
    elif path.endswith("/"):
        path = path[:-1]
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def identifier_lock_key(kind: IdKind, value: str) -> str:
    """The advisory-lock key serializing work on one external identifier."""
    return f"{_LOCK_PREFIX}:id:{kind}:{value}"


def landing_url_lock_key(url: str) -> str:
    """The advisory-lock key serializing work on one landing URL (normalized first, so
    equivalent URLs share a lock)."""
    return f"{_LOCK_PREFIX}:landing_url:{normalize_url(url)}"


async def paper_by_landing_url(session: AsyncSession, url: str) -> Paper | None:
    """The paper that carries ``url`` (normalized) as a ``landing_url`` artifact, if any —
    the dedup surface for publisher URLs, which carry no external ID until the resolve step
    reads the page's meta tags."""
    result = await session.execute(
        select(Paper)
        .join(Artifact, Artifact.paper_id == Paper.id)
        .where(Artifact.kind == ArtifactKind.LANDING_URL, Artifact.url == normalize_url(url))
    )
    return result.scalars().first()


class UpsertConflictError(RuntimeError):
    """The insert lost a race and the winning row could not be re-read (should not happen:
    the conflict is on an external ID the source itself carries)."""


@dataclass
class UpsertResult:
    paper: Paper
    created: bool


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value == "")


def _normalize_author_name(name: str) -> str:
    return " ".join(name.split()).lower()


_ORCID_RE = re.compile(r"(\d{4}-\d{4}-\d{4}-\d{3}[\dX])", re.IGNORECASE)


def normalize_orcid(value: str | None) -> str | None:
    """Bare ``0000-0002-1825-009X`` form of an ORCID, or None if ``value`` holds none.

    Sources differ: Crossref sends ``http://orcid.org/0000-...``, others the bare form.
    """
    if not value:
        return None
    match = _ORCID_RE.search(value)
    return match.group(1).upper() if match else None


async def _acquire_upsert_locks(session: AsyncSession, source: SourcePaper) -> None:
    """Take transaction-scoped advisory locks for everything that identifies this paper.

    External IDs have unique indexes, but a **title-only** source has nothing to serialize on:
    two sessions that both ran ``find_existing`` before either committed would both insert and
    create two rows for one paper. A **URL-only** source (a publisher landing page
    placeholder) is the same problem: ``artifacts`` has no unique constraint on the URL, so the
    landing URL gets its own lock key. Locking on the normalized title (and on each external ID
    and the landing URL) before ``find_existing`` makes the loser wait for the winner's commit,
    so its lookup then sees the winner's row. Keys are taken in sorted order so all sessions
    acquire them in the same order (no deadlocks); ``pg_advisory_xact_lock`` releases them at
    commit/rollback.
    """
    keys = [identifier_lock_key(i.kind, i.value) for i in source.ids.identifiers()]
    if source.title:
        keys.append(f"{_LOCK_PREFIX}:title:{normalize_title(source.title)}")
    if source.landing_url:
        keys.append(landing_url_lock_key(source.landing_url))
    for key in sorted(keys):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": key},
        )


def _apply_ingest_metadata(
    paper: Paper,
    *,
    added_by: UUID | None,
    discovered_from: UUID | None,
    in_library: bool | None,
) -> None:
    """Record who/what ingested the paper onto an existing row (design §6.1: every ingested
    paper records ``added_by``; a paper the user added to the library is ``in_library``). Never
    demotes: ``in_library`` is OR-ed, the other two fill only NULL fields."""
    if added_by is not None and paper.added_by is None:
        paper.added_by = added_by
    if discovered_from is not None and paper.discovered_from is None:
        paper.discovered_from = discovered_from
    if in_library:
        paper.in_library = True


# --------------------------------------------------------------------------- upsert


async def _find_existing(session: AsyncSession, source: SourcePaper) -> Paper | None:
    """``find_existing`` plus the landing-URL surface: a source that only carries a landing
    URL (a publisher-URL placeholder) dedups against the ``landing_url`` artifacts."""
    existing = await find_existing(session, source)
    if existing is None and source.landing_url is not None:
        existing = await paper_by_landing_url(session, source.landing_url)
    return existing


async def upsert_paper(
    session: AsyncSession,
    source: SourcePaper,
    *,
    added_by: UUID | None = None,
    discovered_from: UUID | None = None,
    in_library: bool | None = None,
) -> UpsertResult:
    """Insert ``source`` as a new paper, or fill the existing matching paper.

    Returns the paper and whether it was created by this call. Concurrent inserts of the same
    paper (API request vs. worker) are safe: transaction-scoped advisory locks on the external
    IDs, the landing URL and the normalized title serialize the lookup (so title-only and
    URL-only duplicates cannot both insert), and the INSERT itself uses ``ON CONFLICT DO
    NOTHING`` with a re-read of the winner's row as a backstop.
    """
    await _acquire_upsert_locks(session, source)
    existing = await _find_existing(session, source)
    if existing is not None:
        _apply_ingest_metadata(
            existing,
            added_by=added_by,
            discovered_from=discovered_from,
            in_library=in_library,
        )
        paper = await _apply_source(session, existing, source)
        await session.flush()
        return UpsertResult(paper=paper, created=False)

    values: dict[str, Any] = {}
    field_sources: FieldSources = {}
    for field in _SCALAR_FIELDS:
        value = getattr(source, field)
        if value is not None:
            values[field] = value
            field_sources[field] = source.source
    for kind, column in ID_COLUMNS.items():
        value = getattr(source.ids, ID_COLUMNS[kind])
        if value is not None:
            values[column] = value
            field_sources[column] = source.source
    if field_sources:
        values["field_sources"] = field_sources
    if added_by is not None:
        values["added_by"] = added_by
    if discovered_from is not None:
        values["discovered_from"] = discovered_from
    if in_library is not None:
        values["in_library"] = in_library

    stmt = pg_insert(Paper).values(**values).on_conflict_do_nothing().returning(Paper.id)
    row = (await session.execute(stmt)).first()
    if row is None:
        # A concurrent transaction inserted a conflicting unique value (an external ID of
        # this very source) first. ON CONFLICT DO NOTHING skipped our row; re-read the winner.
        paper = await _wait_for_existing(session, source)
        # The losing session's ingest metadata must still land on the surviving row.
        _apply_ingest_metadata(
            paper,
            added_by=added_by,
            discovered_from=discovered_from,
            in_library=in_library,
        )
        paper = await _apply_source(session, paper, source)
        await session.flush()
        return UpsertResult(paper=paper, created=False)

    loaded = await session.get(Paper, row[0])
    assert loaded is not None  # the row was just inserted in this transaction
    paper = await _apply_source(session, loaded, source)
    await session.flush()
    return UpsertResult(paper=paper, created=True)


async def _wait_for_existing(session: AsyncSession, source: SourcePaper) -> Paper:
    for _ in range(_RACE_REREAD_ATTEMPTS):
        paper = await _find_existing(session, source)
        if paper is not None:
            return paper
        await asyncio.sleep(_RACE_REREAD_DELAY_S)
    raise UpsertConflictError(
        f"upsert lost an insert race but no matching row is visible: {source.ids!r}"
    )


async def _owner_of_id(
    session: AsyncSession, kind: IdKind, value: str, *, exclude: UUID
) -> Paper | None:
    column = getattr(Paper, ID_COLUMNS[kind])
    stmt = select(Paper).where(column == value, Paper.id != exclude)
    return (await session.execute(stmt)).scalar_one_or_none()


async def _apply_source(session: AsyncSession, paper: Paper, source: SourcePaper) -> Paper:
    """Fill ``paper``'s empty fields from ``source``, merge authors, add the landing artifact.

    Never overwrites a non-empty field, except ``landing_page`` values replaced by a catalogue or
    human record (:func:`_outranks`); every field it sets is recorded in
    ``field_sources`` with ``source.source``.

    Concurrency note: a savepoint rollback expires the ORM instance, so ``paper.id`` is read
    once into a local up front and every post-``IntegrityError`` path only writes attributes or
    passes the id (never reads an expired attribute, which would raise ``MissingGreenlet``).
    """
    paper_id = paper.id
    field_sources: FieldSources = dict(paper.field_sources or {})

    for field in _SCALAR_FIELDS:
        value = getattr(source, field)
        if value is None:
            continue
        if _is_empty(getattr(paper, field)) or _outranks(source.source, field_sources.get(field)):
            setattr(paper, field, value)
            field_sources[field] = source.source

    # External IDs: claim each missing one. If another paper already owns it, that paper is a
    # duplicate of this one — merge it in (its IDs land on this paper / in paper_aliases).
    for kind, column in ID_COLUMNS.items():
        value = getattr(source.ids, ID_COLUMNS[kind])
        if value is None or getattr(paper, column) is not None:
            continue
        owner = await _owner_of_id(session, kind, value, exclude=paper_id)
        if owner is None:
            # Flush pending changes first: a savepoint rollback undoes everything flushed
            # inside it, so the savepoint must contain only the ID write.
            await session.flush()
            try:
                async with session.begin_nested():
                    setattr(paper, column, value)
                    await session.flush()
                field_sources[column] = source.source
            except IntegrityError:
                # Raced with a concurrent insert of the same ID: the owner is now visible.
                # The savepoint rollback does not restore Python attributes, so reset first.
                setattr(paper, column, None)
                owner = await _owner_of_id(session, kind, value, exclude=paper_id)
                if owner is None:
                    raise
                paper = await merge_papers(session, keep=paper_id, drop=owner)
                field_sources = dict(paper.field_sources or {})
        else:
            paper = await merge_papers(session, keep=paper_id, drop=owner)
            field_sources = dict(paper.field_sources or {})

    if field_sources and field_sources != (paper.field_sources or {}):
        paper.field_sources = field_sources

    await _merge_authors(
        session, paper_id, source.authors, source=source.source, field_sources=field_sources
    )
    await _add_landing_artifact(session, paper_id, source)
    # With the source's metadata merged in, ensure a proper citation key — computed when
    # missing, recomputed when the stored one is a placeholder (built while author/year/title
    # was missing). A paper with neither title nor first author keeps NULL, so the
    # add-by-identifier path never touches the citation-key unique index.
    await ensure_citation_key(session, paper)
    return paper


async def _find_or_create_author(session: AsyncSession, source_author: SourceAuthor) -> UUID:
    """Find the ``authors`` row for ``source_author`` by S2 ID, ORCID, then normalized name;
    create it when missing. The insert is ``ON CONFLICT DO NOTHING`` + re-read, so two
    processes upserting the same paper cannot duplicate the author row. Returns the author id.

    Concurrency note: the id is read into a local before any savepoint, because a savepoint
    rollback expires the ORM instance (reading an expired attribute in async context would
    raise ``MissingGreenlet``).
    """
    source_author = source_author.model_copy(update={"orcid": normalize_orcid(source_author.orcid)})
    if source_author.s2_author_id:
        found = (
            await session.execute(
                select(Author).where(Author.s2_author_id == source_author.s2_author_id)
            )
        ).scalar_one_or_none()
        if found is not None:
            return found.id
    if source_author.orcid:
        found = (
            await session.execute(select(Author).where(Author.orcid == source_author.orcid))
        ).scalar_one_or_none()
        if found is not None:
            return found.id
    normalized = _normalize_author_name(source_author.name)
    found = (
        await session.execute(select(Author).where(func.lower(Author.name) == normalized))
    ).scalar_one_or_none()
    if found is not None:
        author_id = found.id
        current_ids = {"s2_author_id": found.s2_author_id, "orcid": found.orcid}
        # Backfill a known external ID onto the name-matched row (merge of author identities).
        for attr, value in (
            ("s2_author_id", source_author.s2_author_id),
            ("orcid", source_author.orcid),
        ):
            if value is None or current_ids.get(attr) is not None:
                continue
            await session.flush()  # keep the savepoint scoped to the backfill write
            try:
                async with session.begin_nested():
                    setattr(found, attr, value)
                    await session.flush()
            except IntegrityError:
                pass  # another author row owns that ID; leave as is
        return author_id

    stmt = (
        pg_insert(Author)
        .values(
            name=source_author.name,
            s2_author_id=source_author.s2_author_id,
            orcid=source_author.orcid,
        )
        .on_conflict_do_nothing()
        .returning(Author.id)
    )
    row = (await session.execute(stmt)).first()
    if row is not None:
        return row[0]
    # Lost the race: re-read by the unique external ID (or by name).
    for attr, value in (
        ("s2_author_id", source_author.s2_author_id),
        ("orcid", source_author.orcid),
    ):
        if value is not None:
            found = (
                await session.execute(select(Author).where(getattr(Author, attr) == value))
            ).scalar_one_or_none()
            if found is not None:
                return found.id
    found = (
        await session.execute(select(Author).where(func.lower(Author.name) == normalized))
    ).scalar_one_or_none()
    if found is not None:
        return found.id
    raise UpsertConflictError(f"could not create or find author {source_author.name!r}")


async def _merge_authors(
    session: AsyncSession,
    paper_id: UUID,
    authors: Iterable[SourceAuthor],
    *,
    source: SourceName,
    field_sources: FieldSources,
) -> None:
    """Link ``authors`` to the paper in order. An existing author list is kept as is; source
    authors not yet linked are appended after it — unless the existing list came from the
    paper's landing page and ``source`` is a catalogue or human (:func:`_outranks`), in which
    case the list is replaced. The first linked list records ``field_sources["authors"]``. The
    link insert is ``ON CONFLICT DO NOTHING`` on the (paper_id, author_id) primary key, so a
    concurrent upsert of the same paper cannot raise an unhandled ``IntegrityError``."""
    authors = list(authors)
    if not authors:
        return
    linked = set(
        (
            await session.execute(
                select(PaperAuthor.author_id).where(PaperAuthor.paper_id == paper_id)
            )
        )
        .scalars()
        .all()
    )
    if not linked:
        for position, source_author in enumerate(authors):
            author_id = await _find_or_create_author(session, source_author)
            await session.execute(
                pg_insert(PaperAuthor)
                .values(paper_id=paper_id, author_id=author_id, position=position)
                .on_conflict_do_nothing()
            )
            linked.add(author_id)
        field_sources["authors"] = source
        return
    if _outranks(source, field_sources.get("authors")):
        # The existing list came from a lower-precedence source (the landing page): replace it.
        await session.execute(delete(PaperAuthor).where(PaperAuthor.paper_id == paper_id))
        linked = set()
        for position, source_author in enumerate(authors):
            author_id = await _find_or_create_author(session, source_author)
            await session.execute(
                pg_insert(PaperAuthor)
                .values(paper_id=paper_id, author_id=author_id, position=position)
                .on_conflict_do_nothing()
            )
            linked.add(author_id)
        field_sources["authors"] = source
        return
    next_position = (
        await session.execute(
            select(func.max(PaperAuthor.position)).where(PaperAuthor.paper_id == paper_id)
        )
    ).scalar_one() + 1
    for source_author in authors:
        author_id = await _find_or_create_author(session, source_author)
        if author_id not in linked:
            await session.execute(
                pg_insert(PaperAuthor)
                .values(paper_id=paper_id, author_id=author_id, position=next_position)
                .on_conflict_do_nothing()
            )
            next_position += 1
            linked.add(author_id)


async def _add_landing_artifact(session: AsyncSession, paper_id: UUID, source: SourcePaper) -> None:
    """Add the landing URL (normalized) as an artifact, exactly once per (paper, kind, url):
    the insert is one atomic ``INSERT ... SELECT ... WHERE NOT EXISTS`` (``artifacts`` has no
    unique index), so concurrent upserts cannot duplicate it."""
    if not source.landing_url:
        return
    url = normalize_url(source.landing_url)
    columns = [
        Artifact.id,
        Artifact.paper_id,
        Artifact.kind,
        Artifact.url,
        Artifact.source,
        Artifact.created_at,
        Artifact.updated_at,
    ]
    values = select(
        func.gen_random_uuid(),
        literal(paper_id, type_=PG_UUID(as_uuid=True)),
        literal(ArtifactKind.LANDING_URL, type_=artifact_kind),
        literal(url),
        literal(source.source, type_=source_name),
        func.now(),
        func.now(),
    ).where(
        ~select(Artifact.id)
        .where(
            Artifact.paper_id == paper_id,
            Artifact.kind == ArtifactKind.LANDING_URL,
            Artifact.url == url,
        )
        .exists()
    )
    await session.execute(pg_insert(Artifact).from_select(columns, values))


# --------------------------------------------------------------------------- merge


def paper_foreign_keys() -> dict[str, list[str]]:
    """Every column in the schema with a foreign key to ``papers.id``, introspected from the
    models: ``{table_name: [column_name, ...]}``. :func:`merge_papers` repoints all of them;
    the test suite asserts that no row references the dropped paper afterwards."""
    fks: dict[str, list[str]] = {}
    for table in Base.metadata.tables.values():
        for column in table.c:
            for fk in column.foreign_keys:
                if fk.column.table.name == Paper.__tablename__ and fk.column.name == "id":
                    fks.setdefault(table.name, []).append(column.name)
    return fks


#: Tables handled by a dedicated routine in :func:`merge_papers` (not by the plain repoint).
_SPECIAL_FK_TABLES = frozenset(
    {"papers", "citations", "paper_authors", "user_paper_state", "queue_items", "paper_aliases"}
)


async def merge_papers(session: AsyncSession, keep: Paper | UUID, drop: Paper | UUID) -> Paper:
    """Fold the ``drop`` paper row into ``keep`` and delete ``drop``.

    Repoints every foreign key to ``papers`` (see :func:`paper_foreign_keys`), de-duplicates
    citations per (citing, cited) pair, removes self-citations the merge would create, merges
    the two open ``queue_items`` into one (max priority), writes ``drop``'s external
    IDs into ``paper_aliases``, and ORs the ``in_library`` flag onto ``keep``. Empty fields of
    ``keep`` are filled from ``drop``; non-empty ones are never overwritten.
    """
    keep_id = keep.id if isinstance(keep, Paper) else keep
    drop_id = drop.id if isinstance(drop, Paper) else drop
    if keep_id == drop_id:
        raise ValueError("cannot merge a paper with itself")
    keep_paper = await session.get(Paper, keep_id)
    drop_paper = await session.get(Paper, drop_id)
    if keep_paper is None or drop_paper is None:
        raise ValueError(f"merge_papers: unknown paper id (keep={keep_id}, drop={drop_id})")

    # Capture drop's values, then clear its unique columns (external IDs, citation_key): the
    # partial unique indexes cover the drop row too, so keep cannot take them over while drop
    # still holds them. The captured values are written to keep / paper_aliases below.
    drop_values: dict[str, Any] = {
        field: getattr(drop_paper, field)
        for field in (*_SCALAR_FIELDS, *ID_COLUMNS.values(), "citation_key")
    }
    for column in (*ID_COLUMNS.values(), "citation_key"):
        setattr(drop_paper, column, None)
    await session.flush()

    _merge_scalar_fields(keep_paper, drop_paper, drop_values)
    await _write_aliases_for_dropped_ids(session, keep_paper, drop_values)
    await _repoint_citations(session, keep_id, drop_id)
    await _repoint_paper_authors(session, keep_id, drop_id)
    await _repoint_user_paper_state(session, keep_id, drop_id)
    await _repoint_queue_items(session, keep_id, drop_id)
    await _repoint_paper_aliases(session, keep_id, drop_id)
    await _repoint_plain_foreign_keys(session, keep_id, drop_id)

    await session.delete(drop_paper)
    await session.flush()
    return keep_paper


def _merge_scalar_fields(keep: Paper, drop: Paper, drop_values: Mapping[str, Any]) -> None:
    """Fill keep's empty fields from drop's captured values, merge field_sources, OR the
    ``in_library`` flag. (drop's unique columns were already cleared by the caller.)"""
    keep_sources: FieldSources = dict(keep.field_sources or {})
    drop_sources: FieldSources = dict(drop.field_sources or {})
    for field in (*_SCALAR_FIELDS, *ID_COLUMNS.values()):
        if _is_empty(getattr(keep, field)) and drop_values.get(field) is not None:
            setattr(keep, field, drop_values[field])
            source = drop_sources.get(field)
            if source is not None:
                keep_sources[field] = source
    if keep_sources:
        keep.field_sources = keep_sources
    keep.in_library = keep.in_library or drop.in_library
    if keep.citation_key is None and drop_values.get("citation_key") is not None:
        # Safe: drop's citation_key was cleared, so the unique index is free for keep.
        keep.citation_key = drop_values["citation_key"]


async def _write_aliases_for_dropped_ids(
    session: AsyncSession, keep: Paper, drop_values: Mapping[str, Any]
) -> None:
    """Write drop's external IDs into ``paper_aliases`` so lookups still resolve to ``keep``.

    IDs that ``keep`` carries as its own columns are skipped (an alias would be redundant);
    ``ON CONFLICT DO NOTHING`` guards the (kind, value) unique index.
    """
    for kind, column in ID_COLUMNS.items():
        value = drop_values.get(column)
        if value is None or getattr(keep, column) == value:
            continue
        stmt = (
            pg_insert(PaperAlias)
            .values(paper_id=keep.id, kind=kind, value=value)
            .on_conflict_do_nothing()
        )
        await session.execute(stmt)
    await session.flush()


async def _repoint_citations(session: AsyncSession, keep_id: UUID, drop_id: UUID) -> None:
    """Repoint both citation directions, de-duplicating **resolved** (cited_id IS NOT NULL)
    edges per (citing, cited) pair and removing self-citations the merge would create.
    ``sources`` arrays of duplicate edges are unioned into the surviving row.

    Unresolved rows (``cited_id IS NULL``, raw references) are distinct references — the unique
    index deliberately excludes them — so they are all kept and merely repointed to ``keep``."""
    stmt = select(Citation).where(
        or_(
            Citation.citing_id.in_([keep_id, drop_id]),
            Citation.cited_id.in_([keep_id, drop_id]),
        )
    )
    rows = (await session.execute(stmt)).scalars().all()
    edges: dict[tuple[UUID, UUID], Citation] = {}
    duplicates: list[Citation] = []
    survivors: list[Citation] = []
    for row in rows:
        citing = keep_id if row.citing_id == drop_id else row.citing_id
        cited = keep_id if row.cited_id == drop_id else row.cited_id
        if cited is None:
            # Unresolved raw reference: never de-duplicated, just repointed below.
            survivors.append(row)
            continue
        if citing == cited:
            duplicates.append(row)  # self-citation created by the merge
            continue
        key = (citing, cited)
        if key in edges:
            kept = edges[key]
            kept.sources = sorted(set(kept.sources or []) | set(row.sources or []))
            duplicates.append(row)
        else:
            edges[key] = row
            survivors.append(row)
    # Deletes must flush before the repointing updates, or the unique (citing, cited) index
    # would reject the update while the duplicate row still exists.
    for row in duplicates:
        await session.delete(row)
    await session.flush()
    for row in survivors:
        if row.citing_id == drop_id:
            row.citing_id = keep_id
        if row.cited_id == drop_id:
            row.cited_id = keep_id
    await session.flush()


async def _repoint_paper_authors(session: AsyncSession, keep_id: UUID, drop_id: UUID) -> None:
    """Repoint drop's author links to keep, dropping links to authors keep already has (the
    (paper_id, author_id) PK). Moved links are **renumbered** to continue after keep's max
    position, so positions stay unique and position 0 stays the first author."""
    keep_author_ids = set(
        (
            await session.execute(
                select(PaperAuthor.author_id).where(PaperAuthor.paper_id == keep_id)
            )
        )
        .scalars()
        .all()
    )
    drop_rows = (
        (
            await session.execute(
                select(PaperAuthor)
                .where(PaperAuthor.paper_id == drop_id)
                .order_by(PaperAuthor.position)
            )
        )
        .scalars()
        .all()
    )
    duplicates = [row for row in drop_rows if row.author_id in keep_author_ids]
    for row in duplicates:
        await session.delete(row)
    await session.flush()
    next_position = (
        await session.execute(
            select(func.max(PaperAuthor.position)).where(PaperAuthor.paper_id == keep_id)
        )
    ).scalar_one()
    next_position = 0 if next_position is None else next_position + 1
    for row in drop_rows:
        if row not in duplicates:
            row.paper_id = keep_id
            row.position = next_position
            next_position += 1
    await session.flush()


async def _repoint_user_paper_state(session: AsyncSession, keep_id: UUID, drop_id: UUID) -> None:
    keep_rows = (
        (await session.execute(select(UserPaperState).where(UserPaperState.paper_id == keep_id)))
        .scalars()
        .all()
    )
    keep_by_user = {row.user_id: row for row in keep_rows}
    drop_rows = (
        (await session.execute(select(UserPaperState).where(UserPaperState.paper_id == drop_id)))
        .scalars()
        .all()
    )
    duplicates: list[UserPaperState] = []
    for row in drop_rows:
        kept = keep_by_user.get(row.user_id)
        if kept is not None:
            kept.starred = kept.starred or row.starred
            duplicates.append(row)
    for row in duplicates:
        await session.delete(row)
    await session.flush()
    for row in drop_rows:
        if row not in duplicates:
            row.paper_id = keep_id
    await session.flush()


def _merge_queue_item(survivor: QueueItem, loser: QueueItem) -> None:
    """Fold ``loser`` into ``survivor``: max priority (the queue invariant), plus the retry
    budget and any in-flight progress of the dropped paper's item."""
    survivor.priority = max(survivor.priority, loser.priority)
    survivor.attempts = max(survivor.attempts, loser.attempts)
    if survivor.steps is None:
        survivor.steps = loser.steps
    if loser.state == QueueItemState.RUNNING and survivor.state == QueueItemState.QUEUED:
        survivor.state = QueueItemState.RUNNING
        survivor.current_step = loser.current_step
        survivor.started_at = loser.started_at
        survivor.heartbeat_at = loser.heartbeat_at
    elif loser.state == QueueItemState.PARKED and survivor.state == QueueItemState.QUEUED:
        survivor.state = QueueItemState.PARKED
    if loser.not_before is not None and (
        survivor.not_before is None or loser.not_before > survivor.not_before
    ):
        survivor.not_before = loser.not_before
    survivor.last_error = survivor.last_error or loser.last_error


async def _repoint_queue_items(session: AsyncSession, keep_id: UUID, drop_id: UUID) -> None:
    """Repoint queue items. At most one *open* item (queued/running/parked) may exist per paper
    (``uq_queue_items_open_paper``), so when both papers have one they are merged into a single
    surviving item; otherwise the dropped paper's items simply move to ``keep``."""
    items = (
        (await session.execute(select(QueueItem).where(QueueItem.paper_id.in_([keep_id, drop_id]))))
        .scalars()
        .all()
    )
    keep_open = [i for i in items if i.paper_id == keep_id and not i.state.is_terminal]
    drop_open = [i for i in items if i.paper_id == drop_id and not i.state.is_terminal]
    loser: QueueItem | None = None
    if keep_open and drop_open:
        survivor, loser = keep_open[0], drop_open[0]
        _merge_queue_item(survivor, loser)
        await session.delete(loser)
        await session.flush()
    for item in items:
        if item is not loser and item.paper_id == drop_id:
            item.paper_id = keep_id
    await session.flush()


async def _repoint_paper_aliases(session: AsyncSession, keep_id: UUID, drop_id: UUID) -> None:
    keep_pairs = {
        (row.kind, row.value)
        for row in (await session.execute(select(PaperAlias).where(PaperAlias.paper_id == keep_id)))
        .scalars()
        .all()
    }
    drop_rows = (
        (await session.execute(select(PaperAlias).where(PaperAlias.paper_id == drop_id)))
        .scalars()
        .all()
    )
    duplicates = [row for row in drop_rows if (row.kind, row.value) in keep_pairs]
    for row in duplicates:
        await session.delete(row)
    await session.flush()
    for row in drop_rows:
        if row not in duplicates:
            row.paper_id = keep_id
    await session.flush()


async def _repoint_plain_foreign_keys(session: AsyncSession, keep_id: UUID, drop_id: UUID) -> None:
    """Repoint every FK to ``papers.id`` that has no dedicated routine (artifacts,
    step_timings, ...), discovered by introspection. The ``papers``
    self-reference ``discovered_from`` additionally avoids pointing ``keep`` at itself."""
    for table_name, columns in paper_foreign_keys().items():
        if table_name in _SPECIAL_FK_TABLES:
            if table_name == "papers":
                # Self-reference: papers discovered *from* the dropped paper now point at
                # keep, except keep itself (it cannot discover itself).
                await session.execute(
                    update(Paper)
                    .where(Paper.discovered_from == drop_id, Paper.id != keep_id)
                    .values(discovered_from=keep_id)
                )
                await session.execute(
                    update(Paper)
                    .where(Paper.id == keep_id, Paper.discovered_from == drop_id)
                    .values(discovered_from=None)
                )
            continue
        table = Base.metadata.tables[table_name]
        for column_name in columns:
            column = table.c[column_name]
            await session.execute(update(table).where(column == drop_id).values({column: keep_id}))
    await session.flush()
