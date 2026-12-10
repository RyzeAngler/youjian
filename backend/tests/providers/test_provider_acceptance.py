"""Exercise media service checks without polling, downloading, or contacting a provider."""

import base64
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import short_image
from youjian.main import create_app

ARK = "https://ark.cn-beijing.volces.com/api/v3"
COMPATIBLE = "https://gateway.example.test/v1"


def check_receipt(
    tmp_path: Path, service: str, base_url: str, receipt: dict, generation_path: str
) -> httpx.Response:
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        return httpx.Response(200, json=receipt)

    with TestClient(
        create_app(tmp_path, provider_transport=httpx.MockTransport(respond))
    ) as client:
        config = {"base_url": base_url, "model": "test-model", "api_key": "test-key"}
        saved = client.patch("/api/v1/settings", json={"services": {service: config}})
        assert saved.is_success
        result = client.post(f"/api/v1/settings/services/{service}/checks")

    assert calls == [("POST", base_url + generation_path)]
    return result


@pytest.mark.parametrize("base_url", [COMPATIBLE, ARK])
@pytest.mark.parametrize(
    ("image", "status"),
    [
        ({"url": "broken-reference"}, 502),
        ({"b64_json": "invalid!"}, 502),
        ({"b64_json": base64.b64encode(b"not an image").decode()}, 502),
        ({"b64_json": base64.b64encode(short_image()).decode()}, 200),
        ({"url": "https://media.example.test/picture.png?temporary=token"}, 200),
    ],
    ids=["invalid-url", "invalid-base64", "invalid-image", "inline-image", "url-receipt"],
)
def test_image_check_validates_single_generation_receipt(
    tmp_path: Path, base_url: str, image: dict, status: int
) -> None:
    result = check_receipt(tmp_path, "image", base_url, {"data": [image]}, "/images/generations")
    assert result.status_code == status
    if status == 200:
        assert result.json() == {"service": "image", "status": "ok"}
    else:
        assert result.json()["code"] == "provider_failed"
        assert result.json()["service"] == "image"


@pytest.mark.parametrize(
    ("receipt", "error_code"),
    [
        ({"id": "accepted-task"}, None),
        ({"id": "failed-task", "status": "failed"}, "provider_failed"),
        ({"id": "denied-task", "error": {"code": "ModelNotOpen"}}, "provider_not_enabled"),
    ],
)
def test_ark_video_check_accepts_task_id_unless_response_reports_failure(
    tmp_path: Path, receipt: dict, error_code: str | None
) -> None:
    result = check_receipt(tmp_path, "video", ARK, receipt, "/contents/generations/tasks")
    if error_code is None:
        assert result.status_code == 200
        assert result.json() == {"service": "video", "status": "ok"}
    else:
        assert result.status_code == 502
        assert result.json()["code"] == error_code
        assert result.json()["service"] == "video"
