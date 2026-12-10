"""Recognize the binary formats sent to HTML media elements."""

from io import BytesIO

from PIL import Image

_IMAGE_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
IMAGE_TYPES = frozenset(_IMAGE_FORMATS.values())
AUDIO_UPLOAD_TYPES = frozenset({"audio/webm", "audio/mp4", "audio/ogg", "audio/wav"})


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


def audio_mime_type(data: bytes) -> str:
    """Identify commonly returned audio files, including generic binary responses."""
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        return "audio/wav"
    if data.startswith(b"OggS"):
        return "audio/ogg"
    if data.startswith(b"fLaC"):
        return "audio/flac"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "audio/webm"
    if data[4:8] == b"ftyp":
        return "audio/mp4"
    if data.startswith(b"ID3") or (len(data) > 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return "audio/mpeg"
    raise ValueError("unrecognized audio")


def video_mime_type(data: bytes) -> str:
    """Recognize the MP4 and WebM containers returned by video services."""
    if data[4:8] == b"ftyp":
        return "video/mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    raise ValueError("unrecognized video")
