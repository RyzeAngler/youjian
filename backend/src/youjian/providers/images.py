"""Read and validate the single image returned by a generation request."""

import asyncio
import base64
from dataclasses import dataclass
from typing import Any

from PIL import Image

from youjian.binary_media import image_mime_type
from youjian.models import MediaContent
from youjian.providers.transport import (
    IMAGE_LIMIT,
    ProviderHTTP,
    provider_error,
    provider_status_error,
    validate_media_url,
)


@dataclass(frozen=True)
class GeneratedImage:
    url: str | None = None
    inline: str | None = None

    async def check_receipt(self, http: ProviderHTTP) -> None:
        """Verify inline data locally or check a URL receipt without fetching the image."""
        if self.url and not self.inline:
            validate_media_url("image", self.url)
        else:
            await self.download(http)

    async def download(self, http: ProviderHTTP) -> MediaContent:
        try:
            if self.inline:
                binary = base64.b64decode(self.inline, validate=True)
            elif self.url:
                binary = await http.public_media("image", self.url, IMAGE_LIMIT)
            else:
                raise ValueError
            if len(binary) > IMAGE_LIMIT:
                raise ValueError
            mime_type = await asyncio.to_thread(image_mime_type, binary)
            return MediaContent(binary, mime_type)
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise provider_error("image") from None


def read_image_response(data: Any) -> GeneratedImage:
    try:
        if isinstance(error := data.get("error"), dict):
            raise provider_status_error("image", None, error.get("code"))
        result = data["data"][0]
        if isinstance(error := result.get("error"), dict):
            raise provider_status_error("image", None, error.get("code"))
        url = result.get("url")
        inline = result.get("b64_json")
        if not isinstance(url, str):
            url = None
        if not isinstance(inline, str):
            inline = None
        if url or inline:
            return GeneratedImage(url, inline)
        raise ValueError
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        raise provider_error("image") from None
