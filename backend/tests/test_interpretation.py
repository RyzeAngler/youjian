"""Exercise direct media requests and explicit opt-outs in Chinese."""

import pytest

from youjian.agent.interpret import VisualKind, prohibited_media, requested_visuals
from youjian.models import MediaKind


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("发张照片看看，顺便拍个视频吧。", ("image", "video")),
        ("别发照片，拍个视频吧。", ("video",)),
        ("我想看看你的视频。", ("video",)),
        ("图片发给我吧。", ("image",)),
        ("今天雨挺大，你看窗外了吗？", ()),
        ("我看了一段视频，挺逗的。", ()),
    ],
)
def test_recognize_explicit_visual_requests(message: str, expected: tuple[VisualKind, ...]) -> None:
    assert requested_visuals(message) == expected


def test_visual_requests_and_prohibitions_are_independent() -> None:
    assert prohibited_media("照片以后发，今天别拍视频。") == frozenset({"video"})
    assert prohibited_media("不用发你的自拍，也不想看视频。") == frozenset({"image", "video"})


@pytest.mark.parametrize(
    ("message", "kinds"),
    [
        ("我现在不方便听，别发语音。", {"audio"}),
        ("打字回我就行。", {"audio"}),
        ("今天只用文字聊。", {"audio", "image", "video"}),
        ("我刚听了段语音，笑坏了。", set()),
    ],
)
def test_detect_explicit_recording_opt_out(message: str, kinds: set[MediaKind]) -> None:
    assert prohibited_media(message) == frozenset(kinds)
