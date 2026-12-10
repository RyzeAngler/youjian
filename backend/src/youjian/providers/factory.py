"""Select model adapters from the configured API endpoint."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from youjian.models import ApiError, MediaContent, ServiceConfig
from youjian.observability import operation
from youjian.providers.ark import ArkModels
from youjian.providers.chat import ChatLine, ChatMessage, ChatTurn, JsonSchemaFormat, ToolDefinition
from youjian.providers.endpoints import is_ark_endpoint, is_doubao_speech_endpoint
from youjian.providers.openai_compatible import OpenAIModels
from youjian.providers.speech.ark import ArkSpeech
from youjian.providers.speech.doubao import DoubaoVoice
from youjian.providers.transport import ProviderHTTP


class ProviderFactory:
    """Use OpenAI-compatible APIs and route native endpoints to their own adapters."""

    def __init__(self, http: ProviderHTTP) -> None:
        self._ark = ArkModels(http)
        self._ark_speech = ArkSpeech(http)
        self._compatible = OpenAIModels(http)
        self._doubao_speech = DoubaoVoice(http)

    def _text_and_images(self, config: ServiceConfig) -> ArkModels | OpenAIModels:
        return self._ark if is_ark_endpoint(config.base_url) else self._compatible

    def _speech(self, config: ServiceConfig) -> DoubaoVoice | OpenAIModels:
        return (
            self._doubao_speech if is_doubao_speech_endpoint(config.base_url) else self._compatible
        )

    @contextmanager
    def _dialogue_call(
        self,
        config: ServiceConfig,
        action: str,
        response_format: JsonSchemaFormat | None,
    ) -> Iterator[ArkModels | OpenAIModels]:
        adapter = self._text_and_images(config)
        schema_name = response_format["json_schema"]["name"] if response_format else None
        with operation(
            "provider.call",
            service="llm",
            adapter=type(adapter).__name__,
            action=action,
            response_schema=schema_name,
        ):
            yield adapter

    async def complete(
        self,
        config: ServiceConfig,
        messages: Sequence[ChatLine],
        *,
        response_format: JsonSchemaFormat | None = None,
    ) -> str:
        with self._dialogue_call(config, "text", response_format) as adapter:
            return await adapter.complete(config, messages, response_format=response_format)

    async def complete_turn(
        self,
        config: ServiceConfig,
        messages: Sequence[ChatMessage],
        tools: Sequence[ToolDefinition] = (),
        *,
        response_format: JsonSchemaFormat | None = None,
    ) -> ChatTurn:
        with self._dialogue_call(config, "turn", response_format) as adapter:
            return await adapter.complete_turn(
                config, messages, tools, response_format=response_format
            )

    async def check_image(self, config: ServiceConfig, prompt: str) -> None:
        adapter = self._text_and_images(config)
        with operation(
            "provider.call", service="image", adapter=type(adapter).__name__, action="check"
        ):
            await adapter.check_image(config, prompt)

    async def image(
        self, config: ServiceConfig, prompt: str, *, reference: MediaContent | None = None
    ) -> MediaContent:
        adapter = self._text_and_images(config)
        with operation(
            "provider.call",
            service="image",
            adapter=type(adapter).__name__,
            action="edit" if reference is not None else "generate",
        ):
            try:
                return await adapter.image(config, prompt, reference=reference)
            except ApiError as exc:
                if reference is None or exc.detail.code == "service_not_configured":
                    raise
                message = f"使用头像参考图生成自拍失败。{exc.detail.message}"
                if exc.detail.code in {"provider_invalid_request", "provider_invalid_endpoint"}:
                    message += "请确认图像接口和模型支持参考图编辑。"
                raise ApiError(exc.status_code, exc.detail.code, message, "image") from None

    async def transcribe(self, config: ServiceConfig, audio: MediaContent) -> str:
        adapter = self._speech(config)
        with operation(
            "provider.call", service="stt", adapter=type(adapter).__name__, action="transcribe"
        ):
            return await adapter.transcribe(config, audio)

    async def speak(self, config: ServiceConfig, text: str, voice: str | None) -> MediaContent:
        adapter = self._ark_speech if is_ark_endpoint(config.base_url) else self._speech(config)
        with operation(
            "provider.call", service="tts", adapter=type(adapter).__name__, action="synthesize"
        ):
            return await adapter.speak(config, text, voice)
