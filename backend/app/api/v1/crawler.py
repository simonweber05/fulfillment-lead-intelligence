import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from app.api.deps import get_job_queue, get_website_crawler_service
from app.core.config import settings
from app.crawler.repository import WebEntityNotFoundError
from app.crawler.schemas import CrawlRunRead, CrawlTriggerRequest
from app.crawler.service import WebsiteCrawlerService
from app.workers.queue import JobRecord, RedisJobQueue

router = APIRouter(prefix="/crawler", tags=["crawler"])


class CrawlEnqueueResponse(BaseModel):
    job: JobRecord
    created: bool


@router.post("/entities/{public_id}/crawl", response_model=CrawlRunRead)
async def crawl_web_entity_now(
    public_id: uuid.UUID,
    payload: CrawlTriggerRequest | None = None,
    service: WebsiteCrawlerService = Depends(get_website_crawler_service),
) -> CrawlRunRead:
    max_subpages = payload.max_subpages if payload is not None else 3
    try:
        return await service.crawl_web_entity(public_id, max_subpages=max_subpages)
    except WebEntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/entities/{public_id}/enqueue",
    response_model=CrawlEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_web_entity_crawl(
    public_id: uuid.UUID,
    request: Request,
    payload: CrawlTriggerRequest | None = None,
    queue: RedisJobQueue = Depends(get_job_queue),
) -> CrawlEnqueueResponse:
    max_subpages = payload.max_subpages if payload is not None else 3
    record, created = await queue.enqueue(
        "crawler.crawl_entity",
        {"web_entity_public_id": str(public_id), "max_subpages": max_subpages},
        idempotency_key=f"crawl_entity:{public_id}",
        max_attempts=settings.worker_max_job_attempts,
        correlation_id=request.headers.get("X-Request-ID"),
    )
    return CrawlEnqueueResponse(job=record, created=created)