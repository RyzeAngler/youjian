"""FastAPI composition and same-origin delivery for the 又见 web app."""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from filelock import FileLock
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, JSONResponse

from youjian.agent.graph import ConversationGraph
from youjian.api.chat import router as chat_router
from youjian.api.dependencies import AppServices
from youjian.api.media import router as media_router
from youjian.api.settings import router as settings_router
from youjian.chat_service import Clock, MessageSender, TurnProcessor, VisitService, utc_now
from youjian.models import ApiError, ErrorView, MediaContent, MediaKind
from youjian.providers.openai_compatible import OpenAIModels
from youjian.providers.transport import ProviderHTTP
from youjian.providers.video import VideoJobs
from youjian.service_checks import ServiceChecks
from youjian.storage.chat import ChatStore
from youjian.storage.database import Database
from youjian.storage.jobs import JobStore
from youjian.storage.media import MediaStore
from youjian.storage.memories import MemoryStore
from youjian.storage.settings import SettingsStore
from youjian.workers import MEDIA_KINDS, Attachments, WorkLane

_BACKEND = Path(__file__).resolve().parents[2]
_ASSETS = Path(__file__).with_name("assets")


@asynccontextmanager
async def _services(
    data_dir: Path,
    clock: Clock,
    provider_transport: httpx.AsyncBaseTransport | None,
) -> AsyncIterator[AppServices]:
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    # This local demo runs one set of workers for each persistent data directory.
    with FileLock(data_dir / "runtime.lock", timeout=0):
        database = Database(data_dir)
        database.initialize()
        settings = SettingsStore(database)
        chat = ChatStore(database)
        media = MediaStore(database)
        memories = MemoryStore(database)
        jobs = JobStore(database)
        avatar = MediaContent((_ASSETS / "avatar.jpg").read_bytes(), "image/jpeg")
        stt_sample = MediaContent((_ASSETS / "service-check.wav").read_bytes(), "audio/wav")

        async with httpx.AsyncClient(
            timeout=90,
            transport=provider_transport,
            mounts={"all://localhost": None, "all://127.0.0.1": None, "all://[::1]": None},
        ) as client:
            http = ProviderHTTP(client)
            models = OpenAIModels(http)
            video = VideoJobs(http)
            graph = ConversationGraph(models)
            reply_lane = WorkLane()
            media_lanes: dict[MediaKind, WorkLane] = {kind: WorkLane() for kind in MEDIA_KINDS}

            def wake_media() -> None:
                for lane in media_lanes.values():
                    lane.wake()

            turns = TurnProcessor(jobs, memories, settings, graph, clock, wake_media)
            attachments = Attachments(jobs, settings, models, video, clock)
            workers = [
                asyncio.create_task(reply_lane.run(turns.drain), name="replies"),
                *[
                    asyncio.create_task(lane.run(partial(attachments.drain, kind)), name=kind)
                    for kind, lane in media_lanes.items()
                ],
            ]
            try:
                yield AppServices(
                    chat=chat,
                    memories=memories,
                    media=media,
                    settings=settings,
                    sender=MessageSender(chat, settings, models, clock),
                    visits=VisitService(chat, memories, settings, turns, graph, models, clock),
                    checks=ServiceChecks(settings, media, models, video, stt_sample),
                    reply_lane=reply_lane,
                    default_avatar=avatar,
                )
            finally:
                for worker in workers:
                    worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)


def _install_frontend(app: FastAPI, frontend: Path) -> None:
    directory = frontend.resolve()
    assets_dir = directory / "assets"

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/settings", methods=["GET", "HEAD"], include_in_schema=False)
    async def index() -> FileResponse:
        path = directory / "index.html"
        if not path.is_file():
            raise ApiError(404, "frontend_not_built", "请先构建又见的网页前端。")
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.api_route("/assets/{asset_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def asset(asset_path: str) -> FileResponse:
        target = (assets_dir / asset_path).resolve()
        if not target.is_relative_to(assets_dir) or not target.is_file():
            raise ApiError(404, "not_found", "这个网页资源不存在。")
        return FileResponse(target)


def create_app(
    data_dir: Path | None = None,
    frontend_dist: Path | None = None,
    *,
    clock: Clock = utc_now,
    provider_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """Create an app, optionally supplying an isolated data location and clock."""
    data = (
        data_dir
        if data_dir is not None
        else Path(os.environ.get("YOUJIAN_DATA_DIR", _BACKEND / "data"))
    )
    frontend = frontend_dist if frontend_dist is not None else _BACKEND.parent / "frontend" / "dist"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with _services(data, clock, provider_transport) as services:
            app.state.services = services
            yield

    app = FastAPI(title="又见", version="0.1.0", lifespan=lifespan)
    for router in (chat_router, settings_router, media_router):
        app.include_router(router, prefix="/api/v1")
    _install_frontend(app, frontend)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(exc.detail.model_dump(exclude_none=True), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            ErrorView(code="invalid_input", message="请检查必填字段和取值。").model_dump(
                exclude_none=True
            ),
            status_code=422,
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        message = "这条记录不存在。" if exc.status_code == 404 else "无法处理此请求。"
        return JSONResponse(
            {"code": code, "message": message}, status_code=exc.status_code, headers=exc.headers
        )

    return app


app = create_app()
