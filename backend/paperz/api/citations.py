"""Citations of a paper with their types and contexts; human citation-type overrides (design §11).

Placeholder pre-registered by T13 (planning/2026-11-28-sprint-2.md): T19 adds the schemas and
route stubs, T22 implements them. Do not register routers anywhere else.
"""

from fastapi import APIRouter

router = APIRouter(tags=["citations"])
