"""Router registration. Every area's router is pre-registered here; do not edit concurrently --
add your own module instead (see CONTRIBUTING.md, "The API contract")."""

from fastapi import APIRouter

from paperz.api import (
    admin_llm,
    admin_prompts,
    admin_taxonomy,
    annotations,
    auth,
    chat,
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
api_router.include_router(chat.router)
