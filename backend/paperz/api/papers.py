"""Placeholder router, owned by T8a/T8b (planning/2026-11-26-sprint.md).

Pre-registered in `paperz.api.__init__` so that tasks never edit the router list concurrently.
"""

from fastapi import APIRouter

router = APIRouter(tags=["papers"])
