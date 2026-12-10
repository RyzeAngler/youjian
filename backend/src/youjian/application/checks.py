"""One-off provider checks that reuse the same configured clients as chat."""

from typing import Protocol

from youjian.agent.prompts import visual_capture_prompt
from youjian.models import MediaContent, ServiceCheckResult, ServiceConfig, ServiceName
from youjian.observability import operation
from youjian.providers.chat import TextGenerator
from youjian.providers.speech import SpeechGenerator, Transcriber
from youjian.providers.video import VideoJobs
from youjian.storage.media import MediaStore
from youjian.storage.settings import SettingsStore


class CheckModels(TextGenerator, SpeechGenerator, Transcriber, Protocol):
    async def check_image(self, config: ServiceConfig, prompt: str) -> None: ...


class ServiceChecks:
    def __init__(
        self,
        settings: SettingsStore,
        media: MediaStore,
        models: CheckModels,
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
        action = "check_acceptance" if service in ("image", "video") else "check_result"
        with operation("service.check", service=service, action=action):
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
                    prompt = visual_capture_prompt("我低头看着桌上的白色马克杯，自然光。", "scene")
                    await self.models.check_image(config, prompt)
                case "video":
                    prompt = visual_capture_prompt(
                        "我眼前的桌面上，透过窗帘的光影轻轻移动。", "scene", video=True
                    )
                    await self.video.submit(config, prompt)
            return ServiceCheckResult(service=service, sample_audio=audio)
