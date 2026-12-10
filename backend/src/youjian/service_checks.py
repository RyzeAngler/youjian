"""One-off provider checks that reuse the same configured clients as chat."""

from youjian.models import MediaContent, ServiceCheckResult, ServiceName
from youjian.providers.openai_compatible import OpenAIModels
from youjian.providers.video import VideoJobs
from youjian.storage.media import MediaStore
from youjian.storage.settings import SettingsStore


class ServiceChecks:
    def __init__(
        self,
        settings: SettingsStore,
        media: MediaStore,
        models: OpenAIModels,
        video: VideoJobs,
        stt_sample: MediaContent,
    ) -> None:
        self.settings = settings
        self.media = media
        self.models = models
        self.video = video
        self.stt_sample = stt_sample

    async def run(self, service: ServiceName) -> ServiceCheckResult:
        """Exercise only the requested server-side configuration."""
        settings = self.settings.get()
        config = settings.services[service]
        audio = None
        match service:
            case "llm":
                await self.models.complete(
                    config, [{"role": "user", "content": "请回复一句你好。"}]
                )
            case "stt":
                await self.models.transcribe(config, self.stt_sample)
            case "tts":
                sample = await self.models.speak(
                    config, f"你好，我是{settings.persona.name}。", settings.voice_id
                )
                audio = self.media.save(sample)
            case "image":
                await self.models.check_image(config, "自然光下桌上一只白色马克杯，简洁照片。")
            case "video":
                await self.video.submit(config, "阳光穿过窗帘，桌面光影轻轻移动，固定机位。")
        return ServiceCheckResult(service=service, sample_audio=audio)
