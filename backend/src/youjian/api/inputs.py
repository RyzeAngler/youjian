"""Validate JSON and bounded single-file multipart inputs at the API boundary."""

from collections.abc import AsyncGenerator
from typing import TypeVar

from fastapi import Request
from pydantic import BaseModel, ValidationError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from youjian.models import ApiError, MediaContent

JSON_CONTENT_TYPE = "application/json"
MULTIPART_CONTENT_TYPE = "multipart/form-data"
AUDIO_LIMIT = 20 * 1024 * 1024
AVATAR_LIMIT = 5 * 1024 * 1024
_MULTIPART_OVERHEAD = 64 * 1024
Model = TypeVar("Model", bound=BaseModel)


class MultipartBodyTooLarge(MultiPartException):
    """Stop multipart parsing when the incoming stream exceeds the upload limit."""


def media_type(header: str | None) -> str:
    """Strip optional MIME parameters such as the browser's codec identifier."""
    return (header or "").split(";", 1)[0].strip().lower()


def upload_too_large(field: str) -> ApiError:
    if field == "file":
        return ApiError(413, "avatar_too_large", "请选择不超过 5 MiB 的头像图片。")
    return ApiError(413, "audio_too_large", "请发送不超过 20 MiB 的录音。")


def invalid_upload(field: str) -> ApiError:
    if field == "file":
        return ApiError(422, "invalid_avatar", "无法读取头像，请重新选择图片。")
    return ApiError(422, "invalid_input", "请发送一段有效的录音。")


def unsupported(detail: str = "此请求的文件或内容类型暂不支持。") -> ApiError:
    return ApiError(415, "unsupported_media_type", detail)


async def require_json(request: Request) -> None:
    """Keep unsupported content types distinct from malformed JSON."""
    if media_type(request.headers.get("content-type")) != JSON_CONTENT_TYPE:
        raise unsupported("请使用 JSON 格式提交。")


async def json_input(request: Request, model: type[Model]) -> Model:
    """Read a JSON request and emit the public validation envelope."""
    await require_json(request)
    try:
        return model.model_validate(await request.json())
    except (ValueError, ValidationError, UnicodeError, ClientDisconnect, RecursionError) as exc:
        raise ApiError(422, "invalid_input", "请检查必填字段和取值。") from exc


async def _limited_stream(request: Request, limit: int) -> AsyncGenerator[bytes, None]:
    length = 0
    async for chunk in request.stream():
        length += len(chunk)
        if length > limit + _MULTIPART_OVERHEAD:
            raise MultipartBodyTooLarge("multipart request too large")
        yield chunk


async def upload(
    request: Request, field: str, permitted: frozenset[str], limit: int
) -> MediaContent:
    """Read one expected upload without buffering an unbounded HTTP body."""
    if media_type(request.headers.get("content-type")) != MULTIPART_CONTENT_TYPE:
        raise unsupported("请使用文件上传。")
    parser = MultiPartParser(
        request.headers, _limited_stream(request, limit), max_files=1, max_fields=0
    )
    try:
        form = await parser.parse()
    except MultipartBodyTooLarge as exc:
        raise upload_too_large(field) from exc
    except (MultiPartException, ClientDisconnect) as exc:
        raise invalid_upload(field) from exc
    try:
        file = form.get(field)
        if not isinstance(file, UploadFile):
            raise invalid_upload(field)
        if file.size is not None and file.size > limit:
            raise upload_too_large(field)
        mime_type = media_type(file.content_type)
        if mime_type not in permitted:
            if field == "file":
                raise unsupported("请选择 JPEG、PNG、GIF 或 WebP 图片。")
            raise unsupported("请发送 WebM、MP4、Ogg 或 WAV 格式的录音。")
        data = await file.read(limit + 1)
        if len(data) > limit:
            raise upload_too_large(field)
        if not data:
            raise invalid_upload(field)
        return MediaContent(data, mime_type)
    finally:
        await form.close()


def upload_schema(field: str) -> dict[str, object]:
    """Describe the file field for FastAPI's interactive documentation."""
    return {
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": [field],
            "properties": {field: {"type": "string", "format": "binary"}},
        }
    }
