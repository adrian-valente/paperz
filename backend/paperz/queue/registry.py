"""Queue names shared by the worker and the code that defers maintenance jobs."""

#: Procrastinate lane for maintenance work (design §6.7), concurrency 1.
MAINTENANCE_QUEUE = "maintenance"
