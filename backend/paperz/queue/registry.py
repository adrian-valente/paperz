"""Queue names shared by the worker and the code that defers maintenance jobs."""

#: Procrastinate lane for maintenance work (design §6.7), concurrency 1.
MAINTENANCE_QUEUE = "maintenance"

#: Procrastinate lane of the periodic ``reference-search`` job (follow-up round 2026-12-14): its
#: own worker, concurrency 1, so title searches never delay review builds or other maintenance.
REFERENCES_QUEUE = "references"
