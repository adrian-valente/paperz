"""Router registration. Every sprint-1 router is pre-registered here by T0; do not edit
concurrently -- tasks fill in their own module instead (planning/2026-11-26-sprint.md)."""

from fastapi import APIRouter

from paperz.api import auth, events, files, health, papers, queue, users

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(files.router)
api_router.include_router(papers.router)
api_router.include_router(queue.router)
api_router.include_router(events.router)
