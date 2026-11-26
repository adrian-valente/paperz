"""Child-process entry point for the multi-process dispatcher tests (T6).

Run as a module from the ``backend/`` directory with ``PAPERZ_DATABASE_URL`` set::

    python -m tests.test_queue_mp_child --mode run-for --seconds 8 --step-delay 0.25 \
        --log /tmp/child.log
    python -m tests.test_queue_mp_child --mode run-for --seconds 10 --step-delay 0.05 \
        --slow-step pdf_search --slow-seconds 30 --stale 0.3 --log /tmp/child.log

Each fake step appends ``<step>:<paper_id>`` to ``--log`` (so the parent can see exactly which
steps ran in which process) and sleeps ``--step-delay`` (or ``--slow-seconds`` for
``--slow-step``). The dispatcher runs until ``--seconds`` elapse or SIGTERM/SIGINT arrives
(SIGTERM exits cleanly after the current step, like ``paperz.worker``).
"""

import argparse
import asyncio
import contextlib
import os
import signal
import sys
from typing import IO

from paperz.contracts.pipeline import (
    PIPELINE_ORDER,
    StepContext,
    StepName,
    StepResult,
)
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings
from paperz.pipeline.base import Pipeline
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.fakes import Handler, fake_steps


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["run-for"], default="run-for")
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--step-delay", type=float, default=0.0)
    parser.add_argument("--slow-step", type=str, default=None)
    parser.add_argument("--slow-seconds", type=float, default=30.0)
    parser.add_argument("--stale", type=float, default=30.0, help="stale_heartbeat_s")
    parser.add_argument("--heartbeat", type=float, default=0.2, help="heartbeat_interval_s")
    parser.add_argument("--poll", type=float, default=0.05)
    parser.add_argument("--log", type=str, default=None)
    return parser.parse_args(argv)


async def amain(argv: list[str], log: IO[str] | None) -> int:
    args = parse_args(argv)
    settings = Settings(database_url=os.environ["PAPERZ_DATABASE_URL"], env="test")
    engine = create_engine(settings)
    sm = create_sessionmaker(engine)

    def handler_for(name: StepName) -> Handler:
        async def handler(ctx: StepContext) -> StepResult:
            if log is not None:
                log.write(f"{name.value}:{ctx.paper_id}\n")
            if args.slow_step == name.value:
                await asyncio.sleep(args.slow_seconds)
            elif args.step_delay:
                await asyncio.sleep(args.step_delay)
            return StepResult.proceed()

        return handler

    steps = fake_steps(**{name: handler_for(name) for name in PIPELINE_ORDER})
    pipeline = Pipeline(steps)
    config = DispatcherConfig(
        poll_interval_s=args.poll,
        heartbeat_interval_s=args.heartbeat,
        stale_heartbeat_s=args.stale,
        recover_interval_s=0.1,
    )
    dispatcher = Dispatcher(sm, pipeline, config)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    task = asyncio.create_task(dispatcher.run(stop))
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=args.seconds)
    stop.set()
    await task
    await engine.dispose()
    return 0


def main() -> None:
    args = parse_args(sys.argv[1:])
    log = open(args.log, "a", buffering=1) if args.log else None  # noqa: SIM115 (closed in finally below)
    try:
        code = asyncio.run(amain(sys.argv[1:], log))
    finally:
        if log is not None:
            log.close()
    sys.exit(code)


if __name__ == "__main__":
    main()
