"""Check reference-image requests from both real SDKs against an in-process HTTP transport."""

import asyncio
import base64
import json
from collections.abc import Callable
from email import policy
from email.parser import BytesParser
from io import BytesIO

import httpx
import pytest
from PIL import Image

from tests.conftest import short_image
from youjian.models import ApiError, MediaContent, ServiceConfig
from youjian.providers.factory import ProviderFactory
from youjian.providers.transport import ProviderHTTP

ARK = "https://ark.cn-beijing.volces.com/api/v3"
COMPATIBLE = "https://gateway.example.test/v1"
PROMPT = "参考人物在窗边分享一张自拍。"


@pytest.fixture
def reference() -> MediaContent:
    stream = BytesIO()
    Image.new("RGB", (32, 32), color="steelblue").save(stream, format="JPEG")
    return MediaContent(stream.getvalue(), "image/jpeg")


async def generate(
    base_url: str, reference: MediaContent, respond: Callable[[httpx.Request], httpx.Response]
) -> MediaContent:
    config = ServiceConfig(base_url=base_url, model="configured-image", api_key="local-test-key")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        models = ProviderFactory(ProviderHTTP(client))
        return await models.image(config, PROMPT, reference=reference)


@pytest.mark.parametrize("base_url", [ARK, COMPATIBLE])
def test_selfie_request_contains_original_reference_bytes(
    base_url: str, reference: MediaContent
) -> None:
    requests = []
    output = short_image()

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(output).decode()}]})

    assert asyncio.run(generate(base_url, reference, respond)) == MediaContent(output, "image/png")
    (request,) = requests
    assert request.method == "POST"
    if base_url == ARK:
        assert str(request.url) == ARK + "/images/generations"
        body = json.loads(request.content)
        prefix, data = body["image"].split(",", 1)
        assert prefix == "data:image/jpeg;base64"
        assert base64.b64decode(data, validate=True) == reference.data
        assert body["prompt"] == PROMPT and body["model"] == "configured-image"
    else:
        assert str(request.url) == COMPATIBLE + "/images/edits"
        header = request.headers["content-type"]
        assert header.startswith("multipart/form-data;")
        form = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {header}\r\n\r\n".encode() + request.content
        )
        fields = {
            part.get_param("name", header="content-disposition"): part for part in form.iter_parts()
        }
        assert fields["image"].get_content_type() == reference.mime_type
        assert fields["image"].get_payload(decode=True) == reference.data
        assert fields["prompt"].get_payload(decode=True).decode() == PROMPT
        assert fields["model"].get_payload(decode=True) == b"configured-image"


@pytest.mark.parametrize("base_url", [ARK, COMPATIBLE])
def test_rejected_reference_is_reported_without_text_only_generation(
    base_url: str, reference: MediaContent
) -> None:
    paths = []

    def reject(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(
            400, json={"error": {"code": "InvalidParameter", "message": "private-upstream-body"}}
        )

    with pytest.raises(ApiError) as error:
        asyncio.run(generate(base_url, reference, reject))
    assert paths == ["/api/v3/images/generations" if base_url == ARK else "/v1/images/edits"]
    assert error.value.detail.code == "provider_invalid_request"
    assert error.value.detail.service == "image"
    assert (
        "参考图" in error.value.detail.message
        and "private-upstream-body" not in error.value.detail.message
    )
