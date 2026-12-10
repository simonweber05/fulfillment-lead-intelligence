import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_job_queue
from app.db.models.discovery_models import DiscoveryQuery
from app.db.models.registry_models import DiscoveryProvider
from app.db.session import get_db
from app.workers.queue import JobRecord, RedisJobQueue

router = APIRouter(prefix="/jobs", tags=["jobs"])

DISCOVERY_JOB_TYPES: set[str] = {"discovery.run_query", "discovery.dispatch_due"}


class CancelJobsResponse(BaseModel):
    cancelled_count: int
    cancelled_from_pending: int
    cancelled_from_delayed: int
    cleared_processing: int = 0
    cancelled_job_ids: list[str] = Field(default_factory=list)
    provider_filter: str | None = None


@router.get("/metrics")
@router.get("/metrics/summary")
async def get_queue_metrics(
    queue: RedisJobQueue = Depends(get_job_queue),
) -> dict[str, int]:
    return await queue.queue_metrics()


@router.post("/cancel-all", response_model=CancelJobsResponse)
async def cancel_all_queued_jobs(
    clear_processing: bool = Query(default=True),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> CancelJobsResponse:
    result = await queue.cancel_all_queued(
        clear_processing=clear_processing,
        reason="Pipeline manuell gestoppt",
    )
    return CancelJobsResponse(**result, provider_filter=None)


@router.post("/cancel-discovery", response_model=CancelJobsResponse)
async def cancel_queued_discovery_jobs(
    provider_code: str | None = Query(
        default="dataforseo",
        description=(
            "Filter nach Discovery-Provider (Standard: 'dataforseo'). "
            "Leer lassen oder '*' für alle wartenden Discovery-Jobs."
        ),
    ),
    db: Session = Depends(get_db),
    queue: RedisJobQueue = Depends(get_job_queue),
) -> CancelJobsResponse:
    normalized_provider = (provider_code or "").strip().lower()
    if normalized_provider and normalized_provider != "*":
        query_uuids = list(
            db.execute(
                select(DiscoveryQuery.public_id)
                .join(DiscoveryProvider, DiscoveryProvider.id == DiscoveryQuery.provider_id)
                .where(DiscoveryProvider.code == normalized_provider)
            )
            .scalars()
            .all()
        )
        query_id_set = {str(qid) for qid in query_uuids}
        result = await queue.cancel_queued_jobs(
            job_types={"discovery.run_query"},
            query_public_ids=query_id_set,
            reason=f"Manuell abgebrochen (Provider: {normalized_provider})",
        )
        return CancelJobsResponse(**result, provider_filter=normalized_provider)

    result = await queue.cancel_queued_jobs(
        job_types=DISCOVERY_JOB_TYPES,
        reason="Manuell abgebrochen (alle Discovery-Jobs)",
    )
    return CancelJobsResponse(**result, provider_filter=None)


@router.post("/{job_id}/cancel", response_model=CancelJobsResponse)
async def cancel_single_queued_job(
    job_id: uuid.UUID,
    queue: RedisJobQueue = Depends(get_job_queue),
) -> CancelJobsResponse:
    record = await queue.get_job(job_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job {job_id} nicht gefunden.",
        )
    result = await queue.cancel_queued_jobs(
        job_ids={str(job_id)},
        reason="Manuell abgebrochen",
    )
    return CancelJobsResponse(**result, provider_filter=None)


@router.get("/{job_id}", response_model=JobRecord)
async def get_job_status(
    job_id: uuid.UUID,
    queue: RedisJobQueue = Depends(get_job_queue),
) -> JobRecord:
    record = await queue.get_job(job_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job {job_id} nicht gefunden.",
        )
    return record
