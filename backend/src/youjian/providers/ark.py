"""Dialogue and single-image generation through the official Ark Runtime SDK."""

import base64
from collections.abc import Sequence

from arkruntime.types.images.create_image_generation_request_param import (
    CreateImageGenerationRequestParam,
)
from arkruntime.types.images.image_generation_response import ImageGenerationResponse
from arkruntime.types.images.response_format import ResponseFormat

from youjian.models import MediaContent, ServiceConfig
from youjian.providers.chat import ChatLine, ChatMessage, ChatTurn, JsonSchemaFormat, ToolDefinition
from youjian.providers.images import GeneratedImage, read_image_response
from youjian.providers.inference_clients import ark_client, sdk_chat_turn, sdk_errors
from youjian.providers.transport import ProviderHTTP, ServiceEndpoint, provider_error


class ArkModels:
    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def complete(
        self,
        config: ServiceConfig,
        messages: Sequence[ChatLine],
        *,
        response_format: JsonSchemaFormat | None = None,
    ) -> str:
        return (
            await self.complete_turn(config, messages, response_format=response_format)
        ).require_text()

    async def complete_turn(
        self,
        config: ServiceConfig,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition] = (),
        *,
        response_format: JsonSchemaFormat | None = None,
    ) -> ChatTurn:
        endpoint = ServiceEndpoint.from_config("llm", config)
        completions = ark_client(self.http, endpoint).chat.completions
        return await sdk_chat_turn(
            endpoint,
            completions.with_streaming_response.create,
            messages,
            tools,
            response_format=response_format,
        )

    async def check_image(self, config: ServiceConfig, prompt: str) -> None:
        image = await self._generate_image(config, prompt)
        await image.check_receipt(self.http)

    async def image(
        self, config: ServiceConfig, prompt: str, *, reference: MediaContent | None = None
    ) -> MediaContent:
        image = await self._generate_image(config, prompt, reference=reference)
        return await image.download(self.http)

    async def _generate_image(
        self, config: ServiceConfig, prompt: str, *, reference: MediaContent | None = None
    ) -> GeneratedImage:
        endpoint = ServiceEndpoint.from_config("image", config)
        request: CreateImageGenerationRequestParam = {
            "model": endpoint.model,
            "prompt": prompt,
            "response_format": ResponseFormat.url,
            "watermark": True,
        }
        if reference is not None:
            encoded = base64.b64encode(reference.data).decode("ascii")
            request["image"] = f"data:{reference.mime_type};base64,{encoded}"
        with sdk_errors("image"):
            response = await ark_client(self.http, endpoint).images.generate(**request)
        if not isinstance(response, ImageGenerationResponse):
            raise provider_error("image")
        return read_image_response(response.model_dump())
