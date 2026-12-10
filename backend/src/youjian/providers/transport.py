"""HTTP requests with bounded bodies and provider secrets kept on the server."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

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
_ERROR_DETAILS = {
    "provider_authentication_failed": "的 API Key 无效或已过期，请检查设置。",
    "provider_permission_denied": "拒绝调用，请检查账号和 API Key 的授权。",
    "provider_payment_required": "的计费状态异常，请检查账户余额及服务的计费设置。",
    "provider_not_enabled": "的模型尚未开通或当前不可用，请在供应商控制台检查。",
    "provider_invalid_request": "的请求参数有误，请检查接口地址、模型或音色。",
    "provider_invalid_endpoint": "的接口地址或模型不存在，请检查设置及模型访问权限。",
    "provider_rate_limited": "的调用频率或配额已达上限，请稍后重试。",
    "provider_invalid_audio": "无法读取这段录音，请重新录制。",
    "provider_no_speech": "没有识别到语音，请重新录制。",
    "provider_tls_error": "的证书校验失败，请检查系统信任设置。",
    "video_reference_portrait_restricted": "判定参考图可能含有真人肖像，无法生成视频。可以请她拍一段不出镜的场景。",
}
_STATUS_ERRORS = {
    400: "provider_invalid_request",
    401: "provider_authentication_failed",
    402: "provider_payment_required",
    403: "provider_permission_denied",
    404: "provider_invalid_endpoint",
    422: "provider_invalid_request",
    429: "provider_rate_limited",
}
_ARK_ERRORS = {
    "AuthenticationError": "provider_authentication_failed",
    "AccountOverdueError": "provider_payment_required",
    "ModelNotOpen": "provider_not_enabled",
    "OperationDenied.ServiceNotOpen": "provider_not_enabled",
    "InvalidEndpointOrModel.ModelIDAccessDisabled": "provider_permission_denied",
    "InvalidEndpointOrModel.NotFound": "provider_invalid_endpoint",
    "MissingParameter": "provider_invalid_request",
    "InvalidParameter": "provider_invalid_request",
}


def provider_error(service: ServiceName, code: str = "provider_failed") -> ApiError:
    """Describe a failure without echoing credentials or provider payloads."""
    detail = _ERROR_DETAILS.get(code, "调用失败，请重试或检查设置。")
    return ApiError(502, code, f"{SERVICE_LABELS[service]}服务{detail}", service)


def provider_status_error(
    service: ServiceName, status: int | None, ark_code: object = None
) -> ApiError:
    """Map known status codes to diagnostics without reflecting provider messages."""
    if service == "video" and ark_code == "InputImageSensitiveContentDetected.PrivacyInformation":
        return provider_error(service, "video_reference_portrait_restricted")
    code = _ARK_ERRORS.get(ark_code) if isinstance(ark_code, str) else None
    status_code = _STATUS_ERRORS.get(status) if status is not None else None
    return provider_error(service, code or status_code or "provider_failed")


@dataclass(frozen=True)
class ServiceEndpoint:
    """A validated request target, keeping the credential out of repr."""

    base_url: str
    model: str
    service: ServiceName
    _api_key: SecretStr = field(repr=False)

    @classmethod
    def from_config(cls, service: ServiceName, config: ServiceConfig) -> "ServiceEndpoint":
        if not config.base_url or not config.model or config.api_key is None:
            raise ApiError(
                503,
                "service_not_configured",
                f"请先在设置中配置{SERVICE_LABELS[service]}服务。",
                service,
            )
        return cls(config.base_url.rstrip("/"), config.model, service, config.api_key)

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    @property
    def api_key(self) -> str:
        return self._api_key.get_secret_value()


async def read_bounded(service: ServiceName, chunks: AsyncIterator[bytes], max_bytes: int) -> bytes:
    """Limit the number of decoded bytes retained from a provider response."""
    result = bytearray()
    async for chunk in chunks:
        if len(result) + len(chunk) > max_bytes:
            raise provider_error(service)
        result.extend(chunk)
    return bytes(result)


def decode_json(service: ServiceName, content: bytes) -> Any:
    try:
        return json.loads(content)
    except (ValueError, RecursionError):
        raise provider_error(service) from None


def validate_media_url(service: ServiceName, url: str) -> None:
    """Require a provider media reference that can be fetched without credentials."""
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.port == 0
        ):
            raise ValueError
    except ValueError:
        raise provider_error(service) from None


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
        return decode_json(endpoint.service, content)

    async def binary(
        self,
        endpoint: ServiceEndpoint,
        method: str,
        path: str,
        *,
        max_bytes: int,
        base_url: str | None = None,
        headers: dict[str, str] | None = None,
        extra_headers: dict[str, str] | None = None,
        **options: Any,
    ) -> bytes:
        """Call an API path and attach the secret for this specific service."""
        return await self._request(
            endpoint.service,
            method,
            f"{base_url or endpoint.base_url}{path}",
            headers={
                **(headers if headers is not None else endpoint.headers()),
                **(extra_headers or {}),
            },
            max_bytes=max_bytes,
            **options,
        )

    async def public_media(self, service: ServiceName, url: str, max_bytes: int) -> bytes:
        """Fetch a provider-supplied media link without an Authorization header."""
        validate_media_url(service, url)
        return await self._request(service, "GET", url, max_bytes=max_bytes, follow_redirects=True)

    async def _request(
        self, service: ServiceName, method: str, url: str, *, max_bytes: int, **options: Any
    ) -> bytes:
        try:
            async with self.client.stream(method, url, **options) as response:
                response.raise_for_status()
                return await read_bounded(service, response.aiter_bytes(), max_bytes)
        except httpx.HTTPStatusError as exc:
            raise provider_status_error(service, exc.response.status_code) from None
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
            raise provider_error(service) from None
