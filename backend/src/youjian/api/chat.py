"""Conversations, visit receipts, message history, and current memories."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response

from youjian.api.dependencies import Services
from youjian.api.inputs import (
    AUDIO_LIMIT,
    JSON_CONTENT_TYPE,
    MULTIPART_CONTENT_TYPE,
    json_input,
    media_type,
    unsupported,
    upload,
    upload_schema,
)
from youjian.application.messages import SendInput
from youjian.binary_media import AUDIO_UPLOAD_TYPES
from youjian.models import (
    Conversation,
    ConversationList,
    ConversationVisit,
    MemoryList,
    Message,
    MessagePage,
    TextMessageInput,
)
from youjian.observability import event

router = APIRouter()
IdempotencyKey = Annotated[UUID, Header(alias="Idempotency-Key")]


@router.get("/conversations", operation_id="listConversations")
async def conversations(services: Services) -> ConversationList:
    return ConversationList(
        items=[
            Conversation(
                id=services.chat.conversation_id(),
                character_name=services.settings.get().persona.name,
            )
        ]
    )


@router.post(
    "/conversations/{conversation_id}/visits",
    status_code=201,
    operation_id="createConversationVisit",
)
async def visit(
    conversation_id: UUID, idempotency_key: IdempotencyKey, response: Response, services: Services
) -> ConversationVisit:
    receipt = await services.visits.visit(conversation_id, idempotency_key)
    response.headers["Location"] = f"/api/v1/conversations/{conversation_id}/visits/{receipt.id}"
    return receipt


@router.get("/conversations/{conversation_id}/messages", operation_id="listConversationMessages")
async def messages(
    conversation_id: UUID,
    services: Services,
    before: Annotated[str | None, Query(min_length=1)] = None,
    after: Annotated[str | None, Query(min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> MessagePage:
    page = services.chat.list_messages(conversation_id, before, after, limit)
    if after is None or page.items:
        event(
            "chat.history.read",
            conversation_id=str(conversation_id),
            page_type="older" if before else "newer" if after else "initial",
            message_count=len(page.items),
            has_more=page.has_more,
        )
    return page


@router.post(
    "/conversations/{conversation_id}/messages",
    status_code=201,
    operation_id="createConversationMessage",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                JSON_CONTENT_TYPE: {"schema": TextMessageInput.model_json_schema()},
                MULTIPART_CONTENT_TYPE: upload_schema("audio"),
            },
        },
    },
)
async def send_message(
    conversation_id: UUID,
    idempotency_key: IdempotencyKey,
    request: Request,
    response: Response,
    services: Services,
) -> Message:
    services.chat.require_conversation(conversation_id)
    content_type = media_type(request.headers.get("content-type"))
    if content_type == JSON_CONTENT_TYPE:
        value = await json_input(request, TextMessageInput)
        message = SendInput(text=value.text)
    elif content_type == MULTIPART_CONTENT_TYPE:
        value = await upload(request, "audio", AUDIO_UPLOAD_TYPES, AUDIO_LIMIT)
        message = SendInput(audio=value)
    else:
        raise unsupported("请提交文字或上传一段录音。")
    result = await services.sender.send(conversation_id, idempotency_key, message)
    services.reply_lane.wake()
    response.headers["Location"] = f"/api/v1/conversations/{conversation_id}/messages/{result.id}"
    return result


@router.get("/memories", operation_id="listMemories")
async def memories(services: Services) -> MemoryList:
    items = services.memories.current()
    event("memory.list.read", memory_count=len(items))
    return MemoryList(items=items)
