"""Asynchronous video jobs for Ark, compatible gateways, and DashScope."""

import asyncio
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote, urlsplit

from arkruntime.types.content_generation import ContentType

from youjian.binary_media import video_mime_type
from youjian.models import MediaContent, ServiceConfig
from youjian.observability import event, operation
from youjian.providers.endpoints import is_ark_endpoint
from youjian.providers.inference_clients import ark_client, openai_client, sdk_errors, sdk_json
from youjian.providers.transport import (
    VIDEO_LIMIT,
    ProviderHTTP,
    ServiceEndpoint,
    provider_error,
    provider_status_error,
)

_DASHSCOPE_PATH = "/services/aigc/video-generation/video-synthesis"
_DASHSCOPE_HOSTS = frozenset(
    {"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com", "dashscope-us.aliyuncs.com"}
)
_PORTRAIT_VIDEO_SIZE = "720x1280"


@dataclass(frozen=True)
class VideoStatus:
    """A pending status or the location of the finished clip."""

    ready: bool
    media_url: str | None = None


class VideoBackend(Protocol):
    async def submit(self, endpoint: ServiceEndpoint, prompt: str) -> str: ...
    async def poll(self, endpoint: ServiceEndpoint, remote_id: str) -> VideoStatus: ...
    async def download(
        self, endpoint: ServiceEndpoint, remote_id: str, status: VideoStatus
    ) -> bytes: ...


class CompatibleVideo:
    """Use the /videos multipart request and status endpoints."""

    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def submit(self, endpoint: ServiceEndpoint, prompt: str) -> str:
        videos = openai_client(self.http, endpoint).videos.with_streaming_response
        data = await sdk_json(
            "video",
            videos.create(
                model=endpoint.model,
                prompt=prompt,
                seconds="4",
                size=_PORTRAIT_VIDEO_SIZE,
            ),
        )
        try:
            return _job_id(data["id"], data["status"], {"queued", "in_progress", "completed"})
        except (KeyError, TypeError, ValueError) as exc:
            raise provider_error("video") from exc

    async def poll(self, endpoint: ServiceEndpoint, remote_id: str) -> VideoStatus:
        videos = openai_client(self.http, endpoint).videos.with_streaming_response
        data = await sdk_json("video", videos.retrieve(remote_id))
        try:
            status = data["status"]
            if status in {"queued", "in_progress"}:
                return VideoStatus(ready=False)
            if status == "completed":
                return VideoStatus(ready=True)
        except (KeyError, TypeError) as exc:
            raise provider_error("video") from exc
        raise provider_error("video")

    async def download(
        self, endpoint: ServiceEndpoint, remote_id: str, status: VideoStatus
    ) -> bytes:
        return await self.http.binary(
            endpoint,
            "GET",
            f"/videos/{quote(remote_id, safe='')}/content",
            max_bytes=VIDEO_LIMIT,
            follow_redirects=True,
        )


class ArkVideo:
    """Use the official Ark task API and fetch the clip from a signed URL."""

    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def submit(self, endpoint: ServiceEndpoint, prompt: str) -> str:
        with sdk_errors("video"):
            task = await ark_client(self.http, endpoint).content_generation.tasks.create(
                model=endpoint.model,
                content=[{"type": ContentType.text, "text": prompt}],
                duration=4,
                resolution="480p",
                ratio="9:16",
                watermark=True,
                generate_audio=False,
            )
        # Ark normally returns only an ID. An explicit error still takes precedence.
        error = getattr(task, "error", None)
        if error or getattr(task, "status", None) in ("failed", "cancelled", "expired"):
            code = error.get("code") if isinstance(error, dict) else None
            raise provider_status_error("video", None, code)
        try:
            return _validate_job_id(task.id)
        except (AttributeError, ValueError):
            raise provider_error("video") from None

    async def poll(self, endpoint: ServiceEndpoint, remote_id: str) -> VideoStatus:
        with sdk_errors("video"):
            result = await ark_client(self.http, endpoint).content_generation.tasks.get(
                task_id=quote(remote_id, safe="")
            )
        status = getattr(result, "status", None)
        if status in ("queued", "running"):
            return VideoStatus(ready=False)
        url = getattr(getattr(result, "content", None), "video_url", None)
        if status == "succeeded" and isinstance(url, str) and url:
            return VideoStatus(ready=True, media_url=url)
        code = getattr(getattr(result, "error", None), "code", None)
        raise provider_status_error("video", None, code)

    async def download(
        self, endpoint: ServiceEndpoint, remote_id: str, status: VideoStatus
    ) -> bytes:
        if not status.media_url:
            raise provider_error("video")
        return await self.http.public_media("video", status.media_url, VIDEO_LIMIT)


class DashScopeVideo:
    """Use the DashScope video task API and fetch the clip from a signed URL."""

    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def submit(self, endpoint: ServiceEndpoint, prompt: str) -> str:
        data = await self.http.json(
            endpoint,
            "POST",
            _DASHSCOPE_PATH,
            base_url=endpoint.base_url.removesuffix(_DASHSCOPE_PATH),
            extra_headers={"X-DashScope-Async": "enable"},
            json=_dashscope_body(endpoint.model, prompt),
        )
        try:
            result = data["output"]
            return _job_id(
                result["task_id"], result["task_status"], {"PENDING", "RUNNING", "SUCCEEDED"}
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise provider_error("video") from exc

    async def poll(self, endpoint: ServiceEndpoint, remote_id: str) -> VideoStatus:
        data = await self.http.json(
            endpoint,
            "GET",
            f"/tasks/{quote(remote_id, safe='')}",
            base_url=endpoint.base_url.removesuffix(_DASHSCOPE_PATH),
        )
        try:
            result = data["output"]
            status = result["task_status"]
            if status in {"PENDING", "RUNNING"}:
                return VideoStatus(ready=False)
            if status == "SUCCEEDED" and isinstance(result.get("video_url"), str):
                return VideoStatus(ready=True, media_url=result["video_url"])
        except (KeyError, TypeError) as exc:
            raise provider_error("video") from exc
        raise provider_error("video")

    async def download(
        self, endpoint: ServiceEndpoint, remote_id: str, status: VideoStatus
    ) -> bytes:
        if not status.media_url:
            raise provider_error("video")
        return await self.http.public_media("video", status.media_url, VIDEO_LIMIT)


def _job_id(job_id: object, status: str, accepted: set[str]) -> str:
    if status not in accepted:
        raise ValueError("invalid video job status")
    return _validate_job_id(job_id)


def _validate_job_id(job_id: object) -> str:
    if (
        not isinstance(job_id, str)
        or not job_id.strip()
        or job_id in {".", ".."}
        or len(job_id) > 256
    ):
        raise ValueError("invalid video job")
    return job_id


def _model_variant(model: str, family: str) -> bool:
    return model == family or model.startswith(f"{family}-")


def _dashscope_body(model: str, prompt: str) -> dict[str, object]:
    parameters: dict[str, object] = {"size": "720*1280", "duration": 5}
    if _model_variant(model.casefold(), "wan3.0-video"):
        parameters = {"resolution": "720P", "ratio": "9:16", "duration": 5}
    return {"model": model, "input": {"prompt": prompt}, "parameters": parameters}


class VideoJobs:
    """Select a configured protocol, then poll and download one logical video job."""

    def __init__(
        self,
        http: ProviderHTTP,
        *,
        poll_interval: float = 3,
        timeout: float = 600,
    ) -> None:
        self.compatible = CompatibleVideo(http)
        self.dashscope = DashScopeVideo(http)
        self.ark = ArkVideo(http)
        self.poll_interval = poll_interval
        self.timeout = timeout

    def _backend(self, endpoint: ServiceEndpoint) -> VideoBackend:
        if is_ark_endpoint(endpoint.base_url):
            return self.ark
        parts = urlsplit(endpoint.base_url)
        host = parts.hostname or ""
        if parts.path.endswith(_DASHSCOPE_PATH) or (
            parts.scheme == "https"
            and parts.port in (None, 443)
            and parts.path == "/api/v1"
            and (host in _DASHSCOPE_HOSTS or host.endswith(".maas.aliyuncs.com"))
        ):
            return self.dashscope
        return self.compatible

    async def submit(self, config: ServiceConfig, prompt: str) -> str:
        endpoint = ServiceEndpoint.from_config("video", config)
        provider = self._backend(endpoint)
        with operation(
            "provider.call",
            service="video",
            adapter=type(provider).__name__,
            action="submit",
        ):
            return await provider.submit(endpoint, prompt)

    async def finish(self, config: ServiceConfig, remote_id: str) -> MediaContent:
        endpoint = ServiceEndpoint.from_config("video", config)
        provider = self._backend(endpoint)
        adapter = type(provider).__name__
        with operation(
            "provider.call", service="video", adapter=adapter, action="finish"
        ) as outcome:
            try:
                async with asyncio.timeout(self.timeout):
                    polls = 0
                    while True:
                        polls += 1
                        status = await provider.poll(endpoint, remote_id)
                        if status.ready:
                            break
                        if polls == 1 or polls % 10 == 0:
                            event("provider.video.pending", poll_count=polls)
                        await asyncio.sleep(self.poll_interval)
                    event("provider.video.ready", poll_count=polls)
                    with operation("provider.video.download") as download:
                        data = await provider.download(endpoint, remote_id, status)
                        mime_type = await asyncio.to_thread(video_mime_type, data)
                        download.update(byte_count=len(data), mime_type=mime_type)
                    outcome["poll_count"] = polls
                    return MediaContent(data, mime_type)
            except (TimeoutError, ValueError) as exc:
                raise provider_error("video") from exc
