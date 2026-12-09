import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app.api.deps import get_discovery_service
from app.discovery.registry import ProviderNotRegisteredError
from app.discovery.repository import DiscoveryQueryNotFoundError
from app.discovery.scheduler import DiscoveryService
from app.discovery.schemas import (
    DiscoveryQueryBatchCreateRequest,
    DiscoveryQueryBatchCreateResponse,
    DiscoveryQueryCreateRequest,
    DiscoveryQueryCreateResponse,
    DiscoveryQueryRead,
    DiscoveryRunRead,
    DiscoveryRunTriggerRequest,
)

router = APIRouter(prefix="/discovery", tags=["discovery"])


@router.get("/queries", response_model=list[DiscoveryQueryRead])
def list_discovery_queries(
    category: str | None = Query(default=None),
    region: str | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    service: DiscoveryService = Depends(get_discovery_service),
) -> list[DiscoveryQueryRead]:
    return service.list_queries(
        category=category,
        region=region,
        is_active=is_active,
        limit=limit,
        offset=offset,
    )


@router.post("/queries", response_model=DiscoveryQueryCreateResponse)
def create_discovery_query(
    payload: DiscoveryQueryCreateRequest,
    response: Response,
    service: DiscoveryService = Depends(get_discovery_service),
) -> DiscoveryQueryCreateResponse:
    try:
        result = service.create_query(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    response.status_code = (
        status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
    )
    return result


@router.post(
    "/queries/generate",
    response_model=DiscoveryQueryBatchCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def generate_discovery_queries(
    payload: DiscoveryQueryBatchCreateRequest,
    service: DiscoveryService = Depends(get_discovery_service),
) -> DiscoveryQueryBatchCreateResponse:
    try:
        return service.generate_queries(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.post("/queries/{public_id}/run", response_model=DiscoveryRunRead)
async def run_discovery_query(
    public_id: uuid.UUID,
    payload: DiscoveryRunTriggerRequest | None = None,
    service: DiscoveryService = Depends(get_discovery_service),
) -> DiscoveryRunRead:
    depth = payload.depth if payload is not None else 10
    try:
        return await service.run_query(public_id, depth=depth)
    except DiscoveryQueryNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProviderNotRegisteredError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc