"""Live literature review pages, revisions, rebuilds and the review schedule (design §6.8).

Placeholder pre-registered by T28 (planning/2026-11-30-sprint-3.md): T30 adds the schemas and
route stubs, T34 implements them. Do not register routers anywhere else.
"""

from fastapi import APIRouter

router = APIRouter(tags=["reviews"])
