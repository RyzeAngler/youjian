"""Settings and isolated provider checks."""

from fastapi import APIRouter, Depends

from youjian.api.dependencies import Services
from youjian.api.inputs import require_json
from youjian.models import ServiceCheckResult, ServiceName, SettingsPatch, SettingsView

router = APIRouter()


@router.get("/settings", operation_id="getSettings")
async def settings(services: Services) -> SettingsView:
    return services.settings.get().public_view()


@router.patch("/settings", operation_id="updateSettings", dependencies=[Depends(require_json)])
async def patch_settings(patch: SettingsPatch, services: Services) -> SettingsView:
    return services.settings.patch(patch)


@router.post(
    "/settings/services/{service}/checks",
    operation_id="checkService",
    response_model_exclude_none=True,
)
async def check_service(service: ServiceName, services: Services) -> ServiceCheckResult:
    return await services.checks.run(service)
