"""Fake pipeline steps for tests (T6 ships these; T7 implements the real steps in
``pipeline/steps/``).

:class:`FakeStep` records every invocation and delegates its result to a handler, so tests can
script ``continue`` / ``park`` / ``done`` / ``defer``, exceptions and
:class:`SourceUnavailable`, add delays, or drive behaviour from the database.
"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from paperz.contracts.pipeline import PIPELINE_ORDER, StepContext, StepName, StepResult

Handler = Callable[[StepContext], Awaitable[StepResult] | StepResult]


@dataclass(frozen=True)
class StepCall:
    """One recorded invocation of a fake step."""

    step: StepName
    paper_id: UUID
    queue_item_id: UUID


class FakeStep:
    """A :class:`Step` that records calls and returns what its handler says."""

    def __init__(
        self,
        name: StepName,
        handler: Handler | None = None,
        *,
        delay_s: float = 0.0,
    ) -> None:
        self.name = name
        self.calls: list[StepCall] = []
        self._handler: Handler = handler or (lambda ctx: _proceed())
        self._delay_s = delay_s

    async def run(self, ctx: StepContext) -> StepResult:
        self.calls.append(
            StepCall(step=self.name, paper_id=ctx.paper_id, queue_item_id=ctx.queue_item_id)
        )
        result = self._handler(ctx)
        if inspect.isawaitable(result):
            result = await result
        if self._delay_s:
            await asyncio.sleep(self._delay_s)
        return result


async def _proceed() -> StepResult:
    return StepResult.proceed()


def fake_steps(**handlers: Handler) -> dict[StepName, FakeStep]:
    """A full step mapping of :class:`FakeStep`, one per pipeline step.

    ``handlers`` maps step names to handlers; missing steps just ``continue``.
    """
    return {name: FakeStep(name, handlers.get(name)) for name in PIPELINE_ORDER}
