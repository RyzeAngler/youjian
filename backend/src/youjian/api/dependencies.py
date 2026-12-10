"""Application services made available to the API routes."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from youjian.chat_service import MessageSender, VisitService
from youjian.models import MediaContent
from youjian.service_checks import ServiceChecks
from youjian.storage.chat import ChatStore
from youjian.storage.media import MediaStore
from youjian.storage.memories import MemoryStore
from youjian.storage.settings import SettingsStore
from youjian.workers import WorkLane


@dataclass(frozen=True)
class AppServices:
    chat: ChatStore
    memories: MemoryStore
    media: MediaStore
    settings: SettingsStore
    sender: MessageSender
    visits: VisitService
    checks: ServiceChecks
    reply_lane: WorkLane
    default_avatar: MediaContent


def get_services(request: Request) -> AppServices:
    """Read initialized local services from the application lifespan."""
    return request.app.state.services


Services = Annotated[AppServices, Depends(get_services)]
