"""Store binary media and read large responses without loading full blobs."""

from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import Connection, column, func, select
from sqlalchemy.dialects.sqlite import insert

from youjian.models import ApiError, MediaContent, MediaRef
from youjian.storage.database import Database
from youjian.storage.schema import avatar as avatar_table
from youjian.storage.schema import media


@dataclass(frozen=True)
class MediaLocation:
    row_id: int
    mime_type: str
    length: int


def save_media(connection: Connection, content: MediaContent) -> MediaRef:
    """Insert a media blob using the caller's transaction."""
    media_id = uuid4()
    connection.execute(
        media.insert().values(id=str(media_id), mime_type=content.mime_type, data=content.data)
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
                select(column("rowid"), media.c.mime_type, func.length(media.c.data)).where(
                    media.c.id == str(media_id)
                )
            ).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "这段媒体不存在。")
        return MediaLocation(row[0], row[1], row[2])

    def read_bytes(self, row_id: int, offset: int, length: int) -> Iterator[bytes]:
        """Stream a contiguous slice in bounded chunks."""
        with (
            self.database.read() as connection,
            connection.connection.driver_connection.blobopen(
                media.name, "data", row_id, readonly=True
            ) as blob,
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
            row = (
                connection.execute(
                    select(avatar_table.c.data, avatar_table.c.mime_type).where(
                        avatar_table.c.singleton == 1
                    )
                )
                .mappings()
                .first()
            )
        return MediaContent(row["data"], row["mime_type"]) if row is not None else None

    def replace_avatar(self, avatar: MediaContent) -> None:
        """Replace the avatar with an already validated image in one transaction."""
        with self.database.write() as connection:
            save = insert(avatar_table).values(
                singleton=1, mime_type=avatar.mime_type, data=avatar.data
            )
            connection.execute(
                save.on_conflict_do_update(
                    index_elements=[avatar_table.c.singleton],
                    set_={"mime_type": save.excluded.mime_type, "data": save.excluded.data},
                )
            )
