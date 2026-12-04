"""Shared PDF annotations (design §4.6, §9.3).

Placeholder pre-registered by T39 (planning/2026-12-04-sprint-4.md): T40 adds the schemas and
route stubs, T45 implements them. Do not register routers anywhere else.
"""

from fastapi import APIRouter

router = APIRouter(tags=["annotations"])
