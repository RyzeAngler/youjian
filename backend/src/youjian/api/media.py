"""Binary avatar and message media endpoints."""

import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Request, Response
from fastapi.concurrency import run_in_threadpool
from PIL import Image
from starlette.responses import StreamingResponse

from youjian.api.dependencies import Services
from youjian.api.inputs import (
    AVATAR_LIMIT,
    MULTIPART_CONTENT_TYPE,
    invalid_upload,
    upload,
    upload_schema,
)
from youjian.binary_media import IMAGE_TYPES, image_mime_type
from youjian.models import MediaContent

router = APIRouter()
_BYTES_RANGE = re.compile(r"^bytes=([0-9]*)-([0-9]*)$", re.IGNORECASE)


class UnsatisfiableRange(ValueError):
    """A valid, single range that selects no bytes."""


def byte_range(value: str, length: int) -> tuple[int, int] | None:
    """Parse the inclusive byte bounds, ignoring malformed and multirange requests."""
    match = _BYTES_RANGE.fullmatch(value.strip())
    if match is None or not (match[1] or match[2]):
        return None
    try:
        start = int(match[1]) if match[1] else None
        last = int(match[2]) if match[2] else None
    except ValueError:
        return None

    if start is not None and last is not None and last < start:
        return None
    if length == 0:
        raise UnsatisfiableRange
    if start is None:
        assert last is not None
        if last == 0:
            raise UnsatisfiableRange
        return max(length - last, 0), length - 1
    if start >= length:
        raise UnsatisfiableRange
    return start, length - 1 if last is None else min(last, length - 1)


@router.get("/media/{media_id}", operation_id="getMedia", response_class=Response)
async def media(
    media_id: UUID,
    services: Services,
    range_value: Annotated[str | None, Header(alias="Range")] = None,
) -> Response:
    asset = services.media.locate(media_id)
    headers = {"Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff"}
    try:
        selected = byte_range(range_value, asset.length) if range_value is not None else None
    except UnsatisfiableRange:
        headers["Content-Range"] = f"bytes */{asset.length}"
        return Response(status_code=416, headers=headers)
    if selected:
        start, end = selected
        headers["Content-Range"] = f"bytes {start}-{end}/{asset.length}"
        status = 206
        length = end - start + 1
    else:
        start, length, status = 0, asset.length, 200
    headers["Content-Length"] = str(length)
    return StreamingResponse(
        services.media.read_bytes(asset.row_id, start, length),
        status_code=status,
        headers=headers,
        media_type=asset.mime_type,
    )


@router.get("/settings/persona/avatar", operation_id="getPersonaAvatar", response_class=Response)
async def avatar(services: Services) -> Response:
    content = services.media.get_avatar() or services.default_avatar
    return Response(
        content=content.data,
        media_type=content.mime_type,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.put(
    "/settings/persona/avatar",
    operation_id="replacePersonaAvatar",
    status_code=204,
    response_class=Response,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {MULTIPART_CONTENT_TYPE: upload_schema("file")},
        },
    },
)
async def replace_avatar(request: Request, services: Services) -> Response:
    file = await upload(request, "file", IMAGE_TYPES, AVATAR_LIMIT)
    try:
        actual_format = await run_in_threadpool(image_mime_type, file.data)
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise invalid_upload("file") from exc
    services.media.replace_avatar(MediaContent(file.data, actual_format))
    return Response(status_code=204)
