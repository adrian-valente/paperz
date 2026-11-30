"""Label pools, labels, paper labels and the labelling backfill (design §4.5, §6.5c, §9.5).

Placeholder pre-registered by T28 (planning/2026-11-30-sprint-3.md): T30 adds the schemas and
route stubs, T33 implements them. Do not register routers anywhere else.
"""

from fastapi import APIRouter

router = APIRouter(tags=["labels"])
