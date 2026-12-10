"""Settings are updated atomically and returned through a separate public view."""

import json
import re
from collections.abc import Collection

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert

from youjian.models import (
    SERVICES,
    ApiError,
    Persona,
    ServiceName,
    Settings,
    SettingsPatch,
    SettingsView,
    default_persona,
    handoff_persona,
)
from youjian.providers.endpoints import is_ark_endpoint, is_doubao_speech_endpoint
from youjian.storage.database import Database
from youjian.storage.schema import settings as settings_table


def _upgrade_default_persona(persona: Persona) -> Persona:
    """Refresh only recognizable built-in fields, preserving edited examples as a set."""
    previous = handoff_persona()
    if persona.name == "小满":
        previous.name = "小满"
        previous.description = (
            "小满是个温柔、有点俏皮的成年女生。平时喜欢下厨，周末偶尔去公园走走。"
            "和对方关系亲近，用日常口语，想到什么就说一两句。听见烦心事先听对方说完。"
        )
        previous.dialogue_examples = previous.dialogue_examples[:1]
    if (persona.name, persona.description) != (previous.name, previous.description):
        return persona

    upgraded = default_persona()
    if persona.dialogue_examples != previous.dialogue_examples:
        upgraded.dialogue_examples = persona.dialogue_examples
    return upgraded


def _load(document: str | None) -> Settings:
    if document is None:
        return Settings()
    data = json.loads(document)
    services = data.setdefault("services", {})
    for name in SERVICES:
        config = services.setdefault(name, {})
        previous_adapter = config.pop("provider", None)
        if (
            name == "tts"
            and previous_adapter == "volcengine"
            and is_doubao_speech_endpoint(config.get("base_url"))
        ):
            # The old UI stored a catalog alias instead of the Speech API's wire identifier.
            alias = re.fullmatch(r"doubao-([a-z][a-z-]*)-(\d+)-(\d+)", config.get("model") or "")
            if alias:
                family, major, minor = alias.groups()
                config["model"] = f"{family}-{major}.{minor}"
    previous_mode = data.pop("reply_mode", None)
    settings = Settings.model_validate(data)
    if previous_mode is not None:
        if "voice_enabled" not in data:
            settings.voice_enabled = previous_mode in {"both", "audio"}
        if "video_enabled" not in data:
            settings.video_enabled = settings.services["video"].is_configured
    settings.persona = _upgrade_default_persona(settings.persona)
    return settings


class SettingsStore:
    def __init__(self, database: Database, ark_key: SecretStr | None = None) -> None:
        self.database = database
        self._startup_keys: dict[ServiceName, SecretStr] = (
            {name: ark_key for name in ("llm", "tts", "image", "video")} if ark_key else {}
        )

    def _use_startup_keys(
        self, settings: Settings, replaced_keys: Collection[ServiceName] = ()
    ) -> Settings:
        for name, key in self._startup_keys.items():
            service = settings.services[name]
            if (
                name not in replaced_keys
                and service.api_key is None
                and is_ark_endpoint(service.base_url)
            ):
                service.api_key = key
        return settings

    def get(self) -> Settings:
        """Read the latest settings, defaulting to the first-run configuration."""
        with self.database.read() as connection:
            document = connection.scalar(
                select(settings_table.c.document).where(settings_table.c.singleton == 1)
            )
        return self._use_startup_keys(_load(document))

    def patch(self, patch: SettingsPatch) -> SettingsView:
        """Merge against the latest committed state and save as one operation."""
        replaced_keys = {
            name
            for name, changes in (patch.services or {}).items()
            if "api_key" in changes.model_fields_set
        }
        with self.database.write() as connection:
            document = connection.scalar(
                select(settings_table.c.document).where(settings_table.c.singleton == 1)
            )
            current = _load(document)
            updated = current.with_patch(patch)
            # Check the effective configuration without persisting startup credentials.
            effective = self._use_startup_keys(updated.model_copy(deep=True), replaced_keys)
            if patch.voice_id is not None and not effective.services["tts"].is_configured:
                raise ApiError(
                    409, "service_not_configured", "请先配置语音合成服务再选择音色。", "tts"
                )

            data = updated.model_dump(mode="json")
            for name, service in updated.services.items():
                if service.api_key is not None:
                    data["services"][name]["api_key"] = service.api_key.get_secret_value()

            save = insert(settings_table).values(
                singleton=1, document=json.dumps(data, ensure_ascii=False)
            )
            connection.execute(
                save.on_conflict_do_update(
                    index_elements=[settings_table.c.singleton],
                    set_={"document": save.excluded.document},
                )
            )
        for name in replaced_keys:
            self._startup_keys.pop(name, None)
        return effective.public_view()
