"""Resume durable work on startup and run slower attachments independently."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from youjian.chat_service import Clock
from youjian.models import ApiError, ErrorPart, MediaContent, MediaKind, ServiceConfig, ServiceName
from youjian.providers.openai_compatible import SpeechGenerator
from youjian.providers.video import VideoJobs
from youjian.storage.jobs import JobStore, MediaJob
from youjian.storage.settings import SettingsStore

logger = logging.getLogger(__name__)
MEDIA_KINDS: tuple[MediaKind, ...] = ("audio", "image", "video")
SERVICE_BY_KIND: dict[MediaKind, ServiceName] = {
    "audio": "tts",
    "image": "image",
    "video": "video",
}


class AttachmentModels(SpeechGenerator, Protocol):
    async def image(self, config: ServiceConfig, prompt: str) -> MediaContent: ...


class Attachments:
    """Resolve one durable output from its configured media service."""

    def __init__(
        self,
        jobs: JobStore,
        settings: SettingsStore,
        models: AttachmentModels,
        video: VideoJobs,
        clock: Clock,
    ) -> None:
        self.jobs = jobs
        self.settings = settings
        self.models = models
        self.video = video
        self.clock = clock

    async def drain(self, kind: MediaKind) -> None:
        while (job := self.jobs.next_media(kind)) is not None:
            config = self.settings.get().services[SERVICE_BY_KIND[kind]]
            result: MediaContent | ErrorPart
            try:
                result = await self._generate(job, config)
            except ApiError as exc:
                result = ErrorPart(error=exc.detail)
            self.jobs.finish_media(job, self.clock(), result)

    async def _generate(self, job: MediaJob, config: ServiceConfig) -> MediaContent:
        match job.kind:
            case "audio":
                return await self.models.speak(config, job.prompt, job.voice_id)
            case "image":
                return await self.models.image(config, job.prompt)
            case "video":
                return await self._video_result(job, config)

    async def _video_result(self, job: MediaJob, config: ServiceConfig) -> MediaContent:
        base_url = config.base_url.rstrip("/") if config.base_url else None
        if job.remote_id is not None:
            if job.remote_base_url != base_url:
                raise ApiError(
                    502,
                    "provider_failed",
                    "视频服务地址已更改，请重新发送视频请求。",
                    "video",
                )
            remote_id = job.remote_id
        else:
            remote_id = await self.video.submit(config, job.prompt)
            assert base_url is not None
            self.jobs.save_remote_submission(job, remote_id, base_url)
        return await self.video.finish(config, remote_id)


class WorkLane:
    """Drain an ordered queue when signaled and leave it intact on shutdown."""

    def __init__(self) -> None:
        self.pending = asyncio.Event()

    def wake(self) -> None:
        self.pending.set()

    async def run(self, drain: Callable[[], Awaitable[None]]) -> None:
        self.wake()
        while True:
            await self.pending.wait()
            self.pending.clear()
            try:
                await drain()
            except Exception as exc:
                # The queue remains durable. Avoid echoing secrets or private chat
                # content from exception arguments or provider responses.
                logger.error("Durable work paused (%s). Retrying.", type(exc).__name__)
                await asyncio.sleep(1)
                self.wake()
