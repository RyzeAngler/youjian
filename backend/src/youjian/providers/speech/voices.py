"""Published built-in voices for documented speech synthesis interfaces."""

import re
import tomllib
from importlib.resources import files

from youjian.models import ServiceConfig, VoiceOption
from youjian.providers.endpoints import is_ark_audio_endpoint, is_openai_api_root

_VOICE_CATALOG = tomllib.loads(
    files(__package__).joinpath("voice_catalog.toml").read_text(encoding="utf-8")
)


def list_voice_options(config: ServiceConfig) -> list[VoiceOption]:
    """Return the public presets documented for this endpoint and model family."""
    base_url = config.base_url
    model = config.model
    if not base_url or not model:
        return []
    if is_ark_audio_endpoint(base_url):
        catalog = _VOICE_CATALOG["ark"]
    elif is_openai_api_root(base_url):
        catalog = _VOICE_CATALOG["openai"]
    else:
        return []
    if not re.fullmatch(catalog["model_pattern"], model):
        return []
    return [VoiceOption.model_validate(voice) for voice in catalog["voices"]]
