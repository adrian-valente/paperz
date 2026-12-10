"""Garbage collector for the local blob store.

The store is content-addressed, but GROBID's TEI output embeds a timestamp, so every re-parse
of a paper writes a *new* blob under the ``tei`` namespace and repoints
``paper_texts.tei_storage_key`` to it; the previous blob is orphaned — and so is any blob
written by a parse whose transaction rolled back after the ``put``. Nothing in the write path
deletes them, so the volume grows without bound (the live store held ~63k TEI files, 7.9 GB,
for 260 papers).

This module collects those orphans safely:

- the referenced keys are read from the database in one query per table
  (:func:`referenced_blob_keys`: ``paper_texts.tei_storage_key`` and ``artifacts.storage_key`` —
  the only two columns that store blob keys);
- the stored files are streamed (:meth:`~paperz.core.blobstore.LocalBlobStore.iter_blobs`) and
  bucketed per namespace into a :class:`BlobGcReport`;
- with ``apply=False`` (the default — a dry run) nothing is deleted, only reported; with
  ``apply=True`` the unreferenced blobs at least ``min_age`` old are deleted through
  :meth:`~paperz.core.blobstore.LocalBlobStore.delete`, which refuses any key outside the blob
  root and prunes the empty fan-out directories.

The safety guard is the minimum age (default 24 h): a blob is eligible only when it is
unreferenced, content-key shaped, in a managed namespace and at least ``min_age`` old. A parse
that has written its blob but not yet committed is therefore never old enough to be touched —
which is why the parse step itself never deletes (its transaction may still roll back) and the
daily worker job (``blob-gc`` on the ``maintenance`` lane, :mod:`paperz.worker`) runs this
collector instead. Only the namespaces paperz writes (``pdf``, ``tei``) are managed: blobs in
any other namespace, and stray files that are not content-key shaped (temp files of an
in-flight ``put`` included), are reported but never deleted.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.core.blobstore import LocalBlobStore
from paperz.models.analysis import PaperText
from paperz.models.papers import Artifact

__all__ = [
    "DEFAULT_MIN_AGE",
    "MANAGED_NAMESPACES",
    "ROOT_NAMESPACE",
    "BlobGcReport",
    "NamespaceGcReport",
    "collect_blob_garbage",
    "format_bytes",
    "format_report",
    "referenced_blob_keys",
]


#: Minimum age of an unreferenced blob before the collector may delete it (24 h): a parse that
#: has written its file but not yet committed is never that old, so it is never touched.
DEFAULT_MIN_AGE = timedelta(hours=24)

#: The blob-store namespaces paperz writes — ``paperz.pipeline.pdf_fetch.PDF_NAMESPACE`` and
#: ``paperz.pipeline.steps.parse.TEI_NAMESPACE`` (literals here because ``core`` must not import
#: ``pipeline``). The collector never deletes outside these namespaces.
MANAGED_NAMESPACES: frozenset[str] = frozenset({"pdf", "tei"})

#: Pseudo-namespace reported for files stored directly in the blob root (no ``/`` in the key).
ROOT_NAMESPACE = "(root)"

#: A key as produced by :func:`paperz.contracts.blobstore.content_key`:
#: ``namespace/ab/cd/<64 hex chars>.<ext>``. Only such files are blobs; anything else in the
#: store is reported but never deleted.
_CONTENT_KEY_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{64}\.[A-Za-z0-9][A-Za-z0-9._-]*"
)


@dataclass
class NamespaceGcReport:
    """Per-namespace counters of one collector run."""

    namespace: str
    managed: bool
    total_files: int = 0
    total_bytes: int = 0
    referenced_files: int = 0
    referenced_bytes: int = 0
    unreferenced_files: int = 0
    unreferenced_bytes: int = 0
    #: Unreferenced blobs (content-key shaped) at least ``min_age`` old. In managed namespaces
    #: this is exactly the set ``apply=True`` deletes.
    old_unreferenced_files: int = 0
    old_unreferenced_bytes: int = 0
    deleted_files: int = 0
    deleted_bytes: int = 0


@dataclass
class BlobGcReport:
    """The result of one :func:`collect_blob_garbage` run."""

    applied: bool
    min_age: timedelta
    now: datetime
    namespaces: list[NamespaceGcReport] = field(default_factory=list)

    def namespace(self, name: str) -> NamespaceGcReport | None:
        """The counters of one namespace, or ``None`` when the store has no such namespace."""
        return next((ns for ns in self.namespaces if ns.namespace == name), None)

    @property
    def total_files(self) -> int:
        return sum(ns.total_files for ns in self.namespaces)

    @property
    def total_bytes(self) -> int:
        return sum(ns.total_bytes for ns in self.namespaces)

    @property
    def referenced_files(self) -> int:
        return sum(ns.referenced_files for ns in self.namespaces)

    @property
    def unreferenced_files(self) -> int:
        return sum(ns.unreferenced_files for ns in self.namespaces)

    @property
    def old_unreferenced_files(self) -> int:
        return sum(ns.old_unreferenced_files for ns in self.namespaces)

    @property
    def old_unreferenced_bytes(self) -> int:
        return sum(ns.old_unreferenced_bytes for ns in self.namespaces)

    @property
    def deletable_files(self) -> int:
        """The old unreferenced blobs in *managed* namespaces — exactly what ``apply=True``
        deletes (and what a dry run reports as "would delete")."""
        return sum(ns.old_unreferenced_files for ns in self.namespaces if ns.managed)

    @property
    def deletable_bytes(self) -> int:
        return sum(ns.old_unreferenced_bytes for ns in self.namespaces if ns.managed)

    @property
    def deleted_files(self) -> int:
        return sum(ns.deleted_files for ns in self.namespaces)

    @property
    def deleted_bytes(self) -> int:
        return sum(ns.deleted_bytes for ns in self.namespaces)


async def referenced_blob_keys(session: AsyncSession) -> set[str]:
    """Every blob key referenced from the database, fetched in one query per table.

    ``paper_texts.tei_storage_key`` (the raw GROBID TEI) and ``artifacts.storage_key`` (stored
    PDFs, downloads and uploads alike) are the only columns holding blob-store keys.
    """
    keys: set[str] = set()
    tei_keys = (
        (
            await session.execute(
                select(PaperText.tei_storage_key).where(PaperText.tei_storage_key.is_not(None))
            )
        )
        .scalars()
        .all()
    )
    for key in tei_keys:
        if key is not None:
            keys.add(key)
    artifact_keys = (
        (
            await session.execute(
                select(Artifact.storage_key).where(Artifact.storage_key.is_not(None))
            )
        )
        .scalars()
        .all()
    )
    for key in artifact_keys:
        if key is not None:
            keys.add(key)
    return keys


async def collect_blob_garbage(
    session: AsyncSession,
    store: LocalBlobStore,
    *,
    min_age: timedelta = DEFAULT_MIN_AGE,
    now: datetime | None = None,
    apply: bool = False,
    namespaces: Collection[str] = MANAGED_NAMESPACES,
) -> BlobGcReport:
    """Run the collector over ``store`` against the referenced keys in ``session``.

    Streams the stored blobs, buckets them per namespace and returns the
    :class:`BlobGcReport`. With ``apply=False`` (dry run) nothing is deleted; with
    ``apply=True`` exactly the old unreferenced blobs (at least ``min_age`` old, content-key
    shaped, in one of ``namespaces``) are deleted via
    :meth:`~paperz.core.blobstore.LocalBlobStore.delete` — never anything referenced, never
    anything outside the blob root (``delete`` enforces the root itself and prunes the empty
    fan-out directories). ``now`` defaults to the current time and is injectable for tests.
    """
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    cutoff = now - min_age
    managed = frozenset(namespaces)
    referenced = await referenced_blob_keys(session)
    report = BlobGcReport(applied=apply, min_age=min_age, now=now)
    by_namespace: dict[str, NamespaceGcReport] = {}
    to_delete: list[tuple[str, int]] = []  # (key, size)

    async for entry in store.iter_blobs():
        namespace = entry.key.split("/", 1)[0] if "/" in entry.key else ROOT_NAMESPACE
        ns = by_namespace.get(namespace)
        if ns is None:
            ns = NamespaceGcReport(namespace=namespace, managed=namespace in managed)
            by_namespace[namespace] = ns
            report.namespaces.append(ns)
        ns.total_files += 1
        ns.total_bytes += entry.size
        if entry.key in referenced:
            ns.referenced_files += 1
            ns.referenced_bytes += entry.size
            continue
        ns.unreferenced_files += 1
        ns.unreferenced_bytes += entry.size
        if _CONTENT_KEY_RE.fullmatch(entry.key) is None:
            continue  # not a blob (temp file of an in-flight put, stray file) — never deleted
        if datetime.fromtimestamp(entry.mtime, tz=UTC) > cutoff:
            continue  # younger than min_age — e.g. written by a parse that has not committed yet
        ns.old_unreferenced_files += 1
        ns.old_unreferenced_bytes += entry.size
        if namespace in managed:
            to_delete.append((entry.key, entry.size))

    if apply:
        # Re-read the references just before deleting: a row committed while the store was
        # being listed may point at a blob that was unreferenced when the listing started.
        referenced = await referenced_blob_keys(session)
        for key, size in to_delete:
            if key in referenced:
                continue
            await store.delete(key)
            ns = by_namespace[key.split("/", 1)[0]]
            ns.deleted_files += 1
            ns.deleted_bytes += size
    return report


def format_bytes(size: int) -> str:
    """Human-readable size (``1.5 GiB``)."""
    value = float(size)
    unit = "B"
    for candidate in ("KiB", "MiB", "GiB", "TiB"):
        if value < 1024.0:
            break
        value /= 1024.0
        unit = candidate
    if unit == "B":
        return f"{int(value)} B"
    return f"{value:.1f} {unit}"


def format_report(report: BlobGcReport) -> str:
    """The human-readable per-namespace report (counts and sizes), plus what ``--apply`` would
    free (dry run) or deleted (apply)."""
    lines = [
        f"blob-gc ({'APPLY' if report.applied else 'DRY RUN'}), min age {report.min_age}, "
        f"at {report.now.isoformat()}: "
        f"{report.total_files} file(s), {format_bytes(report.total_bytes)}"
    ]
    for ns in report.namespaces:
        marker = "" if ns.managed else " (not managed: never deleted)"
        lines.append(
            f"  {ns.namespace}{marker}: {ns.total_files} file(s), {format_bytes(ns.total_bytes)}; "
            f"referenced {ns.referenced_files} ({format_bytes(ns.referenced_bytes)}); "
            f"unreferenced {ns.unreferenced_files} ({format_bytes(ns.unreferenced_bytes)}); "
            f"unreferenced >= min age {ns.old_unreferenced_files} "
            f"({format_bytes(ns.old_unreferenced_bytes)})"
        )
        if report.applied and ns.deleted_files:
            lines.append(
                f"    deleted {ns.deleted_files} file(s), {format_bytes(ns.deleted_bytes)}"
            )
    if report.applied:
        lines.append(
            f"deleted {report.deleted_files} unreferenced blob(s), freeing "
            f"{format_bytes(report.deleted_bytes)}"
        )
    else:
        lines.append(
            f"dry run: --apply would delete {report.deletable_files} blob(s) and free "
            f"{format_bytes(report.deletable_bytes)} (unreferenced, at least min age, in the "
            f"managed namespaces); nothing was deleted"
        )
    return "\n".join(lines)
