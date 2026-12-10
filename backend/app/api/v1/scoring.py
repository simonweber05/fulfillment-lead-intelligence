from typing import Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel

from app.api.deps import (
    get_icp_profile_service,
    get_job_queue,
    get_lead_scoring_service,
    get_pricing_config_service,
)
from app.core.config import settings
from app.scoring.icp_profile import (
    IcpProfileConflictError,
    IcpProfileCreate,
    IcpProfileNotFoundError,
    IcpProfileRead,
    IcpProfileService,
    IcpProfileUpdate,
)
from app.scoring.repository import (
    MissingEntityProfileError,
    ScoringTargetNotFoundError,
)
from app.scoring.revenue import (
    PricingConfigRead,
    PricingConfigService,
    PricingConfigUpdate,
)
from app.scoring.schemas import (
    LeadListResponse,
    LeadQualificationResponse,
    LeadQualificationUpdate,
    LeadScoreRead,
    LeadTier,
    LeadTypeLiteral,
    SalesStatusLiteral,
)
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
    search: str | None = Query(default=None, max_length=120),
    delimiter: Literal[",", ";"] = Query(default=","),
    limit: int = Query(default=500, ge=1, le=5000),
    service: LeadScoringService = Depends(get_lead_scoring_service),
) -> Response:
    csv_content = service.export_leads_csv(
        tier=tier,
        qualified_only=qualified_only,
        platform=platform,
        search=search,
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
    lead_type: LeadTypeLiteral | None = Query(default=None),
    sales_status: SalesStatusLiteral | None = Query(default=None),
    monthly_order_range: Literal[
        "under_500", "500_1500", "1500_4000", "4000_plus", "unknown"
    ]
    | None = Query(default=None),
    sku_filter: Literal["ideal_20_500", "under_20", "over_500", "unknown"] | None = Query(
        default=None
    ),
    min_monthly_revenue_eur: float | None = Query(default=None, ge=0.0),
    search: str | None = Query(default=None, max_length=120),
    sort_by: Literal[
        "score_desc",
        "score_asc",
        "revenue_desc",
        "revenue_asc",
        "orders_desc",
        "orders_asc",
        "skus_desc",
        "skus_asc",
        "name_asc",
        "scored_desc",
    ] = Query(default="score_desc"),
    limit: int = Query(default=50, ge=0, le=10000),
    offset: int = Query(default=0, ge=0),
    service: LeadScoringService = Depends(get_lead_scoring_service),
) -> LeadListResponse:
    return service.list_leads(
        tier=tier,
        qualified_only=qualified_only,
        platform=platform,
        promoted_to_tier_a_only=promoted_to_tier_a_only,
        lead_type=lead_type,
        sales_status=sales_status,
        monthly_order_range=monthly_order_range,
        sku_filter=sku_filter,
        min_monthly_revenue_eur=min_monthly_revenue_eur,
        search=search,
        sort_by=sort_by,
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


@router.patch(
    "/entities/{public_id}/qualification",
    response_model=LeadQualificationResponse,
)
def update_entity_qualification(
    public_id: uuid.UUID,
    payload: LeadQualificationUpdate,
    service: LeadScoringService = Depends(get_lead_scoring_service),
) -> LeadQualificationResponse:
    try:
        return service.update_lead_qualification(public_id, payload)
    except ScoringTargetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MissingEntityProfileError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.post("/rescore-all")
def rescore_all_leads(
    limit: int | None = Query(default=None, ge=1, le=50000),
    service: LeadScoringService = Depends(get_lead_scoring_service),
) -> dict[str, object]:
    return service.rescore_all_leads(limit=limit)


@router.get("/pricing-config", response_model=PricingConfigRead)
def get_pricing_config(
    service: PricingConfigService = Depends(get_pricing_config_service),
) -> PricingConfigRead:
    return service.get_active_config()


@router.put("/pricing-config", response_model=PricingConfigRead)
def update_pricing_config(
    payload: PricingConfigUpdate,
    service: PricingConfigService = Depends(get_pricing_config_service),
) -> PricingConfigRead:
    return service.update_active_config(payload)


@router.get("/icp-profiles", response_model=list[IcpProfileRead])
def list_icp_profiles(
    service: IcpProfileService = Depends(get_icp_profile_service),
) -> list[IcpProfileRead]:
    return service.list_profiles()


@router.get("/icp-profiles/active", response_model=IcpProfileRead)
def get_active_icp_profile(
    service: IcpProfileService = Depends(get_icp_profile_service),
) -> IcpProfileRead:
    return service.get_active_profile()


@router.get("/icp-profiles/{profile_key}", response_model=IcpProfileRead)
def get_icp_profile(
    profile_key: str,
    service: IcpProfileService = Depends(get_icp_profile_service),
) -> IcpProfileRead:
    try:
        return service.get_profile_by_key(profile_key)
    except IcpProfileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/icp-profiles",
    response_model=IcpProfileRead,
    status_code=status.HTTP_201_CREATED,
)
def create_icp_profile(
    payload: IcpProfileCreate,
    service: IcpProfileService = Depends(get_icp_profile_service),
) -> IcpProfileRead:
    try:
        return service.create_profile(payload)
    except IcpProfileConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.put("/icp-profiles/{profile_key}", response_model=IcpProfileRead)
def update_icp_profile(
    profile_key: str,
    payload: IcpProfileUpdate,
    service: IcpProfileService = Depends(get_icp_profile_service),
) -> IcpProfileRead:
    try:
        return service.update_profile(profile_key, payload)
    except IcpProfileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/icp-profiles/{profile_key}/activate", response_model=IcpProfileRead)
def activate_icp_profile(
    profile_key: str,
    service: IcpProfileService = Depends(get_icp_profile_service),
) -> IcpProfileRead:
    try:
        return service.activate_profile(profile_key)
    except IcpProfileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
