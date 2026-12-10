"""Settings and isolated provider checks."""

from fastapi import APIRouter, Depends, Response

from youjian.api.dependencies import Services
from youjian.api.inputs import require_json
from youjian.models import (
    ServiceCheckResult,
    ServiceName,
    SettingsPatch,
    SettingsView,
    VoiceOptions,
)
from youjian.observability import event
from youjian.providers.speech.voices import list_voice_options

router = APIRouter()


@router.get("/settings", operation_id="getSettings")
async def settings(services: Services) -> SettingsView:
    return services.settings.get().public_view()


@router.patch("/settings", operation_id="updateSettings", dependencies=[Depends(require_json)])
async def patch_settings(patch: SettingsPatch, services: Services) -> SettingsView:
    updated = services.settings.patch(patch)
    event(
        "settings.updated",
        fields=",".join(sorted(patch.model_fields_set)),
        services=",".join(sorted(patch.services or {})),
    )
    return updated


@router.get("/settings/services/tts/voices", operation_id="listTtsVoices")
async def tts_voices(services: Services, response: Response) -> VoiceOptions:
    response.headers["Cache-Control"] = "no-store"
    config = services.settings.get().services["tts"]
    return VoiceOptions(items=list_voice_options(config) if config.is_configured else [])


@router.post(
    "/settings/services/{service}/checks",
    operation_id="checkService",
    response_model_exclude_none=True,
)
async def check_service(service: ServiceName, services: Services) -> ServiceCheckResult:
    return await services.checks.run(service)
