"""Default step registry for ``python -m paperz.worker``.

T7 implements the real steps in ``paperz/pipeline/steps/`` and exposes them as a no-argument
``build_steps() -> dict[StepName, Step]`` there; the worker picks that up automatically. Until
T7 merges, every step is a :class:`~paperz.pipeline.base.NoopStep` (sprint 1: ``parse`` and
``analyze`` are no-ops anyway, and the queue machinery is what is being built here).
"""

import logging
from collections.abc import Mapping

from paperz.contracts.pipeline import PIPELINE_ORDER, Step, StepName
from paperz.pipeline.base import NoopStep

logger = logging.getLogger("paperz.queue.registry")

#: Procrastinate lane for maintenance work (design §6.7), concurrency 1, no tasks yet.
MAINTENANCE_QUEUE = "maintenance"


def build_default_steps() -> Mapping[StepName, Step]:
    try:
        from paperz.pipeline.steps import build_steps  # type: ignore[attr-defined]

        steps = dict(build_steps())
        missing = [name for name in PIPELINE_ORDER if name not in steps]
        if missing:
            raise ValueError(f"T7 build_steps() is missing steps: {missing}")
        return steps
    except ImportError:
        logger.info("paperz.pipeline.steps.build_steps not available yet; using no-op steps")
        return {name: NoopStep(name) for name in PIPELINE_ORDER}
