"""Store binary media and read large responses without loading full blobs."""

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

from youjian.models import ApiError, MediaContent, MediaRef
from youjian.storage.database import Database


@dataclass(frozen=True)
class MediaLocation:
    row_id: int
    mime_type: str
    length: int


def save_media(connection: sqlite3.Connection, content: MediaContent) -> MediaRef:
    """Insert a media blob using the caller's transaction."""
    media_id = uuid4()
    connection.execute(
        "INSERT INTO media (id, mime_type, data) VALUES (?, ?, ?)",
        (str(media_id), content.mime_type, content.data),
    )
    return MediaRef(id=media_id, mime_type=content.mime_type, url=f"/api/v1/media/{media_id}")


class MediaStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def save(self, content: MediaContent) -> MediaRef:
        """Commit a standalone sample produced by the service checker."""
        with self.database.write() as connection:
            return save_media(connection, content)

    def locate(self, media_id: UUID) -> MediaLocation:
        """Return database coordinates and response metadata for the immutable blob."""
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT rowid, mime_type, length(data) FROM media WHERE id = ?", (str(media_id),)
            ).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "这段媒体不存在。")
        return MediaLocation(row[0], row[1], row[2])

    def read_bytes(self, row_id: int, offset: int, length: int) -> Iterator[bytes]:
        """Stream a contiguous slice in bounded chunks."""
        with (
            self.database.read() as connection,
            connection.blobopen("media", "data", row_id, readonly=True) as blob,
        ):
            blob.seek(offset)
            while length:
                chunk = blob.read(min(length, 64 * 1024))
                if not chunk:
                    break
                length -= len(chunk)
                yield chunk

    def get_avatar(self) -> MediaContent | None:
        """Read the current uploaded avatar, if present."""
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT data, mime_type FROM avatar WHERE singleton = 1"
            ).fetchone()
        return MediaContent(row["data"], row["mime_type"]) if row is not None else None

    def replace_avatar(self, avatar: MediaContent) -> None:
        """Replace the avatar with an already validated image in one transaction."""
        with self.database.write() as connection:
            connection.execute(
                """INSERT INTO avatar (singleton, mime_type, data) VALUES (1, ?, ?)
                   ON CONFLICT (singleton) DO UPDATE
                       SET mime_type = excluded.mime_type, data = excluded.data""",
                (avatar.mime_type, avatar.data),
            )
