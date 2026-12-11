import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.api.deps import get_job_queue, get_lead_pipeline_service
from app.core.config import settings
from app.dtos.pipeline import (
    BatchEnqueueResponse,
    EnrichTriggerRequest,
    EntityEnrichmentResult,
    PipelineEnqueueResponse,
    PipelineWorkflowStatusRead,
)
from app.pipeline.service import LeadPipelineService, PipelineTargetNotFoundError
from app.workers.queue import RedisJobQueue

router = APIRouter(prefix="/pipeline", tags=["pipeline"])


@router.get("/status", response_model=PipelineWorkflowStatusRead)
async def get_pipeline_workflow_status(
    queue: RedisJobQueue = Depends(get_job_queue),
    service: LeadPipelineService = Depends(get_lead_pipeline_service),
) -> PipelineWorkflowStatusRead:
    metrics = await queue.queue_metrics()
    return service.get_workflow_status(queue_metrics=metrics)


@router.post(
    "/batch/enqueue-unanalyzed",
    response_model=BatchEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_unanalyzed_batch(
    request: Request,
    limit: int = Query(default=25, ge=1, le=500),
    max_subpages: int = Query(default=3, ge=0, le=8),
    service: LeadPipelineService = Depends(get_lead_pipeline_service),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> BatchEnqueueResponse:
    entity_ids = service.find_unanalyzed_entity_ids(limit=limit)
    enqueued_count = 0
    already_queued_count = 0
    job_ids: list[uuid.UUID] = []

    for entity_id in entity_ids:
        record, created = await queue.enqueue(
            "pipeline.enrich_entity",
            {"web_entity_public_id": str(entity_id), "max_subpages": max_subpages},
            idempotency_key=f"enrich_entity:{entity_id}",
            max_attempts=settings.worker_max_job_attempts,
            correlation_id=request.headers.get("X-Request-ID"),
        )
        if created:
            enqueued_count += 1
            job_ids.append(record.job_id)
        else:
            already_queued_count += 1

    return BatchEnqueueResponse(
        enqueued_count=enqueued_count,
        already_queued_count=already_queued_count,
        job_ids=job_ids,
    )


@router.post(
    "/batch/enqueue-stale",
    response_model=BatchEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_stale_batch(
    request: Request,
    older_than_hours: int = Query(default=168, ge=0, le=8760),
    limit: int = Query(default=25, ge=1, le=500),
    max_subpages: int = Query(default=3, ge=0, le=8),
    service: LeadPipelineService = Depends(get_lead_pipeline_service),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> BatchEnqueueResponse:
    entity_ids = service.find_stale_entity_ids(
        older_than_hours=older_than_hours,
        limit=limit,
    )
    enqueued_count = 0
    already_queued_count = 0
    job_ids: list[uuid.UUID] = []

    for entity_id in entity_ids:
        record, created = await queue.enqueue(
            "pipeline.enrich_entity",
            {"web_entity_public_id": str(entity_id), "max_subpages": max_subpages},
            idempotency_key=f"enrich_entity:{entity_id}",
            max_attempts=settings.worker_max_job_attempts,
            correlation_id=request.headers.get("X-Request-ID"),
        )
        if created:
            enqueued_count += 1
            job_ids.append(record.job_id)
        else:
            already_queued_count += 1

    return BatchEnqueueResponse(
        enqueued_count=enqueued_count,
        already_queued_count=already_queued_count,
        job_ids=job_ids,
    )


@router.post("/entities/{public_id}/enrich", response_model=EntityEnrichmentResult)
async def enrich_entity_now(
    public_id: uuid.UUID,
    max_subpages: int | None = Query(default=None, ge=0, le=8),
    payload: EnrichTriggerRequest | None = None,
    service: LeadPipelineService = Depends(get_lead_pipeline_service),
) -> EntityEnrichmentResult:
    effective_max_subpages = (
        max_subpages
        if max_subpages is not None
        else (payload.max_subpages if payload is not None else 3)
    )
    try:
        return await service.enrich_web_entity(
            public_id,
            max_subpages=effective_max_subpages,
        )
    except PipelineTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/entities/{public_id}/enqueue",
    response_model=PipelineEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_entity_enrichment(
    public_id: uuid.UUID,
    request: Request,
    max_subpages: int | None = Query(default=None, ge=0, le=8),
    payload: EnrichTriggerRequest | None = None,
    queue: RedisJobQueue = Depends(get_job_queue),
) -> PipelineEnqueueResponse:
    effective_max_subpages = (
        max_subpages
        if max_subpages is not None
        else (payload.max_subpages if payload is not None else 3)
    )
    record, created = await queue.enqueue(
        "pipeline.enrich_entity",
        {"web_entity_public_id": str(public_id), "max_subpages": effective_max_subpages},
        idempotency_key=f"enrich_entity:{public_id}",
        max_attempts=settings.worker_max_job_attempts,
        correlation_id=request.headers.get("X-Request-ID"),
    )
    return PipelineEnqueueResponse(job=record, created=created)
