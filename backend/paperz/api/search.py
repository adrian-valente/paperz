"""Hybrid search over papers, PDF passages and annotations (design §7).

Placeholder pre-registered by T39 (planning/2026-12-04-sprint-4.md): T40 adds the schemas and
route stubs, T44 implements them. Do not register routers anywhere else.
"""

from fastapi import APIRouter

router = APIRouter(tags=["search"])
