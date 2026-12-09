import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel

from app.api.deps import get_discovery_service, get_job_queue
from app.core.config import settings
from app.discovery.registry import ProviderNotRegisteredError
from app.discovery.repository import DiscoveryQueryNotFoundError
from app.discovery.scheduler import DiscoveryService
from app.discovery.schemas import (
    DiscoveryCampaignLaunchResponse,
    DiscoveryCampaignPreviewResponse,
    DiscoveryCampaignRequest,
    DiscoveryQueryBatchCreateRequest,
    DiscoveryQueryBatchCreateResponse,
    DiscoveryQueryCreateRequest,
    DiscoveryQueryCreateResponse,
    DiscoveryQueryRead,
    DiscoveryRunRead,
    DiscoveryRunTriggerRequest,
)
from app.workers.queue import JobRecord, RedisJobQueue

router = APIRouter(prefix="/discovery", tags=["discovery"])


class JobEnqueueResponse(BaseModel):
    job: JobRecord
    created: bool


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


@router.post(
    "/queries/{public_id}/enqueue",
    response_model=JobEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_discovery_query(
    public_id: uuid.UUID,
    request: Request,
    payload: DiscoveryRunTriggerRequest | None = None,
    queue: RedisJobQueue = Depends(get_job_queue),
) -> JobEnqueueResponse:
    depth = payload.depth if payload is not None else 10
    auto_enrich = payload.auto_enrich if payload is not None else False
    job_payload: dict[str, object] = {"query_public_id": str(public_id), "depth": depth}
    if auto_enrich:
        job_payload["auto_enrich"] = True
    record, created = await queue.enqueue(
        "discovery.run_query",
        job_payload,
        idempotency_key=f"discovery_query:{public_id}",
        max_attempts=settings.worker_max_job_attempts,
        correlation_id=request.headers.get("X-Request-ID"),
    )
    return JobEnqueueResponse(job=record, created=created)


@router.post(
    "/dispatch-due",
    response_model=JobEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def dispatch_due_discovery_queries(
    request: Request,
    queue: RedisJobQueue = Depends(get_job_queue),
) -> JobEnqueueResponse:
    record, created = await queue.enqueue(
        "discovery.dispatch_due",
        {"limit": 10, "depth": 10},
        idempotency_key="manual:dispatch_due",
        max_attempts=1,
        correlation_id=request.headers.get("X-Request-ID"),
    )
    return JobEnqueueResponse(job=record, created=created)


@router.post("/campaigns/preview", response_model=DiscoveryCampaignPreviewResponse)
def preview_discovery_campaign(
    payload: DiscoveryCampaignRequest,
    service: DiscoveryService = Depends(get_discovery_service),
) -> DiscoveryCampaignPreviewResponse:
    try:
        return service.preview_campaign(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.post(
    "/campaigns/launch",
    response_model=DiscoveryCampaignLaunchResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def launch_discovery_campaign(
    payload: DiscoveryCampaignRequest,
    request: Request,
    service: DiscoveryService = Depends(get_discovery_service),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> DiscoveryCampaignLaunchResponse:
    try:
        (
            queries_to_enqueue,
            total_combinations,
            queries_created,
            already_run_skipped,
            estimated_cost,
        ) = service.prepare_campaign_queries(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    job_ids: list[uuid.UUID] = []
    already_queued_skipped = 0
    for query in queries_to_enqueue:
        job_payload: dict[str, object] = {
            "query_public_id": str(query.public_id),
            "depth": payload.depth,
        }
        if payload.auto_enrich:
            job_payload["auto_enrich"] = True

        record, created = await queue.enqueue(
            "discovery.run_query",
            job_payload,
            idempotency_key=f"discovery_query:{query.public_id}",
            max_attempts=settings.worker_max_job_attempts,
            correlation_id=request.headers.get("X-Request-ID"),
        )
        if created:
            job_ids.append(record.job_id)
        else:
            already_queued_skipped += 1

    return DiscoveryCampaignLaunchResponse(
        provider_code=payload.provider_code.strip().lower(),
        total_combinations=total_combinations,
        queries_created=queries_created,
        queries_enqueued=len(job_ids),
        already_run_skipped=already_run_skipped,
        already_queued_skipped=already_queued_skipped,
        depth=payload.depth,
        auto_enrich=payload.auto_enrich,
        estimated_cost_usd=estimated_cost,
        job_ids=job_ids,
    )