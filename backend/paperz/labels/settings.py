"""The ``labels.labelling`` setting: the shared labelling configuration of the one label
vocabulary (follow-up round 2026-12-14, migration 0022).

``settings['labels.labelling']`` holds a :class:`~paperz.contracts.labels.LabellingSettings`
(``{guidance, max_labels_per_paper, version}``), seeded by migration 0022. :func:`load_labelling`
validates the stored JSON with that model and falls back to the shipped defaults when the row is
missing or invalid (a bad row must not break the worker). :func:`save_labelling` writes the row,
bumping ``version`` only when ``guidance`` or ``max_labels_per_paper`` really changed, and marks
every ``paper_labelings`` row stale on a bump.
"""

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SettingKey
from paperz.contracts.labels import LabellingSettings
from paperz.models.labels import PaperLabeling
from paperz.models.ops import Setting

__all__ = ["load_labelling", "save_labelling"]


async def load_labelling(session: AsyncSession) -> LabellingSettings:
    """The current ``labels.labelling`` setting validated as
    :class:`~paperz.contracts.labels.LabellingSettings`; the shipped defaults when the row is
    missing or invalid."""
    value = (
        await session.execute(
            select(Setting.value).where(Setting.key == SettingKey.LABELS_LABELLING)
        )
    ).scalar_one_or_none()
    if value is None:
        return LabellingSettings()
    try:
        return LabellingSettings.model_validate(value)
    except ValidationError:
        return LabellingSettings()


async def save_labelling(
    session: AsyncSession,
    *,
    guidance: str | None = None,
    max_labels_per_paper: int | None = None,
) -> LabellingSettings:
    """Write the ``labels.labelling`` row, bumping ``version`` **only when a value really
    changed** (and then marking every ``paper_labelings`` row stale, so the labelling backfill
    re-runs them). Returns the resulting settings. ``None`` arguments leave the stored value
    untouched."""
    current = await load_labelling(session)
    new_guidance = current.guidance if guidance is None else guidance
    new_max = current.max_labels_per_paper if max_labels_per_paper is None else max_labels_per_paper
    changed = new_guidance != current.guidance or new_max != current.max_labels_per_paper
    next_settings = LabellingSettings(
        guidance=new_guidance,
        max_labels_per_paper=new_max,
        version=current.version + 1 if changed else current.version,
    )
    row = await session.get(Setting, SettingKey.LABELS_LABELLING)
    if row is None:
        row = Setting(key=SettingKey.LABELS_LABELLING, value=next_settings.model_dump())
        session.add(row)
    else:
        row.value = next_settings.model_dump()
    if changed:
        await session.execute(update(PaperLabeling).values(stale=True))
    await session.flush()
    return next_settings
