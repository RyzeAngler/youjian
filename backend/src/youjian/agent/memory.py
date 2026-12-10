"""Extract durable memory updates from a completed conversational turn."""

import asyncio
import logging
from collections.abc import Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from youjian.agent.prompts import (
    MEMORY_EXTRACTOR_PROMPT,
    RELATIONSHIP_MEMORY_GUIDANCE,
    compact_json,
    local_time_label,
    memories_json,
    render_prompt,
)
from youjian.agent.structured import json_object, strict_response_format
from youjian.models import ApiError, MemoryItem, Schema, ServiceConfig
from youjian.models.memory import MemoryOperation
from youjian.observability import event
from youjian.providers.chat import ChatLine, TextGenerator


class MemoryExtraction(Schema):
    operations: list[MemoryOperation]


_MEMORY_FORMAT = strict_response_format("memory_extraction", MemoryExtraction)


class MemoryExtractor:
    """Turn compatible model output into safe, typed memory updates."""

    def __init__(self, model: TextGenerator) -> None:
        self.model = model

    async def extract(
        self,
        config: ServiceConfig,
        memories: Sequence[MemoryItem],
        turn: Sequence[ChatLine],
        sent_at: datetime,
        timezone: str,
    ) -> list[MemoryOperation]:
        """Use the time of the original turn to resolve relative dates."""
        zone = ZoneInfo(timezone)
        prompt = render_prompt(
            MEMORY_EXTRACTOR_PROMPT + RELATIONSHIP_MEMORY_GUIDANCE,
            {
                "current_local_datetime": local_time_label(sent_at.astimezone(zone)),
                "timezone": timezone,
                "existing_memories_json": memories_json(memories, zone),
                "recent_turn": compact_json(turn),
            },
        )
        messages: list[ChatLine] = [
            {"role": "system", "content": prompt},
            {
                "role": "user",
                "content": "请整理刚才的一轮对话。事件的 fact 写事件本身，相对日期换算后放入 event_at。",
            },
        ]
        for attempt in range(2):
            try:
                raw = await self.model.complete(config, messages, response_format=_MEMORY_FORMAT)
                break
            except ApiError as exc:
                if attempt or exc.detail.code not in {"provider_failed", "provider_rate_limited"}:
                    event(
                        "memory.extraction.skipped",
                        level=logging.WARNING,
                        error_code=exc.detail.code,
                        attempt=attempt + 1,
                    )
                    return []
                event(
                    "memory.extraction.retry",
                    level=logging.WARNING,
                    error_code=exc.detail.code,
                    attempt=attempt + 1,
                    delay_ms=400,
                )
                await asyncio.sleep(0.4)

        body = json_object(raw)
        if (
            body is None
            or body.keys() != MemoryExtraction.model_fields.keys()
            or not isinstance(values := body["operations"], list)
        ):
            event("memory.extraction.invalid_response", level=logging.WARNING)
            return []

        existing_ids = {memory.id for memory in memories}
        operations: list[MemoryOperation] = []
        for value in values:
            # Nullable wire fields are required even though local callers may use defaults.
            if not isinstance(value, dict) or value.keys() != MemoryOperation.model_fields.keys():
                continue
            try:
                operation = MemoryOperation.model_validate(value, context=zone)
            except ValidationError:
                continue
            if operation.target_id is None or operation.target_id in existing_ids:
                operations.append(operation)
        if len(operations) != len(values):
            event(
                "memory.extraction.discarded",
                level=logging.WARNING,
                rejected_count=len(values) - len(operations),
                accepted_count=len(operations),
            )
        return operations
