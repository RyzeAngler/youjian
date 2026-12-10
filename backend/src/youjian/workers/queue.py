"""Wake and drain an ordered queue of persistent work."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from youjian.observability import event


class WorkLane:
    """Drain an ordered queue when signaled and leave it intact on shutdown."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.pending = asyncio.Event()

    def wake(self) -> None:
        self.pending.set()

    async def run(self, drain: Callable[[], Awaitable[None]]) -> None:
        self.wake()
        while True:
            await self.pending.wait()
            self.pending.clear()
            try:
                await drain()
            except Exception as exc:
                event(
                    "worker.retry",
                    level=logging.ERROR,
                    lane=self.name,
                    error_type=type(exc).__name__,
                    delay_ms=1000,
                )
                await asyncio.sleep(1)
                self.wake()
