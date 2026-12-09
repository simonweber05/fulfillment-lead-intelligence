import uuid

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_domain_registry_service
from app.domain_registry.repository import (
    ActiveExclusionConflictError,
    ExclusionNotFoundError,
)
from app.domain_registry.schemas import ExclusionRead, ExclusionRevokeRequest
from app.domain_registry.service import DomainRegistryService

router = APIRouter(prefix="/exclusions", tags=["exclusions"])


@router.post("/{public_id}/revoke", response_model=ExclusionRead)
def revoke_exclusion(
    public_id: uuid.UUID,
    payload: ExclusionRevokeRequest,
    service: DomainRegistryService = Depends(get_domain_registry_service),
) -> ExclusionRead:
    try:
        return service.revoke_exclusion(exclusion_public_id=public_id, payload=payload)
    except ExclusionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ActiveExclusionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
