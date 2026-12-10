"""Extract and commit memories from completed turns in order."""

import asyncio
from collections import Counter
from functools import partial

from youjian.agent.memory import MemoryExtractor
from youjian.application import Clock
from youjian.observability import operation
from youjian.storage.jobs import JobStore
from youjian.storage.memories import MemoryStore, apply_memory_operations
from youjian.storage.settings import SettingsStore


class MemoryProcessor:
    """Extract one turn at a time using the memories committed by earlier turns."""

    def __init__(
        self,
        jobs: JobStore,
        memories: MemoryStore,
        settings: SettingsStore,
        extractor: MemoryExtractor,
        clock: Clock,
        interval_seconds: int,
    ) -> None:
        self.jobs = jobs
        self.memories = memories
        self.settings = settings
        self.extractor = extractor
        self.clock = clock
        self.interval_seconds = interval_seconds
        self._last_started: float | None = None

    async def drain(self) -> None:
        loop = asyncio.get_running_loop()
        while (job := self.jobs.next_memory()) is not None:
            if self._last_started is not None:
                remaining = self.interval_seconds - (loop.time() - self._last_started)
                if remaining > 0:
                    await asyncio.sleep(remaining)
            self._last_started = loop.time()
            with operation(
                "job.memory",
                stage="memory",
                conversation_id=str(job.conversation_id),
                message_id=str(job.message.id),
                job_id=job.sequence,
            ) as outcome:
                operations = await self.extractor.extract(
                    self.settings.get().services["llm"],
                    self.memories.current(),
                    self.jobs.turn_context(job),
                    job.message.created_at,
                    job.timezone,
                )
                self.jobs.finish_memory(
                    job, partial(apply_memory_operations, operations=operations, at=self.clock())
                )
                counts = Counter(operation.action for operation in operations)
                outcome.update(
                    operation_count=len(operations),
                    add_count=counts["add"],
                    update_count=counts["update"],
                    invalidate_count=counts["invalidate"],
                )
