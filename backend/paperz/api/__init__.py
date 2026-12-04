"""Router registration. Every sprint router is pre-registered here (T0 for sprint 1, T13 for
sprint 2, T28 for sprint 3, T39 for sprint 4); do not edit concurrently -- tasks fill in their own
module instead (planning/2026-11-26-sprint.md, planning/2026-11-28-sprint-2.md,
planning/2026-11-30-sprint-3.md, planning/2026-12-04-sprint-4.md)."""

from fastapi import APIRouter

from paperz.api import (
    admin_llm,
    admin_prompts,
    admin_taxonomy,
    annotations,
    auth,
    citations,
    events,
    files,
    graph,
    health,
    labels,
    papers,
    queue,
    reviews,
    search,
    usage,
    users,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(files.router)
api_router.include_router(papers.router)
api_router.include_router(queue.router)
api_router.include_router(events.router)
api_router.include_router(citations.router)
api_router.include_router(graph.router)
api_router.include_router(admin_taxonomy.router)
api_router.include_router(admin_prompts.router)
api_router.include_router(admin_llm.router)
api_router.include_router(usage.router)
api_router.include_router(labels.router)
api_router.include_router(reviews.router)
api_router.include_router(search.router)
api_router.include_router(annotations.router)
