"""Recognize the official API endpoints supported by the app."""

from urllib.parse import urlsplit

_ARK_HOSTS = frozenset({"ark.cn-beijing.volces.com"})
_DOUBAO_SPEECH_HOSTS = frozenset({"openspeech.bytedance.com", "voice.cn-beijing.volces.com"})
_OPENAI_HOSTS = frozenset({"api.openai.com"})
_ARK_API_PATH = "/api/v3"
_ARK_AUDIO_PATH = "/contents/generations"


def is_ark_endpoint(base_url: str | None) -> bool:
    """Match an official Ark HTTPS endpoint eligible to receive an Ark key."""
    return _is_official_https_endpoint(base_url, _ARK_HOSTS)


def is_doubao_speech_endpoint(base_url: str | None) -> bool:
    """Match a native Doubao Speech HTTPS endpoint."""
    return _is_official_https_endpoint(base_url, _DOUBAO_SPEECH_HOSTS)


def ark_audio_api_root(base_url: str) -> str:
    """Normalize an Ark origin, API root, or complete audio generation URL."""
    root = base_url.rstrip("/").removesuffix(_ARK_AUDIO_PATH)
    return root if urlsplit(root).path else root + _ARK_API_PATH


def is_ark_audio_endpoint(base_url: str) -> bool:
    """Match the documented Ark audio generation interface."""
    return (
        is_ark_endpoint(base_url) and urlsplit(ark_audio_api_root(base_url)).path == _ARK_API_PATH
    )


def is_openai_api_root(base_url: str) -> bool:
    """Match the public OpenAI API root."""
    return (
        _is_official_https_endpoint(base_url, _OPENAI_HOSTS)
        and urlsplit(base_url).path.rstrip("/") == "/v1"
    )


def _is_official_https_endpoint(base_url: str | None, hosts: frozenset[str]) -> bool:
    if not base_url:
        return False
    try:
        endpoint = urlsplit(base_url)
        return (
            endpoint.scheme == "https"
            and endpoint.hostname in hosts
            and endpoint.port in (None, 443)
            and endpoint.username is None
            and not endpoint.query
            and not endpoint.fragment
        )
    except ValueError:
        return False
