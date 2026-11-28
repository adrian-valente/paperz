"""Local citation graph: ego graph of a paper or the whole (small) library (design §9.2).

Placeholder pre-registered by T13 (planning/2026-11-28-sprint-2.md): T19 adds the schemas and
route stubs, T22 implements them. Do not register routers anywhere else.
"""

from fastapi import APIRouter

router = APIRouter(tags=["graph"])
