import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_job_queue, get_lead_pipeline_service
from app.auth.service import (
    get_active_dataforseo_credentials_from_db,
    get_active_hubspot_token_from_db,
)
from app.core.config import settings
from app.db.models.crawler_models import CrawlRun
from app.db.models.intelligence_models import EntityProfile, LeadScore
from app.db.models.registry_models import Domain, WebEntity
from app.db.session import get_db
from app.pipeline.schemas import (
    BatchEnqueueResponse,
    EnrichTriggerRequest,
    EntityEnrichmentResult,
    PipelineEnqueueResponse,
)
from app.pipeline.service import LeadPipelineService, PipelineTargetNotFoundError
from app.workers.queue import RedisJobQueue

router = APIRouter(prefix="/pipeline", tags=["pipeline"])


class PipelineWorkflowStatusRead(BaseModel):
    domains_discovered: int
    entities_total: int
    entities_unanalyzed: int
    entities_crawled: int
    entities_profiled: int
    entities_unscored: int
    leads_scored: int
    qualified_leads: int
    queue_pending: int
    queue_pending_discovery: int
    queue_processing: int
    dataforseo_connected: bool
    hubspot_connected: bool


@router.get("/status", response_model=PipelineWorkflowStatusRead)
async def get_pipeline_workflow_status(
    db: Session = Depends(get_db),
    queue: RedisJobQueue = Depends(get_job_queue),
    service: LeadPipelineService = Depends(get_lead_pipeline_service),
) -> PipelineWorkflowStatusRead:
    domains_discovered = int(db.execute(select(func.count(Domain.id))).scalar_one())
    entities_total = int(db.execute(select(func.count(WebEntity.id))).scalar_one())
    entities_crawled = int(
        db.execute(select(func.count(func.distinct(CrawlRun.web_entity_id)))).scalar_one()
    )
    entities_profiled = int(db.execute(select(func.count(EntityProfile.id))).scalar_one())
    leads_scored = int(db.execute(select(func.count(LeadScore.id))).scalar_one())
    qualified_leads = int(
        db.execute(
            select(func.count(LeadScore.id)).where(LeadScore.is_qualified_lead.is_(True))
        ).scalar_one()
    )
    entities_unanalyzed = len(service.find_unanalyzed_entity_ids(limit=10000))
    entities_unscored = max(0, entities_profiled - leads_scored)

    db_dfs_login, db_dfs_pw = get_active_dataforseo_credentials_from_db(db)
    dataforseo_connected = bool(
        (db_dfs_login and db_dfs_pw)
        or (settings.dataforseo_login and settings.dataforseo_password)
    )
    hubspot_connected = bool(
        get_active_hubspot_token_from_db(db) or settings.hubspot_access_token
    )

    metrics = await queue.queue_metrics()
    return PipelineWorkflowStatusRead(
        domains_discovered=domains_discovered,
        entities_total=entities_total,
        entities_unanalyzed=entities_unanalyzed,
        entities_crawled=entities_crawled,
        entities_profiled=entities_profiled,
        entities_unscored=entities_unscored,
        leads_scored=leads_scored,
        qualified_leads=qualified_leads,
        queue_pending=int(metrics.get("pending", 0)),
        queue_pending_discovery=int(metrics.get("pending_discovery", 0)),
        queue_processing=int(metrics.get("processing", 0)),
        dataforseo_connected=dataforseo_connected,
        hubspot_connected=hubspot_connected,
    )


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
