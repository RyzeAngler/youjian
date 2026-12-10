"""Settings are updated atomically and returned through a separate public view."""

import json

from youjian.models import Settings, SettingsPatch, SettingsView
from youjian.storage.database import Database


class SettingsStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def get(self) -> Settings:
        """Read the latest settings, defaulting to the first-run configuration."""
        with self.database.read() as connection:
            row = connection.execute("SELECT document FROM settings WHERE singleton = 1").fetchone()
        return Settings.model_validate_json(row["document"]) if row is not None else Settings()

    def patch(self, patch: SettingsPatch) -> SettingsView:
        """Merge against the latest committed state and save as one operation."""
        with self.database.write() as connection:
            row = connection.execute("SELECT document FROM settings WHERE singleton = 1").fetchone()
            current = (
                Settings.model_validate_json(row["document"]) if row is not None else Settings()
            )
            updated = current.with_patch(patch)

            data = updated.model_dump(mode="json")
            for name, service in updated.services.items():
                if service.api_key is not None:
                    data["services"][name]["api_key"] = service.api_key.get_secret_value()

            connection.execute(
                """INSERT INTO settings (singleton, document) VALUES (1, ?)
                   ON CONFLICT (singleton) DO UPDATE SET document = excluded.document""",
                (json.dumps(data, ensure_ascii=False),),
            )
        return updated.public_view()
