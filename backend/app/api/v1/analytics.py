from fastapi import APIRouter, Depends

from app.analytics.service import AnalyticsService
from app.api.deps import get_analytics_service
from app.dtos.analytics import AnalyticsOverviewRead

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/overview", response_model=AnalyticsOverviewRead)
def get_analytics_overview(
    service: AnalyticsService = Depends(get_analytics_service),
) -> AnalyticsOverviewRead:
    return service.get_overview()
