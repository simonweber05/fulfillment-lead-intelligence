import uuid

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_job_queue
from app.workers.queue import JobRecord, RedisJobQueue

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/metrics")
@router.get("/metrics/summary")
async def get_queue_metrics(
    queue: RedisJobQueue = Depends(get_job_queue),
) -> dict[str, int]:
    return await queue.queue_metrics()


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