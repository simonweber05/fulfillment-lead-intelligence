from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
import uuid

from sqlalchemy.orm import Session

from app.crawler.safe_client import SafeHttpClient
from app.crawler.service import WebsiteCrawlerService
from app.discovery.registry import DiscoveryProviderRegistry
from app.discovery.repository import DiscoveryRepository
from app.discovery.scheduler import DiscoveryService
from app.extraction.service import EntityExtractionService
from app.scoring.service import LeadScoringService
from app.workers.queue import JobMessage, RedisJobQueue


class RetryableJobError(Exception):
    """Signalisiert einen temporären Fehler, der über die Queue wiederholt werden soll."""


@dataclass
class JobExecutionContext:
    session_factory: Callable[[], Session]
    provider_registry: DiscoveryProviderRegistry
    queue: RedisJobQueue
    max_job_attempts: int = 3
    http_client: SafeHttpClient | None = None


async def execute_job(job: JobMessage, ctx: JobExecutionContext) -> dict[str, Any]:
    if job.job_type == "discovery.run_query":
        raw_query_id = job.payload.get("query_public_id")
        if not raw_query_id:
            raise ValueError("Job-Payload fehlt 'query_public_id'.")
        query_public_id = uuid.UUID(str(raw_query_id))
        depth = int(job.payload.get("depth", 10))

        with ctx.session_factory() as db:
            service = DiscoveryService(db=db, provider_registry=ctx.provider_registry)
            run = await service.run_query(query_public_id, depth=depth)

        if run.status == "failed":
            details = run.error_details or {}
            message = str(details.get("message", "Discovery-Lauf fehlgeschlagen"))
            if details.get("retryable"):
                raise RetryableJobError(message)
            raise RuntimeError(message)

        return {
            "run_public_id": str(run.public_id),
            "status": run.status,
            "unique_domains_found": run.unique_domains_found,
            "new_domains_created": run.new_domains_created,
        }

    if job.job_type == "discovery.dispatch_due":
        limit = int(job.payload.get("limit", 10))
        depth = int(job.payload.get("depth", 10))

        with ctx.session_factory() as db:
            repo = DiscoveryRepository(db)
            claimed = repo.claim_due_queries(limit=limit)
            claimed_ids = [q.public_id for q in claimed]
            db.commit()

        enqueued_job_ids: list[str] = []
        for q_id in claimed_ids:
            record, created = await ctx.queue.enqueue(
                "discovery.run_query",
                {"query_public_id": str(q_id), "depth": depth},
                idempotency_key=f"discovery_query:{q_id}",
                max_attempts=ctx.max_job_attempts,
                correlation_id=job.correlation_id,
            )
            if created:
                enqueued_job_ids.append(str(record.job_id))

        return {
            "claimed_queries": len(claimed_ids),
            "enqueued_jobs": len(enqueued_job_ids),
            "job_ids": enqueued_job_ids,
        }

    if job.job_type == "crawler.crawl_entity":
        raw_entity_id = job.payload.get("web_entity_public_id")
        if not raw_entity_id:
            raise ValueError("Job-Payload fehlt 'web_entity_public_id'.")
        entity_public_id = uuid.UUID(str(raw_entity_id))
        max_subpages = int(job.payload.get("max_subpages", 3))

        with ctx.session_factory() as db:
            crawler = WebsiteCrawlerService(db=db, http_client=ctx.http_client)
            crawl_run = await crawler.crawl_web_entity(
                entity_public_id,
                max_subpages=max_subpages,
            )

        if crawl_run.status == "failed" and crawl_run.error_code in ("timeout", "network_error"):
            raise RetryableJobError(crawl_run.error_message or "Temporärer Netzwerkfehler")

        return {
            "crawl_run_public_id": str(crawl_run.public_id),
            "status": crawl_run.status,
            "pages_fetched": crawl_run.pages_fetched,
        }

    if job.job_type == "extraction.extract_entity":
        raw_entity_id = job.payload.get("web_entity_public_id")
        if not raw_entity_id:
            raise ValueError("Job-Payload fehlt 'web_entity_public_id'.")
        entity_public_id = uuid.UUID(str(raw_entity_id))

        with ctx.session_factory() as db:
            extractor = EntityExtractionService(db=db)
            profile = extractor.extract_for_web_entity(entity_public_id)

        return {
            "profile_public_id": str(profile.public_id),
            "is_ecommerce_shop": profile.is_ecommerce_shop,
            "detected_platform": profile.detected_platform,
            "evidence_count": len(profile.evidences),
        }

    if job.job_type == "scoring.score_entity":
        raw_entity_id = job.payload.get("web_entity_public_id")
        if not raw_entity_id:
            raise ValueError("Job-Payload fehlt 'web_entity_public_id'.")
        entity_public_id = uuid.UUID(str(raw_entity_id))

        with ctx.session_factory() as db:
            scorer = LeadScoringService(db=db)
            score = scorer.score_web_entity(entity_public_id)

        return {
            "score_public_id": str(score.public_id),
            "total_score": str(score.total_score),
            "tier": score.tier,
            "is_qualified_lead": score.is_qualified_lead,
        }

    raise ValueError(f"Unbekannter Job-Typ: {job.job_type}")