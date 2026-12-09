"""The library list's sort orders and keyset pagination (follow-up S1, ``GET /papers?sort=``).

Every order is a tuple of **sort keys** ending on ``papers.id``, so it is total: two rows never
compare equal, and the cursor of a page is the last row's key tuple. The next page is the rows
strictly after that tuple (a keyset), so a page boundary inside a run of equal years, titles or
family names neither repeats nor skips a row, and a paper that arrives between two page
requests does not shift the pages after it (an offset cursor would).

The orders (:class:`~paperz.schemas.papers.PaperListSort`):

======================  ====================================================================
``recent`` (default)    ``created_at`` descending, then ``id`` descending (the order before S1)
``year_desc``           ``year`` descending, then title, then ``id``; no year last
``year_asc``            ``year`` ascending, then title, then ``id``; no year last
``title``               Latin-letter titles A to Z, then the others (digits, punctuation,
                        other scripts), untitled last; then ``id``
``author``              the first author's family name, Latin letters A to Z, then the
                        others, papers without authors last; then title, then ``id``
======================  ====================================================================

**Text keys** are ``lower(btrim(text))`` (an empty string counts as missing) under the ICU root
collation ``und-x-icu`` (:data:`SORT_COLLATION`): accents only break ties (``Émile`` sorts with
``Emile``, not after ``Z``), case never matters, and punctuation is not ignored (the database's
libc ``en_US`` collation would skip it, so ``"Why…"`` would sort under W). ICU ships with every
Postgres image paperz runs on (``pgvector/pgvector:pg16``: dev, CI, E2E, live); no extension is
needed. The Latin-letter test (:func:`latin_initial`) uses the same collation: a first character
between ``a`` and ``z`` (accented letters, ``ß``, ``ø`` included) starts a letter group, anything
else sorts after ``z`` — the frontend's letter headings (``A``…``Z``, ``#``) follow these rules.

**Family name** (:func:`family_name`): the stored author name is one string (``"Jacob
Devlin"``; some sources store ``"Devlin, Jacob"``), so the family name is the part before a
comma when there is one, else the last word, without its leading or trailing punctuation
(``"J. W."`` → ``W``). Particles (``von``, ``de``) are not handled: ``"Ludwig van Beethoven"``
sorts under B. The first author is the paper's ``paper_authors`` row with the lowest
``position`` (``0`` in practice, the convention of dedup and citation keys), read in a
``LATERAL`` subquery that also computes the key, once per row.

The cursor is ``base64url(JSON {"s": <sort>, "k": [<key values>]})``: opaque to clients,
validated on the way back (wrong sort, wrong shape or wrong types → :class:`InvalidCursor`, a
422 in the route).

Cost: no index serves these orders (the keys are expressions over the filtered library rows,
and the library filter itself is a sequential scan), so each page computes the keys of the
filtered rows and keeps the first ones (:func:`paginate`). Measured on 10k library papers next to
100k reference stubs, with JIT off: 12-50 ms per page for the recent, year and title orders
(the default seeds view 11-24 ms), about 110 ms for the author order over all 10k (20 ms for
the seeds), most of it the first-author lookup (``pk_paper_authors``, leading ``paper_id``).
"""

import base64
import binascii
import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, assert_never
from uuid import UUID

from sqlalchemy import Select, and_, case, false, func, not_, or_, select, true
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import LateralFromClause

from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.schemas.papers import PaperListSort

__all__ = [
    "SORT_COLLATION",
    "InvalidCursor",
    "KeyValue",
    "LibraryOrder",
    "SortKey",
    "decode_cursor",
    "encode_cursor",
    "family_name",
    "keyset_after",
    "latin_initial",
    "library_order",
    "paginate",
    "sort_text",
]

#: The collation of the text keys: ICU's root locale (accent- and case-insensitive at the first
#: level, punctuation significant), predefined by Postgres when built with ICU.
SORT_COLLATION = "und-x-icu"

KeyKind = Literal["datetime", "int", "str", "bool", "uuid"]
KeyValue = datetime | int | str | bool | UUID | None
#: A SQL expression or a mapped column.
SqlExpr = ColumnElement[Any] | InstrumentedAttribute[Any]


_INT4_MIN, _INT4_MAX = -(2**31), 2**31 - 1


class InvalidCursor(ValueError):
    """A cursor that was not produced by :func:`encode_cursor` for this sort."""


@dataclass(frozen=True)
class SortKey:
    """One column of an order: its SQL expression, how its values travel in the cursor,
    its direction, and whether it can be NULL (NULLs always sort last)."""

    expr: SqlExpr
    kind: KeyKind
    descending: bool = False
    nullable: bool = False

    def order_by(self) -> ColumnElement[Any]:
        ordered = self.expr.desc() if self.descending else self.expr.asc()
        return ordered.nulls_last() if self.nullable else ordered

    def equals(self, value: KeyValue) -> ColumnElement[bool]:
        return self.expr.is_(None) if value is None else self.expr == value

    def after(self, value: KeyValue) -> ColumnElement[bool] | None:
        """Rows strictly after ``value`` in this column alone (``None``: none — NULLs are last)."""
        if value is None:
            return None
        if isinstance(value, bool):
            # SQLAlchemy refuses ``<``/``>`` against True/False: only the other value is beyond.
            last = not self.descending
            return None if value is last else self.expr.is_(last)
        beyond = self.expr < value if self.descending else self.expr > value
        return or_(beyond, self.expr.is_(None)) if self.nullable else beyond


@dataclass(frozen=True)
class LibraryOrder:
    """A sort of the library: its keys (the last one is ``papers.id``) and the lateral
    subqueries they read (joined with ``LEFT JOIN LATERAL … ON true``)."""

    sort: PaperListSort
    keys: tuple[SortKey, ...]
    laterals: tuple[LateralFromClause, ...] = ()


def sort_text(expr: SqlExpr) -> ColumnElement[str]:
    """The sort key of a text: trimmed, lower-cased, empty → NULL, under :data:`SORT_COLLATION`."""
    return func.lower(func.nullif(func.btrim(expr), "")).collate(SORT_COLLATION)


def latin_initial(key: SqlExpr) -> ColumnElement[bool]:
    """Whether a text key starts with a Latin letter (``a`` to ``z``, accented or not); false for
    NULL. Under the ICU collation every Latin letter sorts in ``['a', 'zz')`` (``ž`` included:
    it ties with ``z`` at the first level), digits and punctuation before it, other scripts
    after it."""
    first = func.left(key, 1).collate(SORT_COLLATION)
    return func.coalesce(and_(first >= "a", first < "zz"), false())


def family_name(name: SqlExpr) -> ColumnElement[str]:
    """The family name in a stored author name: before the first comma when there is one
    (``"Devlin, Jacob"``), else the last word (``"Jacob Devlin"``, ``"J. W."`` → ``"W."``),
    without leading or trailing punctuation."""
    trimmed = func.btrim(name)
    surname = case(
        (func.strpos(trimmed, ",") > 1, func.split_part(trimmed, ",", 1)),
        else_=func.regexp_replace(trimmed, r"^.*\s", ""),
    )
    return func.regexp_replace(func.btrim(surname), r"^[[:punct:]]+|[[:punct:]]+$", "", "g")


def _title_key() -> SortKey:
    return SortKey(sort_text(Paper.title), "str", nullable=True)


def _id_key(descending: bool = False) -> SortKey:
    return SortKey(Paper.id, "uuid", descending=descending)


def _first_author_order(sort: PaperListSort) -> LibraryOrder:
    first_author = (
        select(sort_text(family_name(Author.name)).label("family"))
        .join(PaperAuthor, PaperAuthor.author_id == Author.id)
        .where(PaperAuthor.paper_id == Paper.id)
        .order_by(PaperAuthor.position, Author.id)
        .limit(1)
        .lateral("first_author")
    )
    family: ColumnElement[str] = first_author.c.family.collate(SORT_COLLATION)
    return LibraryOrder(
        sort,
        (
            SortKey(family.is_(None), "bool"),
            SortKey(not_(latin_initial(family)), "bool"),
            SortKey(family, "str", nullable=True),
            _title_key(),
            _id_key(),
        ),
        (first_author,),
    )


def library_order(sort: PaperListSort) -> LibraryOrder:
    """The keys of ``sort`` (see the module docstring for each order)."""
    match sort:
        case PaperListSort.RECENT:
            return LibraryOrder(
                sort, (SortKey(Paper.created_at, "datetime", descending=True), _id_key(True))
            )
        case PaperListSort.YEAR_DESC | PaperListSort.YEAR_ASC:
            year = SortKey(
                Paper.year, "int", descending=sort is PaperListSort.YEAR_DESC, nullable=True
            )
            return LibraryOrder(sort, (year, _title_key(), _id_key()))
        case PaperListSort.TITLE:
            title = _title_key()
            return LibraryOrder(
                sort, (SortKey(not_(latin_initial(title.expr)), "bool"), title, _id_key())
            )
        case PaperListSort.AUTHOR:
            return _first_author_order(sort)
        case _:
            assert_never(sort)


def keyset_after(keys: Sequence[SortKey], values: Sequence[KeyValue]) -> ColumnElement[bool]:
    """Rows strictly after ``values`` in the order of ``keys``: the lexicographic comparison
    spelled out (``k0 > v0 OR (k0 = v0 AND k1 > v1) OR …``), since the directions and NULL
    placements differ per key and a row comparison cannot express them."""
    clauses: list[ColumnElement[bool]] = []
    for index, key in enumerate(keys):
        beyond = key.after(values[index])
        if beyond is None:
            continue
        ties = [earlier.equals(values[at]) for at, earlier in enumerate(keys[:index])]
        clauses.append(and_(*ties, beyond))
    return or_(*clauses) if clauses else false()


def _column_key(key: SortKey, column: ColumnElement[Any]) -> SortKey:
    """``key`` read from a subquery's output ``column`` (text keys keep their collation)."""
    return replace(key, expr=column.collate(SORT_COLLATION) if key.kind == "str" else column)


def paginate(
    stmt: Select[Any], order: LibraryOrder, after: Sequence[KeyValue] | None, limit: int
) -> Select[Any]:
    """``stmt`` (selecting ``Paper`` with its filters) ordered by ``order``, starting after the
    key tuple ``after`` (a decoded cursor), ``limit + 1`` rows (the extra one tells whether
    another page exists). Each row is ``(Paper, key_0, …, key_n)``: the last row's keys make
    the next cursor.

    Three steps, so the costly parts touch as few rows as possible:

    1. ``keyed``: the filtered papers' ids and keys, behind ``OFFSET 0`` (a subquery with an
       offset is never flattened into the outer query), so the filters run first and each key
       expression is computed once per library paper, not for every reference stub the
       keyset comparison would otherwise reach first;
    2. ``page``: the keyset and the sort on those narrow rows (id + keys, not whole papers);
    3. the page's rows joined back to ``papers`` by primary key."""
    keyed_stmt = stmt.with_only_columns(
        Paper.id.label("paper_id"),
        *(key.expr.label(f"k{i}") for i, key in enumerate(order.keys)),
    )
    for lateral in order.laterals:
        keyed_stmt = keyed_stmt.outerjoin(lateral, true())
    keyed = keyed_stmt.offset(0).subquery("keyed")
    keyed_keys = [_column_key(key, keyed.c[f"k{i}"]) for i, key in enumerate(order.keys)]
    page_stmt = select(keyed)
    if after is not None:
        page_stmt = page_stmt.where(keyset_after(keyed_keys, after))
    page = (
        page_stmt.order_by(*(key.order_by() for key in keyed_keys))
        .limit(limit + 1)
        .subquery("page")
    )
    page_keys = [_column_key(key, page.c[f"k{i}"]) for i, key in enumerate(order.keys)]
    return (
        select(Paper, *(page.c[f"k{i}"] for i in range(len(order.keys))))
        .join(page, page.c.paper_id == Paper.id)
        .order_by(*(key.order_by() for key in page_keys))
    )


def _encode_value(kind: KeyKind, value: KeyValue) -> object:
    if value is None:
        return None
    if kind == "datetime" and isinstance(value, datetime):
        return value.isoformat()
    if kind == "uuid" and isinstance(value, UUID):
        return str(value)
    return value


def _decode_value(kind: KeyKind, nullable: bool, raw: object) -> KeyValue:
    if raw is None:
        if nullable:
            return None
        raise InvalidCursor("unexpected null")
    if kind == "bool" and isinstance(raw, bool):
        return raw
    if kind == "int" and isinstance(raw, int) and not isinstance(raw, bool):
        if not _INT4_MIN <= raw <= _INT4_MAX:
            raise InvalidCursor("int out of range")
        return raw
    if kind == "str" and isinstance(raw, str):
        return raw
    if kind == "uuid" and isinstance(raw, str):
        try:
            return UUID(raw)
        except ValueError:
            raise InvalidCursor("bad uuid") from None
    if kind == "datetime" and isinstance(raw, str):
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            raise InvalidCursor("bad datetime") from None
        if parsed.tzinfo is None:
            raise InvalidCursor("naive datetime")
        return parsed
    raise InvalidCursor(f"bad {kind} value")


def encode_cursor(order: LibraryOrder, values: Sequence[KeyValue]) -> str:
    """The opaque cursor after the row whose keys are ``values``."""
    payload = {
        "s": order.sort.value,
        "k": [
            _encode_value(key.kind, value) for key, value in zip(order.keys, values, strict=True)
        ],
    }
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_cursor(cursor: str, order: LibraryOrder) -> list[KeyValue]:
    """The key tuple of a cursor made by :func:`encode_cursor` for the same sort."""
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        payload = json.loads(raw)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise InvalidCursor("not a cursor") from None
    if not isinstance(payload, dict) or payload.get("s") != order.sort.value:
        raise InvalidCursor("cursor of another sort")
    values = payload.get("k")
    if not isinstance(values, list) or len(values) != len(order.keys):
        raise InvalidCursor("wrong number of keys")
    return [
        _decode_value(key.kind, key.nullable, value)
        for key, value in zip(order.keys, values, strict=True)
    ]
