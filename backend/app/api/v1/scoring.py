from typing import Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel

from app.api.deps import get_job_queue, get_lead_scoring_service
from app.core.config import settings
from app.scoring.repository import (
    MissingEntityProfileError,
    ScoringTargetNotFoundError,
)
from app.scoring.schemas import LeadListResponse, LeadScoreRead, LeadTier
from app.scoring.service import LeadScoringService
from app.workers.queue import JobRecord, RedisJobQueue

router = APIRouter(prefix="/scoring", tags=["scoring"])


class ScoringEnqueueResponse(BaseModel):
    job: JobRecord
    created: bool


@router.get("/leads/export")
def export_scored_leads_csv(
    tier: LeadTier | None = Query(default=None),
    qualified_only: bool = Query(default=True),
    platform: str | None = Query(default=None, min_length=1, max_length=64),
    delimiter: Literal[",", ";"] = Query(default=","),
    limit: int = Query(default=500, ge=1, le=5000),
    service: LeadScoringService = Depends(get_lead_scoring_service),
) -> Response:
    csv_content = service.export_leads_csv(
        tier=tier,
        qualified_only=qualified_only,
        platform=platform,
        delimiter=delimiter,
        limit=limit,
    )
    return Response(
        content=csv_content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="qualified_leads.csv"'},
    )


@router.get("/leads", response_model=LeadListResponse)
def list_scored_leads(
    tier: LeadTier | None = Query(default=None),
    qualified_only: bool = Query(default=False),
    platform: str | None = Query(default=None, min_length=1, max_length=64),
    promoted_to_tier_a_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    service: LeadScoringService = Depends(get_lead_scoring_service),
) -> LeadListResponse:
    return service.list_leads(
        tier=tier,
        qualified_only=qualified_only,
        platform=platform,
        promoted_to_tier_a_only=promoted_to_tier_a_only,
        limit=limit,
        offset=offset,
    )


@router.post("/entities/{public_id}/score", response_model=LeadScoreRead)
def score_entity(
    public_id: uuid.UUID,
    service: LeadScoringService = Depends(get_lead_scoring_service),
) -> LeadScoreRead:
    try:
        return service.score_web_entity(public_id)
    except ScoringTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MissingEntityProfileError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.post(
    "/entities/{public_id}/enqueue",
    response_model=ScoringEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_entity_scoring(
    public_id: uuid.UUID,
    request: Request,
    queue: RedisJobQueue = Depends(get_job_queue),
) -> ScoringEnqueueResponse:
    record, created = await queue.enqueue(
        "scoring.score_entity",
        {"web_entity_public_id": str(public_id)},
        idempotency_key=f"score_entity:{public_id}",
        max_attempts=settings.worker_max_job_attempts,
        correlation_id=request.headers.get("X-Request-ID"),
    )
    return ScoringEnqueueResponse(job=record, created=created)


@router.get("/entities/{public_id}/score", response_model=LeadScoreRead)
def get_entity_score(
    public_id: uuid.UUID,
    service: LeadScoringService = Depends(get_lead_scoring_service),
) -> LeadScoreRead:
    try:
        return service.get_score(public_id)
    except ScoringTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
