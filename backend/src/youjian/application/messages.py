"""Accept user messages and transcribe recordings before queueing a reply."""

from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from youjian.application import Clock
from youjian.models import ApiError, MediaContent, Message
from youjian.observability import event, log_context, operation
from youjian.providers.speech import Transcriber
from youjian.storage.chat import ChatStore
from youjian.storage.settings import SettingsStore


@dataclass(frozen=True)
class SendInput:
    """Exactly one validated text or recording."""

    text: str | None = None
    audio: MediaContent | None = None

    def fingerprint(self) -> str:
        if self.audio is not None:
            digest = sha256(self.audio.mime_type.encode("ascii") + b"\0")
            digest.update(self.audio.data)
            return digest.hexdigest()
        assert self.text is not None
        return sha256(b"text\0" + self.text.encode("utf-8")).hexdigest()


class MessageSender:
    """Transcribe at most one in-flight request per idempotency key."""

    def __init__(
        self,
        chat: ChatStore,
        settings: SettingsStore,
        transcriber: Transcriber,
        clock: Clock,
    ) -> None:
        self.chat = chat
        self.settings = settings
        self.transcriber = transcriber
        self.clock = clock
        self.sends_in_progress: dict[tuple[UUID, UUID], str] = {}

    async def send(self, conversation_id: UUID, key: UUID, content: SendInput) -> Message:
        with log_context(
            conversation_id=str(conversation_id),
            stage="send",
            input_kind="audio" if content.audio is not None else "text",
        ):
            self.chat.require_conversation(conversation_id)
            fingerprint = content.fingerprint()
            replay = self.chat.replay_send(conversation_id, key, fingerprint)
            if replay is not None:
                event("chat.send.replayed", message_id=str(replay.id))
                return replay

            action = (conversation_id, key)
            existing = self.sends_in_progress.get(action)
            if existing is not None:
                if existing != fingerprint:
                    raise ApiError(409, "idempotency_conflict", "这个发送标识已用于不同内容。")
                raise ApiError(
                    409, "request_in_progress", "这条消息正在处理，请稍后使用同一标识重试。"
                )

            self.sends_in_progress[action] = fingerprint
            try:
                current = self.settings.get()
                now = self.clock()
                text = content.text
                if content.audio is not None:
                    with operation("chat.transcription", service="stt"):
                        text = await self.transcriber.transcribe(
                            current.services["stt"], content.audio
                        )
                assert text is not None
                message = self.chat.accept_send(
                    conversation_id, key, fingerprint, now, current.timezone, text, content.audio
                )
                event("chat.send.accepted", message_id=str(message.id))
                return message
            finally:
                self.sends_in_progress.pop(action)
