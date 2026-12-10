"""Recognize the binary formats sent to HTML media elements."""

from io import BytesIO

import av
from PIL import Image, ImageOps

_IMAGE_FORMATS = {
    "GIF": "image/gif",
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}
IMAGE_TYPES = frozenset(_IMAGE_FORMATS.values())
AUDIO_UPLOAD_TYPES = frozenset({"audio/webm", "audio/mp4", "audio/ogg", "audio/wav"})


def portrait_first_frame(data: bytes) -> bytes:
    """Render frame zero into a static, oriented JPEG without source metadata."""
    with Image.open(BytesIO(data), formats=list(_IMAGE_FORMATS)) as image:
        image.seek(0)
        frame = ImageOps.exif_transpose(image).convert("RGBA")
        frame.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
        background = Image.new("RGB", frame.size, "white")
        background.paste(frame, mask=frame.getchannel("A"))
        buffer = BytesIO()
        background.save(buffer, format="JPEG", quality=95)
        return buffer.getvalue()


def image_mime_type(data: bytes) -> str:
    """Return the decoded image MIME type or reject a broken or unsupported image."""
    with Image.open(BytesIO(data), formats=list(_IMAGE_FORMATS)) as image:
        if image.format is None:
            raise ValueError("unknown image format")
        mime_type = _IMAGE_FORMATS[image.format]
        image.verify()
    with Image.open(BytesIO(data), formats=list(_IMAGE_FORMATS)) as image:
        image.load()
    return mime_type


def _decoded_media_type(data: bytes, mime_type: str, demuxer: str) -> str:
    """Validate the first frame of a complete provider response, using its expected container."""
    kind = mime_type.split("/", 1)[0]
    try:
        with av.open(BytesIO(data), format=demuxer) as container:
            stream = next((stream for stream in container.streams if stream.type == kind), None)
            if stream is not None:
                frame = next(container.decode(stream), None)
                if frame is not None and not frame.is_corrupt:
                    return mime_type
    except av.FFmpegError as exc:
        raise ValueError(f"invalid {kind}") from exc
    raise ValueError(f"no playable {kind} frame")


def audio_mime_type(data: bytes) -> str:
    """Return the MIME type of a generated clip containing decodable audio."""
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return _decoded_media_type(data, "audio/wav", "wav")
    if data.startswith(b"OggS"):
        return _decoded_media_type(data, "audio/ogg", "ogg")
    if data.startswith(b"fLaC"):
        return _decoded_media_type(data, "audio/flac", "flac")
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return _decoded_media_type(data, "audio/webm", "matroska")
    if data[4:8] == b"ftyp":
        return _decoded_media_type(data, "audio/mp4", "mov")
    if data.startswith(b"ID3") or (len(data) > 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return _decoded_media_type(data, "audio/mpeg", "mp3")
    raise ValueError("unrecognized audio")


def video_mime_type(data: bytes) -> str:
    """Return the MIME type of a generated clip containing decodable video."""
    if data[4:8] == b"ftyp":
        return _decoded_media_type(data, "video/mp4", "mov")
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return _decoded_media_type(data, "video/webm", "matroska")
    raise ValueError("unrecognized video")
