from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
import uuid

from sqlalchemy.orm import Session

from app.auth.service import get_active_dataforseo_credentials_from_db
from app.core.config import settings
from app.crawler.safe_client import SafeHttpClient
from app.crawler.service import WebsiteCrawlerService
from app.discovery.base import DiscoveryProviderError
from app.discovery.providers import DataForSEOAdapter
from app.discovery.registry import DiscoveryProviderRegistry
from app.discovery.repository import DiscoveryRepository
from app.discovery.scheduler import DiscoveryService
from app.extraction.service import EntityExtractionService
from app.pipeline.service import LeadPipelineService
from app.saas.agency_service import AgencyManagementService
from app.saas.cache_service import OnDemandCacheService
from app.saas.crawler_enrichment import GlobalShopCrawlerEnricher
from app.saas.credit_service import CreditLedgerService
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
        auto_enrich = bool(job.payload.get("auto_enrich", False))

        with ctx.session_factory() as db:
            db_login, db_password = get_active_dataforseo_credentials_from_db(db)
            effective_registry = ctx.provider_registry
            if db_login and db_password:
                effective_registry = DiscoveryProviderRegistry()
                for code, adapter in ctx.provider_registry._providers.items():  # noqa: SLF001
                    effective_registry.register(adapter)
                effective_registry.register(
                    DataForSEOAdapter(
                        login=db_login,
                        password=db_password,
                        base_url=settings.dataforseo_base_url,
                        timeout_seconds=settings.dataforseo_timeout_seconds,
                        max_retries=settings.dataforseo_max_retries,
                    )
                )
            service = DiscoveryService(db=db, provider_registry=effective_registry)
            run = await service.run_query(query_public_id, depth=depth)

        if run.status == "failed":
            details = run.error_details or {}
            message = str(details.get("message", "Discovery-Lauf fehlgeschlagen"))
            if details.get("retryable"):
                raise RetryableJobError(message)
            raise RuntimeError(message)

        summary: dict[str, Any] = {
            "run_public_id": str(run.public_id),
            "status": run.status,
            "unique_domains_found": run.unique_domains_found,
            "new_domains_created": run.new_domains_created,
        }

        if auto_enrich:
            with ctx.session_factory() as db:
                pipeline = LeadPipelineService(db=db)
                entity_ids = pipeline.find_unanalyzed_entity_ids_for_discovery_run(run.public_id)

            enqueued_enrich_job_ids: list[str] = []
            for entity_id in entity_ids:
                record, created = await ctx.queue.enqueue(
                    "pipeline.enrich_entity",
                    {"web_entity_public_id": str(entity_id), "max_subpages": 3},
                    idempotency_key=f"enrich_entity:{entity_id}",
                    max_attempts=ctx.max_job_attempts,
                    correlation_id=job.correlation_id,
                )
                if created:
                    enqueued_enrich_job_ids.append(str(record.job_id))

            summary["enqueued_enrich_jobs"] = len(enqueued_enrich_job_ids)
            summary["enrich_job_ids"] = enqueued_enrich_job_ids

        return summary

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

    if job.job_type == "pipeline.enrich_entity":
        raw_entity_id = job.payload.get("web_entity_public_id")
        if not raw_entity_id:
            raise ValueError("Job-Payload fehlt 'web_entity_public_id'.")
        entity_public_id = uuid.UUID(str(raw_entity_id))
        max_subpages = int(job.payload.get("max_subpages", 3))

        with ctx.session_factory() as db:
            pipeline = LeadPipelineService(db=db, http_client=ctx.http_client)
            result = await pipeline.enrich_web_entity(
                entity_public_id,
                max_subpages=max_subpages,
            )

        return {
            "web_entity_public_id": str(result.web_entity_public_id),
            "status": result.status,
            "crawl_status": result.crawl_status,
            "pages_fetched": result.pages_fetched,
            "is_ecommerce_shop": result.is_ecommerce_shop,
            "detected_platform": result.detected_platform,
            "total_score": str(result.total_score) if result.total_score is not None else None,
            "tier": result.tier,
            "is_qualified_lead": result.is_qualified_lead,
        }

    if job.job_type == "saas.discover_niche":
        raw_tid = job.payload.get("tenant_id")
        raw_uid = job.payload.get("user_id")
        query_text = str(job.payload.get("query_text") or "").strip()
        country_code = str(job.payload.get("country_code") or "DE")
        language_code = str(job.payload.get("language_code") or "de")
        provider_code = str(job.payload.get("provider_code") or "dataforseo").lower()
        depth = int(job.payload.get("depth", 20))
        auto_enrich = bool(job.payload.get("auto_enrich", True))
        if not raw_tid or not query_text:
            raise ValueError("Job-Payload für saas.discover_niche unvollständig.")

        provider = (
            ctx.provider_registry.get("mock")
            if provider_code == "mock"
            else None
        )
        try:
            with ctx.session_factory() as db:
                cache_svc = OnDemandCacheService(
                    db=db,
                    serp_provider=provider,
                    http_client=ctx.http_client,
                    job_queue=ctx.queue,
                )
                res = await cache_svc.discover_niche_shops(
                    tenant_id=uuid.UUID(str(raw_tid)),
                    user_id=uuid.UUID(str(raw_uid)) if raw_uid else None,
                    query_text=query_text,
                    country_code=country_code,
                    language_code=language_code,
                    depth=min(depth, 50),
                    allow_live_discovery=True,
                    enqueue_crawler_enrichment=auto_enrich,
                )
        except DiscoveryProviderError as exc:
            if exc.retryable:
                raise RetryableJobError(str(exc)) from exc
            raise

        return {
            "query_text": res.query_text,
            "cache_status": res.cache_status,
            "shops_found": len(res.shops),
            "enqueued_crawler_jobs": res.enqueued_crawler_jobs,
        }

    if job.job_type == "saas.refresh_shop_crawler":
        raw_shop_id = job.payload.get("shop_id")
        if not raw_shop_id:
            raise ValueError("Job-Payload fehlt 'shop_id'.")
        shop_id = uuid.UUID(str(raw_shop_id))
        max_subpages = int(job.payload.get("max_subpages", 3))

        with ctx.session_factory() as db:
            enricher = GlobalShopCrawlerEnricher(db=db, http_client=ctx.http_client)
            summary = await enricher.enrich_shop(shop_id, max_subpages=max_subpages)

        return {
            "shop_id": str(summary.shop_id),
            "domain": summary.domain,
            "crawl_status": summary.crawl_status,
            "pages_fetched": summary.pages_fetched,
            "is_ecommerce_shop": summary.is_ecommerce_shop,
            "shop_system": summary.shop_system,
            "contacts_upserted": summary.contacts_upserted,
        }

    if job.job_type == "saas.enrich_shop_traffic":
        raw_ids = job.payload.get("shop_ids") or []
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ValueError("Job-Payload fehlt 'shop_ids'.")
        shop_ids = [uuid.UUID(str(sid)) for sid in raw_ids]

        try:
            with ctx.session_factory() as db:
                credit_svc = CreditLedgerService(db=db)
                updated = await credit_svc.enrich_shops_traffic(shop_ids)
        except DiscoveryProviderError as exc:
            if exc.retryable:
                raise RetryableJobError(str(exc)) from exc
            raise

        return {
            "requested_shops": len(shop_ids),
            "updated_shops": updated,
        }

    if job.job_type == "saas.deliver_webhook":
        raw_tid = job.payload.get("tenant_id")
        raw_wid = job.payload.get("webhook_id")
        event_type = str(job.payload.get("event_type") or "")
        event_data = job.payload.get("data")
        if not raw_tid or not raw_wid or not event_type:
            raise ValueError("Webhook-Job-Payload unvollständig.")

        try:
            with ctx.session_factory() as db:
                agency_svc = AgencyManagementService(db=db)
                delivered = await agency_svc.deliver_webhook(
                    tenant_id=uuid.UUID(str(raw_tid)),
                    webhook_id=uuid.UUID(str(raw_wid)),
                    event_type=event_type,
                    event_data=event_data if isinstance(event_data, dict) else {},
                )
        except RuntimeError as exc:
            raise RetryableJobError(str(exc)) from exc

        return {"delivered": delivered, "event_type": event_type}

    raise ValueError(f"Unbekannter Job-Typ: {job.job_type}")