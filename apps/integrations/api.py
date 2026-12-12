from uuid import UUID

from ninja import Path, Router

from apps.common.schemas import OpeningImportInput
from apps.integrations.imports import opening_import
from apps.organizations.access import context
from apps.organizations.api import mutate

router = Router(tags=["Controlled imports"])


@router.post("/imports/opening-balances", response={200: dict, 201: dict, 202: dict})
def import_opening(request, org_id: Path[UUID], data: OpeningImportInput):
    ctx = context(request, org_id, "accounting.write")
    return mutate(
        request,
        ctx,
        "opening-import.validate" if data.dry_run else "opening-import.create",
        data.model_dump(),
        lambda: opening_import(ctx, data),
    )
