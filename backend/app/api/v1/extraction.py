import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from app.api.deps import get_entity_extraction_service, get_job_queue
from app.core.config import settings
from app.extraction.repository import (
    ExtractionTargetNotFoundError,
    MissingCrawlSnapshotError,
)
from app.extraction.schemas import EntityProfileRead
from app.extraction.service import EntityExtractionService
from app.workers.queue import JobRecord, RedisJobQueue

router = APIRouter(prefix="/extraction", tags=["extraction"])


class ExtractionEnqueueResponse(BaseModel):
    job: JobRecord
    created: bool


@router.post("/entities/{public_id}/extract", response_model=EntityProfileRead)
def extract_entity_profile(
    public_id: uuid.UUID,
    service: EntityExtractionService = Depends(get_entity_extraction_service),
) -> EntityProfileRead:
    try:
        return service.extract_for_web_entity(public_id)
    except ExtractionTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MissingCrawlSnapshotError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.post(
    "/entities/{public_id}/enqueue",
    response_model=ExtractionEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_entity_extraction(
    public_id: uuid.UUID,
    request: Request,
    queue: RedisJobQueue = Depends(get_job_queue),
) -> ExtractionEnqueueResponse:
    record, created = await queue.enqueue(
        "extraction.extract_entity",
        {"web_entity_public_id": str(public_id)},
        idempotency_key=f"extract_entity:{public_id}",
        max_attempts=settings.worker_max_job_attempts,
        correlation_id=request.headers.get("X-Request-ID"),
    )
    return ExtractionEnqueueResponse(job=record, created=created)


@router.get("/entities/{public_id}/profile", response_model=EntityProfileRead)
def get_entity_profile(
    public_id: uuid.UUID,
    service: EntityExtractionService = Depends(get_entity_extraction_service),
) -> EntityProfileRead:
    try:
        return service.get_profile(public_id)
    except ExtractionTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc