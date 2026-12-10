"""Asynchronous video jobs for compatible gateways and DashScope Wan."""

import asyncio
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote, urlsplit

from youjian.binary_media import video_mime_type
from youjian.models import MediaContent, ServiceConfig
from youjian.providers.transport import VIDEO_LIMIT, ProviderHTTP, ServiceEndpoint, provider_error

_DASHSCOPE_PATH = "/services/aigc/video-generation/video-synthesis"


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
        fields = {"model": endpoint.model, "prompt": prompt, "seconds": "4", "size": "720x1280"}
        data = await self.http.json(
            endpoint, "POST", "/videos", files={key: (None, value) for key, value in fields.items()}
        )
        try:
            return _job_id(data["id"], data["status"], {"queued", "in_progress", "completed"})
        except (KeyError, TypeError, ValueError) as exc:
            raise provider_error("video") from exc

    async def poll(self, endpoint: ServiceEndpoint, remote_id: str) -> VideoStatus:
        data = await self.http.json(endpoint, "GET", f"/videos/{quote(remote_id, safe='')}")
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


class DashScopeVideo:
    """Submit a Wan text-to-video job and retrieve its signed MP4 URL."""

    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def submit(self, endpoint: ServiceEndpoint, prompt: str) -> str:
        data = await self.http.json(
            endpoint,
            "POST",
            _DASHSCOPE_PATH,
            base_url=endpoint.base_url.removesuffix(_DASHSCOPE_PATH),
            extra_headers={"X-DashScope-Async": "enable"},
            json={
                "model": endpoint.model,
                "input": {"prompt": prompt},
                "parameters": {"size": "720*1280", "duration": 5},
            },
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
    if (
        not isinstance(job_id, str)
        or not job_id.strip()
        or job_id in {".", ".."}
        or len(job_id) > 256
        or status not in accepted
    ):
        raise ValueError("invalid video job")
    return job_id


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
        self.poll_interval = poll_interval
        self.timeout = timeout

    def _backend(self, endpoint: ServiceEndpoint) -> VideoBackend:
        parts = urlsplit(endpoint.base_url)
        host = parts.hostname or ""
        if parts.path.endswith(_DASHSCOPE_PATH) or (
            parts.path.endswith("/api/v1")
            and (host.startswith("dashscope") or host.endswith(".maas.aliyuncs.com"))
        ):
            return self.dashscope
        return self.compatible

    async def submit(self, config: ServiceConfig, prompt: str) -> str:
        endpoint = ServiceEndpoint.from_config("video", config)
        return await self._backend(endpoint).submit(endpoint, prompt)

    async def finish(self, config: ServiceConfig, remote_id: str) -> MediaContent:
        endpoint = ServiceEndpoint.from_config("video", config)
        provider = self._backend(endpoint)
        try:
            async with asyncio.timeout(self.timeout):
                while True:
                    status = await provider.poll(endpoint, remote_id)
                    if status.ready:
                        break
                    await asyncio.sleep(self.poll_interval)
                data = await provider.download(endpoint, remote_id, status)
                return MediaContent(data, video_mime_type(data))
        except (TimeoutError, ValueError) as exc:
            raise provider_error("video") from exc
