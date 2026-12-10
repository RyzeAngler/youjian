"""Run the proactive scan during the API server's lifetime."""

import asyncio
import logging
from random import uniform

from youjian.application.visits import VisitService
from youjian.observability import event

_MIN_SCAN_SECONDS = 60
_MAX_SCAN_SECONDS = 120


async def run_proactive(visits: VisitService) -> None:
    """Check at a jittered interval while leaving other workers free to run."""
    event(
        "proactive.worker.started",
        min_interval_seconds=_MIN_SCAN_SECONDS,
        max_interval_seconds=_MAX_SCAN_SECONDS,
    )
    while True:
        await asyncio.sleep(uniform(_MIN_SCAN_SECONDS, _MAX_SCAN_SECONDS))
        try:
            await visits.tick()
        except Exception as exc:
            event("proactive.scan.failed", level=logging.ERROR, error_type=type(exc).__name__)
