from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
import uuid

from sqlalchemy.orm import Session

from app.db.models.discovery_models import DiscoveryQuery, DiscoveryRun
from app.discovery.base import DiscoveryProviderError, DiscoveryRequest
from app.discovery.query_engine import (
    compute_query_hash,
    compute_query_kpis,
    estimate_dataforseo_cost_usd,
    generate_campaign_specs,
    generate_query_combinations,
    normalize_query_text,
)
from app.discovery.registry import DiscoveryProviderRegistry
from app.discovery.repository import DiscoveryRepository
from app.discovery.schemas import (
    DiscoveryCampaignPreviewResponse,
    DiscoveryCampaignRequest,
    DiscoveryQueryBatchCreateRequest,
    DiscoveryQueryBatchCreateResponse,
    DiscoveryQueryCreateRequest,
    DiscoveryQueryCreateResponse,
    DiscoveryQueryKPIRead,
    DiscoveryQueryRead,
    DiscoveryRunRead,
)
from app.domain_registry.normalizer import normalize_url
from app.domain_registry.repository import DomainRegistryRepository

logger = logging.getLogger("fli.discovery")


class DiscoveryService:
    def __init__(
        self,
        db: Session,
        provider_registry: DiscoveryProviderRegistry,
    ) -> None:
        self._db = db
        self._providers = provider_registry
        self._repo = DiscoveryRepository(db)
        self._domain_repo = DomainRegistryRepository(db)

    def _to_query_read(self, query: DiscoveryQuery, provider_code: str) -> DiscoveryQueryRead:
        kpis = compute_query_kpis(
            total_cost=query.total_cost,
            total_results=query.total_results,
            total_domains=query.total_domains,
            total_new_domains=query.total_new_domains,
            total_shops=query.total_shops,
            total_qualified_leads=query.total_qualified_leads,
        )
        return DiscoveryQueryRead(
            public_id=query.public_id,
            provider_code=provider_code,
            query_text=query.query_text,
            query_hash=query.query_hash,
            category=query.category,
            region=query.region,
            country_code=query.country_code,
            language_code=query.language_code,
            search_engine=query.search_engine,
            is_active=query.is_active,
            priority=query.priority,
            last_run_at=query.last_run_at,
            next_run_at=query.next_run_at,
            total_runs=query.total_runs,
            total_results=query.total_results,
            total_domains=query.total_domains,
            total_new_domains=query.total_new_domains,
            total_shops=query.total_shops,
            total_qualified_leads=query.total_qualified_leads,
            total_cost=query.total_cost,
            cost_currency=query.cost_currency,
            kpis=DiscoveryQueryKPIRead(
                cost_per_discovered_domain=kpis.cost_per_discovered_domain,
                cost_per_new_domain=kpis.cost_per_new_domain,
                cost_per_detected_shop=kpis.cost_per_detected_shop,
                cost_per_qualified_lead=kpis.cost_per_qualified_lead,
                new_domain_yield_per_100_results=kpis.new_domain_yield_per_100_results,
            ),
        )

    def _to_run_read(
        self,
        run: DiscoveryRun,
        provider_code: str,
        query_public_id: uuid.UUID | None,
    ) -> DiscoveryRunRead:
        return DiscoveryRunRead(
            public_id=run.public_id,
            provider_code=provider_code,
            query_public_id=query_public_id,
            status=run.status,
            external_task_id=run.external_task_id,
            started_at=run.started_at,
            completed_at=run.completed_at,
            results_received=run.results_received,
            urls_received=run.urls_received,
            unique_domains_found=run.unique_domains_found,
            new_domains_created=run.new_domains_created,
            request_cost=run.request_cost,
            cost_currency=run.cost_currency,
            error_details=run.error_details,
        )

    def create_query(
        self,
        payload: DiscoveryQueryCreateRequest,
    ) -> DiscoveryQueryCreateResponse:
        provider_code = payload.provider_code.strip().lower()
        clean_text = normalize_query_text(payload.query_text or "")
        q_hash = compute_query_hash(
            provider_code=provider_code,
            query_text=clean_text,
            country_code=payload.country_code,
            language_code=payload.language_code,
            location_parameter=payload.location_parameter,
            search_engine=payload.search_engine,
        )
        run_interval = (
            timedelta(hours=payload.run_interval_hours)
            if payload.run_interval_hours is not None
            else None
        )
        default_currency = "USD" if provider_code == "dataforseo" else "EUR"

        try:
            provider = self._repo.get_provider_by_code(provider_code)
            query, created = self._repo.upsert_query(
                provider_id=provider.id,
                query_text=clean_text,
                query_hash=q_hash,
                category=payload.category.strip() if payload.category else None,
                region=payload.region.strip() if payload.region else None,
                country_code=payload.country_code,
                language_code=payload.language_code,
                location_parameter=payload.location_parameter,
                search_engine=payload.search_engine,
                priority=payload.priority,
                run_interval=run_interval,
                cost_currency=default_currency,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return DiscoveryQueryCreateResponse(
            query=self._to_query_read(query, provider_code),
            created=created,
        )

    def generate_queries(
        self,
        payload: DiscoveryQueryBatchCreateRequest,
    ) -> DiscoveryQueryBatchCreateResponse:
        provider_code = payload.provider_code.strip().lower()
        specs = generate_query_combinations(
            categories=payload.categories,
            regions=payload.regions,
            intents=payload.intents,
            country_code=payload.country_code,
            language_code=payload.language_code,
            search_engine=payload.search_engine,
        )
        run_interval = (
            timedelta(hours=payload.run_interval_hours)
            if payload.run_interval_hours is not None
            else None
        )
        default_currency = "USD" if provider_code == "dataforseo" else "EUR"

        created_count = 0
        existing_count = 0
        results: list[DiscoveryQueryRead] = []

        try:
            provider = self._repo.get_provider_by_code(provider_code)
            for spec in specs:
                q_hash = compute_query_hash(
                    provider_code=provider_code,
                    query_text=spec.query_text,
                    country_code=spec.country_code,
                    language_code=spec.language_code,
                    search_engine=spec.search_engine,
                )
                query, created = self._repo.upsert_query(
                    provider_id=provider.id,
                    query_text=spec.query_text,
                    query_hash=q_hash,
                    category=spec.category,
                    region=spec.region,
                    country_code=spec.country_code,
                    language_code=spec.language_code,
                    location_parameter=None,
                    search_engine=spec.search_engine,
                    priority=payload.priority,
                    run_interval=run_interval,
                    cost_currency=default_currency,
                )
                if created:
                    created_count += 1
                else:
                    existing_count += 1
                results.append(self._to_query_read(query, provider_code))
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return DiscoveryQueryBatchCreateResponse(
            items=results,
            created_count=created_count,
            existing_count=existing_count,
        )

    def preview_campaign(
        self,
        payload: DiscoveryCampaignRequest,
    ) -> DiscoveryCampaignPreviewResponse:
        provider_code = payload.provider_code.strip().lower()
        provider = self._repo.get_provider_by_code(provider_code)
        specs = generate_campaign_specs(
            categories=payload.categories,
            regions=payload.regions,
            intents=payload.intents,
            country_code=payload.country_code,
            language_code=payload.language_code,
            search_engine=payload.search_engine,
        )
        hash_pairs = [
            (
                spec,
                compute_query_hash(
                    provider_code=provider_code,
                    query_text=spec.query_text,
                    country_code=spec.country_code,
                    language_code=spec.language_code,
                    search_engine=spec.search_engine,
                ),
            )
            for spec in specs
        ]
        existing_map = self._repo.get_queries_by_hashes(
            provider_id=provider.id,
            query_hashes=[q_hash for _, q_hash in hash_pairs],
        )

        already_run_skipped = 0
        runnable_texts: list[str] = []
        for spec, q_hash in hash_pairs:
            existing = existing_map.get(q_hash)
            if payload.skip_already_run and existing is not None and existing.total_runs > 0:
                already_run_skipped += 1
                continue
            runnable_texts.append(spec.query_text)

        queries_to_run = len(runnable_texts)
        estimated_cost = (
            estimate_dataforseo_cost_usd(query_count=queries_to_run, depth=payload.depth)
            if provider_code == "dataforseo"
            else Decimal("0.0000")
        )
        return DiscoveryCampaignPreviewResponse(
            provider_code=provider_code,
            total_combinations=len(specs),
            queries_to_run=queries_to_run,
            already_run_skipped=already_run_skipped,
            depth=payload.depth,
            estimated_max_results=queries_to_run * payload.depth,
            estimated_cost_usd=estimated_cost,
            sample_queries=runnable_texts[:12],
        )

    def prepare_campaign_queries(
        self,
        payload: DiscoveryCampaignRequest,
    ) -> tuple[list[DiscoveryQuery], int, int, int, Decimal]:
        provider_code = payload.provider_code.strip().lower()
        specs = generate_campaign_specs(
            categories=payload.categories,
            regions=payload.regions,
            intents=payload.intents,
            country_code=payload.country_code,
            language_code=payload.language_code,
            search_engine=payload.search_engine,
        )
        default_currency = "USD" if provider_code == "dataforseo" else "EUR"

        queries_created = 0
        already_run_skipped = 0
        to_enqueue: list[DiscoveryQuery] = []

        try:
            provider = self._repo.get_provider_by_code(provider_code)
            for spec in specs:
                q_hash = compute_query_hash(
                    provider_code=provider_code,
                    query_text=spec.query_text,
                    country_code=spec.country_code,
                    language_code=spec.language_code,
                    search_engine=spec.search_engine,
                )
                # Einmalige Kampagnen-Queries: is_active=False & run_interval=None
                # -> kein stiller automatischer Rerun durch den periodischen Worker-Scheduler
                query, created = self._repo.upsert_query(
                    provider_id=provider.id,
                    query_text=spec.query_text,
                    query_hash=q_hash,
                    category=spec.category,
                    region=spec.region,
                    country_code=spec.country_code,
                    language_code=spec.language_code,
                    location_parameter=None,
                    search_engine=spec.search_engine,
                    priority=60,
                    run_interval=None,
                    cost_currency=default_currency,
                    is_active=False,
                )
                if created:
                    queries_created += 1
                if payload.skip_already_run and query.total_runs > 0:
                    already_run_skipped += 1
                    continue
                to_enqueue.append(query)
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        estimated_cost = (
            estimate_dataforseo_cost_usd(query_count=len(to_enqueue), depth=payload.depth)
            if provider_code == "dataforseo"
            else Decimal("0.0000")
        )
        return to_enqueue, len(specs), queries_created, already_run_skipped, estimated_cost

    def list_queries(
        self,
        *,
        category: str | None = None,
        region: str | None = None,
        is_active: bool | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[DiscoveryQueryRead]:
        provider_codes = self._repo.get_provider_code_map()
        queries = self._repo.list_queries(
            category=category,
            region=region,
            is_active=is_active,
            limit=limit,
            offset=offset,
        )
        return [
            self._to_query_read(q, provider_codes.get(q.provider_id, "unknown"))
            for q in queries
        ]

    async def run_query(
        self,
        query_public_id: uuid.UUID,
        *,
        depth: int = 10,
    ) -> DiscoveryRunRead:
        query = self._repo.get_query_by_public_id(query_public_id)
        provider_codes = self._repo.get_provider_code_map()
        provider_code = provider_codes.get(query.provider_id, "")
        provider = self._providers.get(provider_code)

        started_at = datetime.now(timezone.utc)
        request_params = {
            "query": query.query_text,
            "region": query.region,
            "country_code": query.country_code or "DE",
            "language_code": query.language_code or "de",
            "depth": depth,
            "search_engine": query.search_engine or "google",
        }
        if query.location_parameter:
            request_params["location_name"] = query.location_parameter

        run = self._repo.create_run(
            provider_id=query.provider_id,
            query_id=query.id,
            request_parameters=request_params,
            cost_currency=query.cost_currency,
            started_at=started_at,
        )
        self._db.commit()

        search_request = DiscoveryRequest(
            query=query.query_text,
            region=query.region,
            country_code=query.country_code or "DE",
            language_code=query.language_code or "de",
            depth=depth,
            search_engine=query.search_engine or "google",
            parameters=(
                {"location_name": query.location_parameter}
                if query.location_parameter
                else {}
            ),
        )

        try:
            response = await provider.search(search_request)
        except DiscoveryProviderError as exc:
            completed_at = datetime.now(timezone.utc)
            self._repo.finalize_run_failure(
                run=run,
                query=query,
                error_type=type(exc).__name__,
                error_message=str(exc),
                retryable=exc.retryable,
                completed_at=completed_at,
            )
            self._db.commit()
            return self._to_run_read(run, provider_code, query.public_id)

        completed_at = datetime.now(timezone.utc)
        urls_received = 0
        seen_domain_ids: set[int] = set()
        new_domain_ids: set[int] = set()
        seen_rank_positions: set[tuple[int, int]] = set()

        try:
            for item in response.results:
                try:
                    norm = normalize_url(item.url)
                except ValueError:
                    logger.info(
                        "Discovery-URL übersprungen (ungültig): provider=%s url=%s",
                        provider_code,
                        item.url,
                    )
                    continue

                urls_received += 1
                upserted = self._domain_repo.upsert_domain_and_entity(
                    norm=norm,
                    seen_at=completed_at,
                )
                seen_domain_ids.add(upserted.domain_id)
                if upserted.created_domain:
                    new_domain_ids.add(upserted.domain_id)

                url_id = self._domain_repo.upsert_domain_url(
                    domain_id=upserted.domain_id,
                    web_entity_id=upserted.web_entity_id,
                    raw_url=item.url,
                    norm=norm,
                    seen_at=completed_at,
                )

                # Doppelte (result_page, result_position) innerhalb eines Runs abfangen
                pos = item.position
                page = item.result_page
                if pos is not None and page is not None:
                    if (page, pos) in seen_rank_positions:
                        pos = None
                    else:
                        seen_rank_positions.add((page, pos))

                self._repo.insert_run_discovery_event(
                    domain_id=upserted.domain_id,
                    web_entity_id=upserted.web_entity_id,
                    domain_url_id=url_id,
                    discovery_run_id=run.id,
                    provider_id=query.provider_id,
                    query_id=query.id,
                    result_position=pos,
                    result_page=page,
                    result_title=item.title,
                    result_snippet=item.snippet,
                    source_reference=item.source_reference or query.query_text,
                    source_metadata=item.provider_metadata,
                    discovered_at=completed_at,
                )

            self._repo.finalize_run_success(
                run=run,
                query=query,
                external_task_id=response.external_task_id,
                results_received=response.results_received,
                urls_received=urls_received,
                unique_domains_found=len(seen_domain_ids),
                new_domains_created=len(new_domain_ids),
                request_cost=response.request_cost,
                cost_currency=response.cost_currency,
                completed_at=completed_at,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return self._to_run_read(run, provider_code, query.public_id)