"""Application services made available to the API routes."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from youjian.application.checks import ServiceChecks
from youjian.application.messages import MessageSender
from youjian.application.visits import VisitService
from youjian.models import MediaContent
from youjian.storage.chat import ChatStore
from youjian.storage.media import MediaStore
from youjian.storage.memories import MemoryStore
from youjian.storage.settings import SettingsStore
from youjian.workers.queue import WorkLane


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
    current_avatar: Callable[[], MediaContent]


def get_services(request: Request) -> AppServices:
    """Read initialized local services from the application lifespan."""
    return request.app.state.services


Services = Annotated[AppServices, Depends(get_services)]
