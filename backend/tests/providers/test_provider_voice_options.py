"""Verify the public voice catalog is scoped to documented interfaces and models."""

import pytest

from youjian.models import ServiceConfig
from youjian.providers.speech.voices import list_voice_options

_ARK = "https://ark.cn-beijing.volces.com"
_ARK_MODEL = "doubao-seed-audio-1-5-261128"
_OPENAI = "https://api.openai.com/v1"


@pytest.mark.parametrize(
    ("base_url", "model"),
    [
        (_ARK, _ARK_MODEL),
        (f"{_ARK}/api/v3/", _ARK_MODEL),
        (f"{_ARK}/api/v3/contents/generations", "doubao-seed-audio-1-5-270101"),
    ],
)
def test_ark_seed_audio_returns_public_presets_without_an_api_key(
    base_url: str, model: str
) -> None:
    options = list_voice_options(ServiceConfig(base_url=base_url, model=model))

    assert [option.model_dump() for option in options] == [
        {"id": "zh_female_vv_uranus_bigtts", "label": "Vivi 2.0"},
        {"id": "zh_female_xiaohe_uranus_bigtts", "label": "小何 2.0"},
        {"id": "zh_male_m191_uranus_bigtts", "label": "云舟 2.0"},
        {"id": "zh_male_taocheng_uranus_bigtts", "label": "小天 2.0"},
    ]


@pytest.mark.parametrize("model", ["tts-1", "tts-1-hd", "gpt-4o-mini-tts-2025-12-15"])
def test_official_openai_speech_returns_a_shared_voice_subset(model: str) -> None:
    options = list_voice_options(ServiceConfig(base_url=_OPENAI, model=model))

    assert {option.id for option in options} == {
        "alloy",
        "echo",
        "fable",
        "nova",
        "onyx",
        "shimmer",
    }


@pytest.mark.parametrize(
    ("base_url", "model"),
    [
        (None, _ARK_MODEL),
        (_ARK, None),
        (_ARK, "ep-private-deployment"),
        (_ARK, "doubao-seed-audio-1-5"),
        (_ARK, "doubao-seed-audio-1-0-261128"),
        (_ARK, "doubao-seed-audio-1-50-261128"),
        (f"{_ARK}/api/coding/v3", _ARK_MODEL),
        ("http://ark.cn-beijing.volces.com/api/v3", _ARK_MODEL),
        ("https://ark.cn-beijing.volces.com:9443/api/v3", _ARK_MODEL),
        ("https://ark.cn-beijing.volces.com.example.test/api/v3", _ARK_MODEL),
        ("https://openspeech.bytedance.com", "seed-audio-1.0"),
        (_OPENAI, "custom-voice-model"),
        ("https://api.openai.com.example.test/v1", "tts-1-hd"),
    ],
)
def test_voice_catalog_returns_no_choices_for_unknown_capabilities(
    base_url: str | None, model: str | None
) -> None:
    assert list_voice_options(ServiceConfig(base_url=base_url, model=model)) == []
