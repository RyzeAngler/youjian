"""Recover the camera intent of visual jobs accepted before framing was stored."""

import re

from youjian.models.chat import VisualFraming

_TEMPLATE_END = re.compile(
    r"。角色入镜时|。生活化、自然光|。自然光[、，]无水印|(?:^|\n+)最终镜头要求[：:]"
)
_SELFIE = re.compile(
    r"自拍(?!杆)|\bselfie\b|(?:本人|自己|角色|小又|我|拍摄者)(?:亲自|正面|侧身|也)?(?:出镜|入镜|露脸)"
    r"|(?:拍下?|拍到|拍着)(?:我自己|自己|我|本人)的(?:脸|正脸|侧脸)",
    re.IGNORECASE,
)
_NO_PERSON = re.compile(
    r"(?:不|别|勿|避免|拒绝|禁止|非|没有)[^，。！？\n]{0,7}"
    r"(?:自拍|出镜|入镜|露脸|拍(?:到|摄)?(?:人物?|自己|我))"
    r"|(?:无人(?:出镜|入镜|物)|(?:画面|镜头)[^，。！？\n]{0,4}(?:无人|没有人)|不含人)"
    r"|只拍(?:景物|风景|食物|物品|窗外)|\b(?:no|not a|without a)\s+selfie\b"
    r"|\bno (?:people|person|faces?)\b",
    re.IGNORECASE,
)


def legacy_visual_prompt(prompt: str) -> tuple[VisualFraming, str]:
    """Classify the recorded shot without treating old persona or camera boilerplate as intent."""
    # The shipped templates put this marker on a new line after the persona.
    _, marker, shot = prompt.rpartition("\n场景：")
    if not marker:
        shot = re.split(r"场景[：:]", prompt, maxsplit=1)[-1]
    shot = _TEMPLATE_END.split(shot, maxsplit=1)[0].strip().rstrip("。")
    if _SELFIE.search(shot) and not _NO_PERSON.search(shot):
        framing: VisualFraming = "selfie"
        camera = "角色本人手持手机自拍，保持参考头像的同一张脸、五官和发型。"
    else:
        framing = "scene"
        camera = "第一人称手机视角，只拍眼前的景物或物品，画面中没有人物。"
    return framing, f"{camera}\n场景：{shot}。自然光，无水印或字幕。"
