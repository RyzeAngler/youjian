"""Publication order and recovery while a turn's visual media is pending."""

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4, uuid5

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect

from tests.conftest import FIXTURE_DIR, short_image, wav_bytes
from youjian.models import ErrorPart, ErrorView, MediaContent, MediaKind, MediaPart, TextPart
from youjian.storage.chat import ChatStore
from youjian.storage.database import Database
from youjian.storage.jobs import JobStore, MediaRequest
from youjian.storage.legacy_media import legacy_visual_prompt
from youjian.storage.media import MediaStore
from youjian.storage.schema import deferred_visual_replies, media_jobs, turn_portraits


@pytest.mark.parametrize("failure", [None, "video", "image"], ids=["success", "video", "image"])
def test_visual_chain_after_restart_publishes_each_result_once_and_cancels_on_failure(
    tmp_path: Path, failure: str | None
) -> None:
    now = datetime.now(UTC)
    database = Database(tmp_path)
    database.initialize()
    chat = ChatStore(database)
    conversation = chat.conversation_id()
    source = chat.accept_send(
        conversation, uuid4(), "fingerprint", now, "Asia/Shanghai", "拍拍窗外", None
    )
    jobs = JobStore(database)
    turn = jobs.next_reply()
    assert turn is not None
    caption = TextPart(text="刚好下雨了。")
    portrait = MediaContent(short_image(), "image/png")
    jobs.finish_reply(
        turn,
        now=now,
        parts=[caption],
        requests=[
            MediaRequest("video", "我站在窗前", framing="selfie"),
            MediaRequest("image", "我拿着窗边的花", framing="selfie"),
        ],
        portrait=portrait,
    )
    pending = jobs.next_media("video")
    assert pending is not None and pending.framing == "selfie"
    jobs.save_remote_submission(pending, "remote-1", "https://example.test")
    assert jobs.next_media("image") is None
    assert chat.list_messages(conversation, None, None, 30).items == [source]
    assert jobs.next_memory() is None
    MediaStore(database).replace_avatar(MediaContent(short_image((255, 0, 0)), "image/png"))

    reopened = Database(tmp_path)
    reopened.initialize()
    jobs = JobStore(reopened)
    video = jobs.next_media("video")
    assert video is not None and video.remote_id == "remote-1"
    assert jobs.get_turn_portrait(source.id) == portrait
    video_error = ErrorPart(
        error=ErrorView(code="provider_failed", service="video", message="视频生成失败。")
    )
    clip = MediaContent((FIXTURE_DIR / "clip.mp4").read_bytes(), "video/mp4")
    video_result = video_error if failure == "video" else clip
    assert jobs.finish_media(video, now, video_result) == (
        "cancelled" if failure == "video" else "waiting_for_visual"
    )
    assert jobs.finish_media(video, now, video_result) is None

    chat = ChatStore(reopened)
    (first,) = chat.list_messages(conversation, None, str(source.id), 30).items
    assert first.id == uuid5(source.id, "video")
    assert first.reply_to_message_id == source.id
    assert jobs.next_media("video") is None
    expected = [first]
    expected_context = [{"role": "user", "content": "拍拍窗外"}]
    if failure == "video":
        assert first.parts == [video_error]
        assert jobs.next_media("image") is None
    else:
        (part,) = first.parts
        assert isinstance(part, MediaPart) and part.type == "video"
        expected_context.append({"role": "assistant", "content": "[发送了视频]"})
        assert jobs.next_memory() is None
        assert jobs.next_media("audio") is None
        following = jobs.next_media("image")
        assert following is not None and following.user_message_id == source.id
        assert following.framing == "selfie" and jobs.get_turn_portrait(source.id) == portrait
        image_error = ErrorPart(
            error=ErrorView(code="provider_failed", service="image", message="照片生成失败。")
        )
        image_result = image_error if failure == "image" else portrait
        assert jobs.finish_media(following, now, image_result) == (
            "cancelled" if failure == "image" else "released"
        )
        assert jobs.finish_media(following, now, image_result) is None
        rest = chat.list_messages(conversation, None, str(first.id), 30).items
        assert rest[0].id == uuid5(source.id, "image")
        if failure == "image":
            assert len(rest) == 1 and rest[0].parts == [image_error]
        else:
            assert len(rest) == 2 and rest[1].parts == [caption]
            assert [part.type for part in rest[0].parts] == ["image"]
            assert rest[1].id == uuid5(source.id, "reply")
            expected_context.extend(
                [
                    {"role": "assistant", "content": "[发送了照片]"},
                    {"role": "assistant", "content": caption.text},
                ]
            )
        expected.extend(rest)

    assert chat.list_messages(conversation, None, None, 30).items == [source, *expected]
    assert all(message.reply_to_message_id == source.id for message in expected)
    assert jobs.next_media("image") is None
    memory = jobs.next_memory()
    assert memory is not None and memory.message.id == source.id
    assert jobs.turn_context(memory) == expected_context
    assert jobs.get_turn_portrait(source.id) is None


@pytest.mark.parametrize("kind", ["image", "video"])
@pytest.mark.parametrize("voice", [False, True], ids=["text", "voice"])
def test_visual_media_is_readable_before_the_separate_reply_page(
    tmp_path: Path, kind: MediaKind, voice: bool
) -> None:
    now = datetime.now(UTC)
    database = Database(tmp_path)
    database.initialize()
    chat = ChatStore(database)
    conversation = chat.conversation_id()
    source = chat.accept_send(
        conversation, uuid4(), "fingerprint", now, "Asia/Shanghai", "我想看看。", None
    )
    jobs = JobStore(database)
    turn = jobs.next_reply()
    assert turn is not None
    caption = TextPart(text="窗边的花开了。")
    visual = MediaRequest(kind, "窗边的花", framing="selfie")
    requests = (
        [MediaRequest("audio", caption.text, keep_transcript=True), visual] if voice else [visual]
    )
    snapshot = MediaContent(short_image(), "image/png")
    jobs.finish_reply(
        turn, now=now, parts=[] if voice else [caption], requests=requests, portrait=snapshot
    )
    assert chat.list_messages(conversation, None, str(source.id), 1).items == []
    assert jobs.next_memory() is None
    assert jobs.next_media("audio") is None
    pending = jobs.next_media(kind)
    assert pending is not None
    content = (
        MediaContent((FIXTURE_DIR / "clip.mp4").read_bytes(), "video/mp4")
        if kind == "video"
        else snapshot
    )
    assert jobs.finish_media(pending, now, content) == "released"

    first = chat.list_messages(conversation, None, str(source.id), 1)
    (message,) = first.items
    (part,) = message.parts
    assert message.id == uuid5(source.id, kind)
    assert isinstance(part, MediaPart) and part.type == kind
    assert first.has_more == (not voice)
    store = MediaStore(database)
    location = store.locate(part.media.id)
    assert location.mime_type == content.mime_type
    assert b"".join(store.read_bytes(location.row_id, 0, location.length)) == content.data
    assert jobs.get_turn_portrait(source.id) is None
    memory = jobs.next_memory()
    assert memory is not None and jobs.turn_context(memory)[-1]["content"] == caption.text

    if voice:
        assert chat.list_messages(conversation, None, first.newer_cursor, 1).items == []
        audio = jobs.next_media("audio")
        assert audio is not None and audio.user_message_id == source.id
        jobs.finish_media(audio, now, MediaContent(wav_bytes(), "audio/wav"))

    second = chat.list_messages(conversation, None, first.newer_cursor, 1)
    (reply,) = second.items
    assert reply.id == uuid5(source.id, "audio" if voice else "reply")
    assert reply.reply_to_message_id == source.id
    assert [part.type for part in reply.parts] == ["audio" if voice else "text"]
    assert not second.has_more


def test_legacy_submitted_video_resumes_and_deferred_selfie_is_classified_after_upgrade(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    db = Database(tmp_path)
    db.initialize()
    chat = ChatStore(db)
    source = chat.accept_send(
        chat.conversation_id(), uuid4(), "fingerprint", now, "Asia/Shanghai", "拍拍窗外", None
    )
    jobs = JobStore(db)
    turn = jobs.next_reply()
    assert turn is not None
    jobs.finish_reply(
        turn,
        now=now,
        parts=[],
        requests=[
            MediaRequest(
                "video", "角色设定：喜欢自拍。\n场景：拍窗外。生活化、自然光、无水印或字幕。"
            )
        ],
    )
    video = jobs.next_media("video")
    assert video is not None
    jobs.save_remote_submission(video, "original-task", "https://example.test")
    with db.write() as conn:
        migration = Operations(MigrationContext.configure(conn))
        migration.drop_column(media_jobs.name, "framing")
        turn_portraits.drop(conn)
        conn.execute(
            deferred_visual_replies.update().values(
                requests=json.dumps(
                    [
                        {"kind": "audio", "prompt": "给你看窗边的花。", "keep_transcript": True},
                        {
                            "kind": "image",
                            "prompt": "角色设定：安静。\n场景：对镜自拍。生活化、自然光、无水印或字幕。",
                        },
                    ]
                )
            )
        )
        migration.rename_table(deferred_visual_replies.name, "deferred_video_replies")
    reopened = Database(tmp_path)
    reopened.initialize()
    reopened.initialize()
    with reopened.read() as conn:
        assert not inspect(conn).has_table("deferred_video_replies")
    jobs = JobStore(reopened)
    resumed = jobs.next_media("video")
    assert (
        resumed is not None and resumed.remote_id == "original-task" and resumed.framing == "scene"
    )
    assert jobs.get_turn_portrait(source.id) is None
    clip = MediaContent((FIXTURE_DIR / "clip.mp4").read_bytes(), "video/mp4")
    assert jobs.finish_media(resumed, now, clip) == "waiting_for_visual"
    photo = jobs.next_media("image")
    assert photo is not None and photo.framing == "selfie"
    assert jobs.next_media("audio") is None
    with reopened.write() as conn:
        # Older SQLite queues can recycle a row ID after its predecessor is acknowledged.
        conn.execute(media_jobs.update().where(media_jobs.c.id == photo.id).values(id=resumed.id))
    assert jobs.finish_media(resumed, now, clip) is None
    jobs.save_remote_submission(resumed, "late-duplicate", "https://example.test")
    photo = jobs.next_media("image")
    assert photo is not None and photo.id == resumed.id and photo.remote_id is None
    jobs.finish_media(photo, now, MediaContent(short_image(), "image/png"))
    audio = jobs.next_media("audio")
    assert audio is not None and audio.user_message_id == source.id


def test_legacy_independent_attachments_wait_for_visuals_without_blocking_other_turns(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    database = Database(tmp_path)
    database.initialize()
    chat = ChatStore(database)
    conversation = chat.conversation_id()
    source = chat.accept_send(
        conversation, uuid4(), "original", now, "Asia/Shanghai", "拍一下窗外", None
    )
    jobs = JobStore(database)
    turn = jobs.next_reply()
    assert turn is not None
    original_text = TextPart(text="升级前已经发出的回复。")
    jobs.finish_reply(turn, now=now, parts=[original_text], requests=[])
    with database.write() as connection:
        connection.execute(
            media_jobs.insert(),
            [
                {
                    "conversation_id": str(conversation),
                    "user_message_id": str(source.id),
                    "kind": kind,
                    "prompt": "升级前仍在等待的工作",
                }
                for kind in ("audio", "image", "video")
            ],
        )

    second = chat.accept_send(
        conversation, uuid4(), "later", now, "Asia/Shanghai", "现在呢？", None
    )
    later = jobs.next_reply()
    assert later is not None
    jobs.finish_reply(later, now=now, parts=[], requests=[MediaRequest("audio", "另一轮语音")])
    audio = jobs.next_media("audio")
    assert audio is not None and audio.user_message_id == second.id
    jobs.finish_media(audio, now, MediaContent(wav_bytes(), "audio/wav"))
    assert jobs.next_media("audio") is None
    assert jobs.next_media("image") is None
    assert jobs.next_memory() is None

    video = jobs.next_media("video")
    assert video is not None and video.user_message_id == source.id
    jobs.finish_media(
        video, now, MediaContent((FIXTURE_DIR / "clip.mp4").read_bytes(), "video/mp4")
    )
    image = jobs.next_media("image")
    assert image is not None and image.user_message_id == source.id
    assert jobs.next_media("audio") is None
    error = ErrorPart(
        error=ErrorView(code="provider_failed", service="image", message="照片失败。")
    )
    jobs.finish_media(image, now, error)
    assert jobs.next_media("audio") is None
    linked = [
        message
        for message in chat.list_messages(conversation, None, None, 30).items
        if message.reply_to_message_id == source.id
    ]
    assert [message.parts[0].type for message in linked] == ["text", "video", "error"]
    assert linked[0].parts == [original_text] and linked[-1].parts == [error]
    memory = jobs.next_memory()
    assert memory is not None and memory.message.id == source.id


@pytest.mark.parametrize(
    ("shot", "expected"),
    [
        ("拍窗外", "scene"),
        ("不拍人，只拍窗台上的花", "scene"),
        ("不要自拍，拍车窗上的雨", "scene"),
        ("拍窗外，照片里我不露脸", "scene"),
        ("拍桌上的自拍杆", "scene"),
        ("no selfie, just the garden", "scene"),
        ("拿着便当自拍", "selfie"),
        ("a selfie by the window", "selfie"),
        ("我本人出镜挥手", "selfie"),
    ],
)
def test_only_legacy_shot_decides_person_reference(shot: str, expected: str) -> None:
    prompt = (
        f"制作「小又」在聊天里随手分享给恋人的日常照片。角色设定：喜欢自拍。\n场景：{shot}。"
        "角色入镜时保留成年、黑长直、简约深色穿搭的日常质感；拍饭菜、桌面或街景时采用第一人称手机随手拍视角。"
        "自然光、无水印或字幕。\n\n最终镜头要求：全程只能使用角色本人手持手机的前置镜头自拍，或角色本人第一人称手机视角。"
    )
    framing, provider_prompt = legacy_visual_prompt(prompt)
    assert framing == expected and shot in provider_prompt
    assert "喜欢自拍" not in provider_prompt and "角色入镜时" not in provider_prompt
    constraint = (
        "第一人称手机视角，只拍眼前的景物或物品，画面中没有人物"
        if expected == "scene"
        else "保持参考头像的同一张脸"
    )
    assert constraint in provider_prompt
