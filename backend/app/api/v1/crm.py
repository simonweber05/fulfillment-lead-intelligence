from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_crm_sync_service
from app.crm.base import CrmConfigurationError
from app.crm.schemas import (
    CrmSyncBatchResponse,
    CrmSyncQualifiedRequest,
    CrmSyncRecordRead,
    CrmSyncStatus,
)
from app.crm.service import CrmSyncService

router = APIRouter(prefix="/crm", tags=["crm"])


@router.post("/sync-qualified", response_model=CrmSyncBatchResponse)
async def sync_qualified_leads_to_crm(
    payload: CrmSyncQualifiedRequest | None = None,
    service: CrmSyncService = Depends(get_crm_sync_service),
) -> CrmSyncBatchResponse:
    req = payload or CrmSyncQualifiedRequest()
    try:
        return await service.sync_qualified_leads(
            provider=req.provider,
            limit=req.limit,
            force_resync=req.force_resync,
        )
    except CrmConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.get("/sync-records", response_model=list[CrmSyncRecordRead])
def list_crm_sync_records(
    provider: str | None = Query(default=None, min_length=1, max_length=50),
    sync_status: CrmSyncStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    service: CrmSyncService = Depends(get_crm_sync_service),
) -> list[CrmSyncRecordRead]:
    return service.list_sync_records(
        provider=provider,
        sync_status=sync_status,
        limit=limit,
        offset=offset,
    )
