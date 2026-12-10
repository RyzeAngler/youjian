"""Detect direct visual requests and explicit media opt-outs."""

import re
from typing import Literal

from youjian.models import MediaKind

VisualKind = Literal["image", "video"]

_IMAGE_REQUEST = re.compile(
    r"(?:发|拍|分享|生成|给我看)(?:我|给我)?(?:一)?(?:张)?(?:你(?:的|做的))?"
    r"(?:照片|图片|自拍|照|图)(?:看看|给我|吧|呗|吗|呀|嘛|一下|[，,。？！!?\s]|$)"
    r"|(?:想|能|可以|让我|给我)看看?(?:一下)?(?:你(?:的)?)?"
    r"(?:照片|图片|自拍)"
    r"|给我一?张(?:照片|图片|自拍)"
    r"|(?:照片|图片|自拍)发给?我"
)
_VIDEO_REQUEST = re.compile(
    r"(?:发|拍|录|生成|给我看)(?:我|给我)?(?:一)?(?:个|段|条)?(?:短)?视频"
    r"|(?:想|能|可以|让我|给我)看看?(?:一下)?(?:你(?:的)?)?(?:短)?视频"
    r"|给我一?(?:个|段|条)(?:短)?视频"
    r"|(?:短)?视频发给?我"
)
_SELFIE_INVITATION = re.compile(
    r"(?:^|[，,。？！!?；;\n])\s*我?(?:现在|这会儿?)?"
    r"想看看你(?:呀|啊|啦|吧|呗|嘛)?\s*(?=$|[，,。？！!?；;\n])"
)
_MEDIA_PROHIBITION = re.compile(
    r"(?:不想看|不想听|别|不用|不要|不许|不必)[^，,。！？!?\n]{0,6}?"
    r"(照片|图片|自拍|视频|语音|音频)"
)
_TEXT_ONLY = re.compile(r"(?:只(?:用|发|回(?:复)?)文字|仅(?:用|发)文字)")
_TYPE_REPLY = re.compile(r"(?:用文字|打字)(?:回(?:复)?我|就好|就行)")
_CLAUSE = re.compile(r"([^，,。！？!?；;\n…]+)([，,。！？!?；;\n…]*)")
_MEDIA = r"(?:自拍(?:照)?|照片|图片|短?视频|语音)"
_WHEN = r"(?:刚刚?|已经|马上|这就|等下|等一下|等会儿?|一会儿?|待会儿?)"
# Match the speaker announcing a delivery. A recollection or a request to the user
# (e.g. “昨天你发的照片真好看”, “有空给我发张照片吧”) is ordinary conversation.
_MEDIA_DELIVERY = re.compile(
    rf"(?:(?:我(?:{_WHEN})?|{_WHEN}我?)发(?:给你)?|(?:我?{_WHEN})?我?给你(?:发|拍|录))"
    rf"(?:了|好)?(?:一?[张段条个])?{_MEDIA}(?:给你(?:看|听)?)?"
    r"(?:看看|听听|啦|了|哦|哈|吧)?$"
    rf"|^(?:我?{_WHEN})?我?(?:把)?(?:这[张段条个])?{_MEDIA}"
    r"(?:已经|刚刚?)?(?:发给你|发你|发过去|发出)(?:了|啦|了哦)?$"
)
# Without a visual context these short phrases also describe ordinary activities.
_CAMERA_NOTICE = re.compile(
    rf"^我?(?:刚刚?|刚才)?(?:随手)?拍了(?:一?张|一段)(?:现在的样子|{_MEDIA}|给你(?:看)?)?$"
    r"|^我?(?:这就|马上|现在就)?(?:给你)?(?:拍|录)(?:一下|一张|一段)(?:给你(?:看)?)?$"
)
_ARRIVAL_NOTICE = re.compile(
    r"^(?:等下|等会儿?|一会儿?|待会儿?|马上|等一下)(?:你)?就(?:能|会|可以)?"
    r"(?:看到|收到)(?:了|啦|哦|的|它|照片|视频)*$"
    r"|^(?:等下|一会儿?|待会儿?|马上|这就)(?:我)?(?:发你|发给你|给你发)(?:看|看看|啦|哦)?$"
)
_WAIT = re.compile(r"^(?:等等|稍等(?:一下)?|等我(?:一下|一会儿?)|等一下)(?:啊|哈|呀|哦)?$")
_KIND_BY_LABEL: dict[str, MediaKind] = {
    "照片": "image",
    "图片": "image",
    "自拍": "image",
    "视频": "video",
    "语音": "audio",
    "音频": "audio",
}


def requested_visuals(text: str) -> tuple[VisualKind, ...]:
    """Recognize direct asks so missing services can report an explicit error."""
    kinds: list[VisualKind] = []
    clean = _MEDIA_PROHIBITION.sub("", text)
    if _IMAGE_REQUEST.search(clean) or _SELFIE_INVITATION.search(clean):
        kinds.append("image")
    if _VIDEO_REQUEST.search(clean):
        kinds.append("video")
    return tuple(kinds)


def caption_text(reply: str, *, visual_context: bool) -> str:
    """Keep conversational clauses and remove announcements of an attachment delivery."""
    clauses = _CLAUSE.findall(reply)
    lines = [text.strip() for text, _ in clauses]
    deliveries = {i for i, line in enumerate(lines) if _MEDIA_DELIVERY.fullmatch(line)}
    camera = {i for i, line in enumerate(lines) if _CAMERA_NOTICE.fullmatch(line)}
    arrival = {i for i, line in enumerate(lines) if _ARRIVAL_NOTICE.fullmatch(line)}
    if visual_context or deliveries or (camera and arrival):
        deliveries.update(camera, arrival)
        for i, line in enumerate(lines):
            if _WAIT.fullmatch(line) and (
                len(lines) == 1
                or i - 1 in deliveries
                or i + 1 in deliveries
                or (i + 1 < len(lines) and lines[i + 1].startswith("给你看"))
            ):
                deliveries.add(i)
    if not deliveries:
        return reply
    kept = "".join(
        text + end for i, (text, end) in enumerate(clauses) if i not in deliveries
    ).strip()
    return kept.rstrip("，,；;") + "。" if kept.endswith(("，", ",", "；", ";")) else kept


def prohibited_media(text: str) -> frozenset[MediaKind]:
    """Hold back model-proposed media when the user explicitly opts out."""
    if _TEXT_ONLY.search(text):
        return frozenset({"audio", "image", "video"})
    kinds = {_KIND_BY_LABEL[match[1]] for match in _MEDIA_PROHIBITION.finditer(text)}
    if _TYPE_REPLY.search(text):
        kinds.add("audio")
    return frozenset(kinds)
