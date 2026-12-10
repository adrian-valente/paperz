"""Report (dry run, the default) or delete (--apply) unreferenced blobs in the local blob store:

    python -m paperz.devtools.blob_gc [--apply] [--min-age-hours N] [--db-url URL]

The blob store is content-addressed, but every GROBID run embeds a timestamp, so each re-parse
of a paper writes a new TEI blob and repoints ``paper_texts.tei_storage_key``; the previous blob
(and any blob of a parse that rolled back after the write) is orphaned forever. This tool runs
:func:`paperz.core.blob_gc.collect_blob_garbage` over the database and the blob store
(``PAPERZ_BLOB_DIR`` from the environment / ``.env``, like every other entry point):

- by default a **dry run**: it prints the per-namespace report (total / referenced / unreferenced
  / unreferenced-older-than-min-age, with human-readable sizes) and how much ``--apply`` would
  free, and deletes nothing;
- with ``--apply`` it deletes exactly the unreferenced blobs older than ``--min-age-hours``
  (default 24) in the namespaces paperz writes (``pdf``, ``tei``) — never anything referenced,
  never anything outside the blob root, never blobs in other namespaces — and prints what it
  deleted.

The minimum age is the safety guard: a parse that has written its blob but not yet committed is
never old enough to be touched. The same collector also runs daily on the worker's
``maintenance`` lane (the ``blob-gc`` job, 03:00 UTC), so running this by hand is only needed for
ad-hoc cleanups — start with the dry run.
"""

import argparse
import asyncio
import sys
from datetime import timedelta

from paperz.core.blob_gc import DEFAULT_MIN_AGE, collect_blob_garbage, format_report
from paperz.core.blobstore import create_blob_store
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.pipeline.pdf_fetch import PDF_NAMESPACE
from paperz.pipeline.steps.parse import TEI_NAMESPACE

__all__ = ["main"]


#: The namespaces the collector manages (the ones ``put`` is called with).
MANAGED_NAMESPACES = frozenset({PDF_NAMESPACE, TEI_NAMESPACE})


async def _amain(args: argparse.Namespace) -> int:
    settings = Settings(database_url=args.db_url) if args.db_url else get_settings()
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)
    store = create_blob_store(settings)
    try:
        async with sessionmaker() as session:
            report = await collect_blob_garbage(
                session,
                store,
                min_age=timedelta(hours=args.min_age_hours),
                apply=args.apply,
                namespaces=MANAGED_NAMESPACES,
            )
        print(format_report(report))
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply",
        action="store_true",
        help="delete the old unreferenced blobs (default: dry run, report only)",
    )
    parser.add_argument(
        "--min-age-hours",
        type=float,
        default=DEFAULT_MIN_AGE.total_seconds() / 3600,
        help="minimum age of an unreferenced blob before it may be deleted (default: 24)",
    )
    parser.add_argument("--db-url", default=None, help="database URL (default: settings)")
    args = parser.parse_args(argv)
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
