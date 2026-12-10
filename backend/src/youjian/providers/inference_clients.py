"""Create inference clients and read bounded responses over the shared HTTP pool."""

import logging
import re
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import AbstractAsyncContextManager, contextmanager
from typing import Any, Protocol

import httpx
from arkruntime import AsyncArk
from arkruntime._exceptions import ArkAPIError, ArkAPIStatusError
from openai import APIStatusError, AsyncOpenAI, OpenAIError, omit

from youjian.models import ServiceName
from youjian.observability import event
from youjian.providers.chat import (
    ChatMessage,
    ChatTurn,
    JsonSchemaFormat,
    ToolDefinition,
    read_chat_turn,
)
from youjian.providers.transport import (
    JSON_LIMIT,
    ProviderHTTP,
    ServiceEndpoint,
    decode_json,
    provider_error,
    provider_status_error,
    read_bounded,
)


class ByteResponse(Protocol):
    def iter_bytes(self) -> AsyncIterator[bytes]: ...


class ChatRequest(Protocol):
    def __call__(self, **options: Any) -> AbstractAsyncContextManager[ByteResponse]: ...


def _diagnostic_token(value: object) -> str | None:
    """Keep only bounded, single-token provider codes and identifiers."""
    return value if isinstance(value, str) and re.fullmatch(r"[\w.-]{1,128}", value, re.ASCII) else None


def ark_client(http: ProviderHTTP, endpoint: ServiceEndpoint) -> AsyncArk:
    with sdk_errors(endpoint.service):
        return AsyncArk(
            api_key=endpoint.api_key,
            ak="",
            sk="",
            base_url=endpoint.base_url,
            http_client=http.client,
            timeout=http.client.timeout,
            max_retries=0,
        )


def openai_client(http: ProviderHTTP, endpoint: ServiceEndpoint) -> AsyncOpenAI:
    with sdk_errors(endpoint.service):
        return AsyncOpenAI(
            api_key=endpoint.api_key,
            admin_api_key="",
            organization="",
            project="",
            webhook_secret="",
            base_url=endpoint.base_url,
            http_client=http.client,
            timeout=http.client.timeout,
            max_retries=0,
            default_headers={
                **endpoint.headers(),
                "OpenAI-Organization": omit,
                "OpenAI-Project": omit,
            },
        )


@contextmanager
def sdk_errors(service: ServiceName) -> Iterator[None]:
    """Keep SDK response bodies and credentials out of user-visible errors."""
    try:
        yield
    except (APIStatusError, ArkAPIStatusError) as exc:
        if service == "video" and isinstance(exc, ArkAPIStatusError):
            event(
                "provider.ark.video.rejected",
                level=logging.WARNING,
                upstream_status=exc.status_code,
                upstream_code=_diagnostic_token(exc.code),
                upstream_request_id=_diagnostic_token(
                    exc.response.headers.get("x-request-id") or exc.request_id
                ),
            )
        raise provider_status_error(service, exc.status_code, exc.code) from None
    except (OpenAIError, ArkAPIError, httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise provider_error(service) from None


async def sdk_binary(
    service: ServiceName,
    request: AbstractAsyncContextManager[ByteResponse],
    max_bytes: int,
) -> bytes:
    with sdk_errors(service):
        async with request as response:
            return await read_bounded(service, response.iter_bytes(), max_bytes)


async def sdk_json(
    service: ServiceName,
    request: AbstractAsyncContextManager[ByteResponse],
    max_bytes: int = JSON_LIMIT,
) -> Any:
    return decode_json(service, await sdk_binary(service, request, max_bytes))


async def sdk_chat_turn(
    endpoint: ServiceEndpoint,
    create: ChatRequest,
    messages: Sequence[ChatMessage],
    tools: Sequence[ToolDefinition],
    *,
    response_format: JsonSchemaFormat | None = None,
) -> ChatTurn:
    options: dict[str, Any] = {"model": endpoint.model, "messages": list(messages)}
    if tools:
        options["tools"] = list(tools)
    if response_format is not None:
        options["response_format"] = response_format
    return read_chat_turn(
        await sdk_json("llm", create(**options)), structured=response_format is not None
    )
