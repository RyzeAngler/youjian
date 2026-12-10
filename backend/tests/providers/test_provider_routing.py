"""Exercise endpoint-based adapter selection without calling providers."""

import asyncio
import json

import httpx
import pytest

from tests.conftest import FIXTURE_DIR, short_image
from youjian.models import ApiError, MediaContent, ServiceConfig
from youjian.providers.factory import ProviderFactory
from youjian.providers.transport import ProviderHTTP
from youjian.providers.video import VideoJobs

_ARK = "https://ark.cn-beijing.volces.com/api/v3"
_KEY = "local-test-model-key"


@pytest.mark.parametrize(
    ("base_url", "options"),
    [
        (_ARK, {"response_format": "url", "watermark": True}),
        ("https://ark.cn-beijing.volces.com.example.test/v1", {"n": 1}),
    ],
)
def test_image_interface_is_selected_by_endpoint(base_url: str, options: dict[str, object]) -> None:
    model = "configured-image-model"
    signed_url = "https://media.example.test/picture.png?temporary=token"
    image = short_image()
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(
                200, json={"created": 1, "model": model, "data": [{"url": signed_url}]}
            )
        return httpx.Response(200, content=image)

    async def run() -> MediaContent:
        config = ServiceConfig(base_url=base_url, model=model, api_key=_KEY)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            return await ProviderFactory(ProviderHTTP(http)).image(config, "一张明信片")

    assert asyncio.run(run()) == MediaContent(image, "image/png")
    request, download = requests
    assert str(request.url) == f"{base_url}/images/generations"
    assert request.headers["Authorization"] == f"Bearer {_KEY}"
    assert json.loads(request.content) == {"model": model, "prompt": "一张明信片", **options}
    assert str(download.url) == signed_url
    assert "Authorization" not in download.headers


def test_ark_video_uses_the_task_api_and_downloads_without_authorization() -> None:
    model = "configured-video-model"
    task_id = "video-task"
    path = "/api/v3/contents/generations/tasks"
    signed_url = "https://media.example.test/clip.mp4?temporary=token"
    video = (FIXTURE_DIR / "clip.mp4").read_bytes()
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == path:
            return httpx.Response(200, json={"id": task_id})
        if request.url.path == f"{path}/{task_id}":
            return httpx.Response(
                200,
                json={"id": task_id, "status": "succeeded", "content": {"video_url": signed_url}},
            )
        return httpx.Response(200, content=video)

    async def run() -> MediaContent:
        config = ServiceConfig(base_url=_ARK, model=model, api_key=_KEY)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            jobs = VideoJobs(ProviderHTTP(http))
            remote_id = await jobs.submit(config, "窗边的雨")
            return await jobs.finish(config, remote_id)

    assert asyncio.run(run()) == MediaContent(video, "video/mp4")
    submit, poll, download = requests
    assert (submit.method, submit.url.path) == ("POST", path)
    assert (poll.method, poll.url.path) == ("GET", f"{path}/{task_id}")
    assert submit.headers["Authorization"] == poll.headers["Authorization"] == f"Bearer {_KEY}"
    assert json.loads(submit.content) == {
        "model": model,
        "content": [{"type": "text", "text": "窗边的雨"}],
        "duration": 4,
        "resolution": "480p",
        "ratio": "9:16",
        "watermark": True,
        "generate_audio": False,
    }
    assert str(download.url) == signed_url
    assert "Authorization" not in download.headers


def test_dashscope_named_gateway_uses_the_openai_video_interface() -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": "video-task", "status": "queued"})

    async def run() -> str:
        config = ServiceConfig(
            base_url="https://dashscope-private.example.test/api/v1",
            model="configured-video-model",
            api_key=_KEY,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            return await VideoJobs(ProviderHTTP(http)).submit(config, "窗边的雨")

    assert asyncio.run(run()) == "video-task"
    (request,) = requests
    assert (request.method, request.url.path) == ("POST", "/api/v1/videos")
    assert request.headers["Content-Type"].startswith("multipart/form-data;")
    assert "X-DashScope-Async" not in request.headers
    assert b'name="input_reference"' not in request.content


def test_ark_video_reports_the_provider_status_without_exposing_details(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def reject(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            headers={"X-Request-Id": "ark-test-123"},
            json={"error": {"code": "InvalidParameter", "message": "private provider error"}},
        )

    async def submit() -> str:
        config = ServiceConfig(base_url=_ARK, model="configured-video-model", api_key=_KEY)
        async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as http:
            return await VideoJobs(ProviderHTTP(http)).submit(config, "窗边的雨")

    with pytest.raises(ApiError) as result:
        asyncio.run(submit())

    assert result.value.detail.code == "provider_invalid_request"
    assert "请求参数有误" in result.value.detail.message
    assert "private provider error" not in result.value.detail.message
    assert "upstream_code=InvalidParameter" in caplog.text
    assert "upstream_status=400" in caplog.text
    assert "upstream_request_id=ark-test-123" in caplog.text
    assert "private provider error" not in caplog.text
