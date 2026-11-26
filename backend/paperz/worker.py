"""Worker entrypoint (``python -m paperz.worker``).

Placeholder until T6 implements the paper-queue dispatcher and the Procrastinate maintenance
lane. It only stays alive and exits cleanly on SIGTERM/SIGINT, so the compose stack is complete.
"""

import asyncio
import logging
import signal

from paperz.core.settings import get_settings

logger = logging.getLogger("paperz.worker")


async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    logger.info("paperz worker placeholder started (dispatcher arrives with T6)")
    await stop.wait()
    logger.info("paperz worker stopping")


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    asyncio.run(run())


if __name__ == "__main__":
    main()
