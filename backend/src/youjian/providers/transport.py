"""HTTP requests with bounded bodies and provider secrets kept on the server."""

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from youjian.models import ApiError, ServiceConfig, ServiceName

SERVICE_LABELS: dict[ServiceName, str] = {
    "llm": "对话",
    "stt": "语音识别",
    "tts": "语音合成",
    "image": "图像生成",
    "video": "视频生成",
}
JSON_LIMIT = 2 * 1024 * 1024
IMAGE_LIMIT = 24 * 1024 * 1024
AUDIO_LIMIT = 20 * 1024 * 1024
VIDEO_LIMIT = 64 * 1024 * 1024


def provider_error(service: ServiceName) -> ApiError:
    """Describe a failure without echoing credentials or provider payloads."""
    return ApiError(
        502,
        "provider_failed",
        f"{SERVICE_LABELS[service]}服务调用失败，请重试或检查设置。",
        service,
    )


def configured(config: ServiceConfig) -> bool:
    """Report whether a service has all three request settings."""
    return bool(config.base_url and config.model and config.api_key is not None)


@dataclass(frozen=True)
class ServiceEndpoint:
    """A validated request target, keeping the credential out of repr."""

    base_url: str
    model: str
    config: ServiceConfig
    service: ServiceName

    @classmethod
    def from_config(cls, service: ServiceName, config: ServiceConfig) -> "ServiceEndpoint":
        if not config.base_url or not config.model or config.api_key is None:
            raise ApiError(
                503,
                "service_not_configured",
                f"请先在设置中配置{SERVICE_LABELS[service]}服务。",
                service,
            )
        return cls(config.base_url.rstrip("/"), config.model, config, service)

    def headers(self) -> dict[str, str]:
        assert self.config.api_key is not None
        return {"Authorization": f"Bearer {self.config.api_key.get_secret_value()}"}


class ProviderHTTP:
    """Use a pooled client and normalize external errors for the rest of the app."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def json(
        self,
        endpoint: ServiceEndpoint,
        method: str,
        path: str,
        *,
        max_bytes: int = JSON_LIMIT,
        **options: Any,
    ) -> Any:
        """Fetch and decode a JSON response from a configured service."""
        content = await self.binary(endpoint, method, path, max_bytes=max_bytes, **options)
        try:
            return json.loads(content)
        except (ValueError, RecursionError) as exc:
            raise provider_error(endpoint.service) from exc

    async def binary(
        self,
        endpoint: ServiceEndpoint,
        method: str,
        path: str,
        *,
        max_bytes: int,
        base_url: str | None = None,
        extra_headers: dict[str, str] | None = None,
        **options: Any,
    ) -> bytes:
        """Call an API path and attach the secret for this specific service."""
        return await self._request(
            endpoint.service,
            method,
            f"{base_url or endpoint.base_url}{path}",
            headers={**endpoint.headers(), **(extra_headers or {})},
            max_bytes=max_bytes,
            **options,
        )

    async def public_media(self, service: ServiceName, url: str, max_bytes: int) -> bytes:
        """Fetch a provider-supplied media link without an Authorization header."""
        try:
            parts = urlsplit(url)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.username is not None
            ):
                raise ValueError
        except ValueError as exc:
            raise provider_error(service) from exc
        return await self._request(service, "GET", url, max_bytes=max_bytes, follow_redirects=True)

    async def _request(
        self, service: ServiceName, method: str, url: str, *, max_bytes: int, **options: Any
    ) -> bytes:
        try:
            async with self.client.stream(method, url, **options) as response:
                response.raise_for_status()
                result = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(result) + len(chunk) > max_bytes:
                        raise provider_error(service)
                    result.extend(chunk)
                return bytes(result)
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
            raise provider_error(service) from exc
