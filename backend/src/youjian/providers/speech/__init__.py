"""Speech synthesis and transcription interfaces used by the application."""

from typing import Protocol

from youjian.models import MediaContent, ServiceConfig


class SpeechGenerator(Protocol):
    async def speak(self, config: ServiceConfig, text: str, voice: str | None) -> MediaContent: ...


class Transcriber(Protocol):
    async def transcribe(self, config: ServiceConfig, audio: MediaContent) -> str: ...
