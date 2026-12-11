import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app.api.deps import get_domain_registry_service
from app.domain_registry.repository import (
    ActiveExclusionConflictError,
    DomainNotFoundError,
    UnknownProviderError,
)
from app.domain_registry.service import DomainRegistryService
from app.dtos.domains import (
    DomainDetailRead,
    DomainIngestRequest,
    DomainIngestResponse,
    DomainLifecycleStatus,
    DomainListResponse,
)
from app.dtos.exclusions import ExclusionCreateRequest, ExclusionRead

router = APIRouter(prefix="/domains", tags=["domains"])


@router.post("", response_model=DomainIngestResponse)
def register_domain(
    payload: DomainIngestRequest,
    response: Response,
    service: DomainRegistryService = Depends(get_domain_registry_service),
) -> DomainIngestResponse:
    try:
        result = service.ingest_url(payload)
    except (ValueError, UnknownProviderError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    response.status_code = (
        status.HTTP_201_CREATED if result.created_domain else status.HTTP_200_OK
    )
    return result


@router.get("", response_model=DomainListResponse)
def list_domains(
    status_filter: DomainLifecycleStatus | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, min_length=1, max_length=255),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    service: DomainRegistryService = Depends(get_domain_registry_service),
) -> DomainListResponse:
    return service.list_domains(
        status=status_filter,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.get("/{public_id}", response_model=DomainDetailRead)
def get_domain(
    public_id: uuid.UUID,
    service: DomainRegistryService = Depends(get_domain_registry_service),
) -> DomainDetailRead:
    try:
        return service.get_domain(public_id)
    except DomainNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/{public_id}/exclusions",
    response_model=ExclusionRead,
    status_code=status.HTTP_201_CREATED,
)
def exclude_domain(
    public_id: uuid.UUID,
    payload: ExclusionCreateRequest,
    service: DomainRegistryService = Depends(get_domain_registry_service),
) -> ExclusionRead:
    try:
        return service.exclude_domain(public_id=public_id, payload=payload)
    except DomainNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ActiveExclusionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc