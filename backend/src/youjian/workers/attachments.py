"""Generate and publish queued voice, photo and video messages."""

import asyncio
import logging
from collections.abc import Callable
from typing import Protocol

from PIL import Image

from youjian.agent.prompts import visual_capture_prompt
from youjian.agent.tools import SERVICE_BY_KIND, media_enabled
from youjian.application import Clock
from youjian.binary_media import portrait_first_frame
from youjian.models import (
    ApiError,
    ErrorPart,
    ErrorView,
    MediaContent,
    MediaKind,
    ServiceConfig,
    Settings,
    TextPart,
)
from youjian.observability import event, operation
from youjian.providers.speech import SpeechGenerator
from youjian.providers.video import VideoJobs
from youjian.storage.jobs import JobStore, MediaJob
from youjian.storage.settings import SettingsStore

MEDIA_KINDS = tuple(SERVICE_BY_KIND)


class AttachmentModels(SpeechGenerator, Protocol):
    async def image(
        self, config: ServiceConfig, prompt: str, *, reference: MediaContent | None = None
    ) -> MediaContent: ...


class Attachments:
    """Resolve one durable output from its configured media service."""

    def __init__(
        self,
        jobs: JobStore,
        settings: SettingsStore,
        models: AttachmentModels,
        video: VideoJobs,
        clock: Clock,
        wake_media: Callable[[], None],
        wake_memory: Callable[[], None],
        current_avatar: Callable[[], MediaContent],
        *,
        wake_bursts: Callable[[], None] | None = None,
    ) -> None:
        self.jobs = jobs
        self.settings = settings
        self.models = models
        self.video = video
        self.clock = clock
        self.wake_media = wake_media
        self.wake_memory = wake_memory
        self.current_avatar = current_avatar
        self.wake_bursts = wake_bursts

    async def drain(self, kind: MediaKind) -> None:
        while (job := self.jobs.next_media(kind)) is not None:
            with operation(
                "job.media",
                stage="media",
                conversation_id=str(job.conversation_id),
                message_id=str(job.user_message_id),
                job_id=job.id,
                media_kind=kind,
            ) as outcome:
                current = self.settings.get()
                result: MediaContent | TextPart | ErrorPart | None
                if not media_enabled(current, kind) and job.remote_id is None:
                    result = self._disabled_result(job)
                    event("job.media.skipped_disabled")
                else:
                    try:
                        result = await self._generate(job, current)
                    except ApiError as exc:
                        result = ErrorPart(error=exc.detail)
                progress = self.jobs.finish_media(job, self.clock(), result)
                if self.wake_bursts is not None and (kind == "audio" or progress == "released"):
                    self.wake_bursts()
                if progress is not None:
                    outcome["visual_reply"] = progress
                if kind != "audio":
                    self.wake_memory()
                if isinstance(result, ErrorPart):
                    event(
                        "job.media.generation_failed",
                        level=logging.WARNING,
                        error_code=result.error.code,
                    )
                    outcome.update(result="published_error", error_code=result.error.code)
                elif isinstance(result, MediaContent):
                    outcome.update(result="published_media", byte_count=len(result.data))
                    if kind != "audio":
                        self.wake_media()
                else:
                    outcome.update(result="disabled", has_text=isinstance(result, TextPart))

    @staticmethod
    def _disabled_result(job: MediaJob) -> TextPart | ErrorPart | None:
        if job.kind == "video":
            return ErrorPart(
                error=ErrorView(
                    code="media_disabled",
                    message="视频发送已关闭，这条视频没有发出。",
                    service="video",
                )
            )
        return TextPart(text=job.prompt) if job.keep_transcript else None

    async def _generate(self, job: MediaJob, settings: Settings) -> MediaContent:
        config = settings.services[SERVICE_BY_KIND[job.kind]]
        match job.kind:
            case "audio":
                return await self.models.speak(config, job.prompt, settings.voice_id)
            case "image":
                return await self.models.image(
                    config,
                    visual_capture_prompt(job.prompt, job.framing),
                    reference=await self._photo_reference(job),
                )
            case "video":
                return await self._video_result(job, config)

    async def _photo_reference(self, job: MediaJob) -> MediaContent | None:
        if job.framing != "selfie":
            return None
        snapshot = self.jobs.get_turn_portrait(job.user_message_id)
        source = snapshot or self.jobs.capture_turn_portrait(
            job.user_message_id, self.current_avatar()
        )
        with operation("job.media.portrait", source="turn" if snapshot else "legacy_turn", frame=0):
            try:
                data = await asyncio.to_thread(portrait_first_frame, source.data)
            except (ValueError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
                raise ApiError(
                    422,
                    "invalid_portrait_reference",
                    "无法读取自拍参考图，请重新上传角色头像。",
                    SERVICE_BY_KIND[job.kind],
                ) from exc
        return MediaContent(data, "image/jpeg")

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
            event("job.video.resumed")
        else:
            remote_id = await self.video.submit(
                config,
                visual_capture_prompt(job.prompt, job.framing, video=True),
            )
            assert base_url is not None
            self.jobs.save_remote_submission(job, remote_id, base_url)
            event("job.video.submission_saved")
        return await self.video.finish(config, remote_id)
