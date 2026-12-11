from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.models.discovery_models import DiscoveryQuery, DiscoveryRun
from app.db.models.registry_models import DiscoveryProvider, DomainDiscovery


class DiscoveryQueryNotFoundError(LookupError):
    pass


class DiscoveryRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_provider_by_code(self, code: str) -> DiscoveryProvider:
        stmt = select(DiscoveryProvider).where(
            DiscoveryProvider.code == code.strip().lower(),
            DiscoveryProvider.is_active.is_(True),
        )
        provider = self._db.execute(stmt).scalar_one_or_none()
        if provider is None:
            raise ValueError(f"Unbekannter oder inaktiver Discovery-Provider: {code}")
        return provider

    def get_provider_code_map(self) -> dict[int, str]:
        rows = self._db.execute(
            select(DiscoveryProvider.id, DiscoveryProvider.code)
        ).all()
        return {row.id: str(row.code) for row in rows}

    def list_query_public_ids_by_provider(self, provider_code: str) -> set[str]:
        normalized = provider_code.strip().lower()
        query_uuids = list(
            self._db.execute(
                select(DiscoveryQuery.public_id)
                .join(DiscoveryProvider, DiscoveryProvider.id == DiscoveryQuery.provider_id)
                .where(DiscoveryProvider.code == normalized)
            )
            .scalars()
            .all()
        )
        return {str(qid) for qid in query_uuids}

    def upsert_query(
        self,
        *,
        provider_id: int,
        query_text: str,
        query_hash: str,
        category: str | None,
        region: str | None,
        country_code: str,
        language_code: str,
        location_parameter: str | None,
        search_engine: str,
        priority: int,
        run_interval: timedelta | None,
        cost_currency: str,
        is_active: bool = True,
    ) -> tuple[DiscoveryQuery, bool]:
        now = datetime.now(timezone.utc)
        insert_stmt = (
            pg_insert(DiscoveryQuery)
            .values(
                provider_id=provider_id,
                query_text=query_text,
                query_hash=query_hash,
                category=category,
                region=region,
                country_code=country_code.upper(),
                language_code=language_code.lower(),
                location_parameter=location_parameter,
                search_engine=search_engine.lower(),
                is_active=is_active,
                priority=priority,
                run_interval=run_interval,
                next_run_at=now if is_active else None,
                cost_currency=cost_currency.upper(),
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(
                constraint="uq_discovery_queries_provider_hash",
            )
            .returning(DiscoveryQuery.id)
        )
        inserted_id = self._db.execute(insert_stmt).scalar_one_or_none()
        if inserted_id is not None:
            query = self._db.execute(
                select(DiscoveryQuery).where(DiscoveryQuery.id == inserted_id)
            ).scalar_one()
            return query, True

        existing = self._db.execute(
            select(DiscoveryQuery).where(
                DiscoveryQuery.provider_id == provider_id,
                DiscoveryQuery.query_hash == query_hash,
            )
        ).scalar_one()
        return existing, False

    def get_query_by_public_id(self, public_id: uuid.UUID) -> DiscoveryQuery:
        stmt = select(DiscoveryQuery).where(DiscoveryQuery.public_id == public_id)
        query = self._db.execute(stmt).scalar_one_or_none()
        if query is None:
            raise DiscoveryQueryNotFoundError(f"Discovery-Query {public_id} nicht gefunden.")
        return query

    def list_queries(
        self,
        *,
        category: str | None = None,
        region: str | None = None,
        is_active: bool | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[DiscoveryQuery]:
        filters = []
        if category:
            filters.append(DiscoveryQuery.category == category)
        if region:
            filters.append(DiscoveryQuery.region == region)
        if is_active is not None:
            filters.append(DiscoveryQuery.is_active.is_(is_active))

        stmt = (
            select(DiscoveryQuery)
            .where(*filters)
            .order_by(DiscoveryQuery.priority.desc(), DiscoveryQuery.id.asc())
            .limit(limit)
            .offset(offset)
        )
        return list(self._db.execute(stmt).scalars().all())

    def get_queries_by_hashes(
        self,
        *,
        provider_id: int,
        query_hashes: list[str],
    ) -> dict[str, DiscoveryQuery]:
        if not query_hashes:
            return {}
        stmt = select(DiscoveryQuery).where(
            DiscoveryQuery.provider_id == provider_id,
            DiscoveryQuery.query_hash.in_(query_hashes),
        )
        rows = list(self._db.execute(stmt).scalars().all())
        return {q.query_hash: q for q in rows}

    def claim_due_queries(self, *, limit: int = 10) -> list[DiscoveryQuery]:
        """
        Selektiert fällige Queries mit FOR UPDATE SKIP LOCKED und reserviert
        sie durch vorläufiges Setzen von next_run_at, damit parallele Worker
        dieselbe Query nicht doppelt ausführen.
        """
        now = datetime.now(timezone.utc)
        lock_lease = now + timedelta(minutes=15)

        candidate_ids_stmt = (
            select(DiscoveryQuery.id)
            .where(
                DiscoveryQuery.is_active.is_(True),
                (
                    (DiscoveryQuery.next_run_at.is_(None) & (DiscoveryQuery.total_runs == 0))
                    | (DiscoveryQuery.next_run_at <= now)
                ),
            )
            .order_by(
                DiscoveryQuery.priority.desc(),
                DiscoveryQuery.next_run_at.asc().nulls_first(),
                DiscoveryQuery.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(limit)
        )
        ids = list(self._db.execute(candidate_ids_stmt).scalars().all())
        if not ids:
            return []

        self._db.execute(
            update(DiscoveryQuery)
            .where(DiscoveryQuery.id.in_(ids))
            .values(next_run_at=lock_lease)
        )
        rows = self._db.execute(
            select(DiscoveryQuery)
            .where(DiscoveryQuery.id.in_(ids))
            .order_by(DiscoveryQuery.priority.desc(), DiscoveryQuery.id.asc())
        ).scalars().all()
        return list(rows)

    def create_run(
        self,
        *,
        provider_id: int,
        query_id: int,
        request_parameters: dict,
        cost_currency: str,
        started_at: datetime,
    ) -> DiscoveryRun:
        run = DiscoveryRun(
            provider_id=provider_id,
            query_id=query_id,
            status="running",
            started_at=started_at,
            request_parameters=request_parameters,
            cost_currency=cost_currency.upper(),
            created_at=started_at,
        )
        self._db.add(run)
        self._db.flush()
        self._db.refresh(run)
        return run

    def insert_run_discovery_event(
        self,
        *,
        domain_id: int,
        web_entity_id: int,
        domain_url_id: int,
        discovery_run_id: int,
        provider_id: int,
        query_id: int,
        result_position: int | None,
        result_page: int | None,
        result_title: str | None,
        result_snippet: str | None,
        source_reference: str | None,
        source_metadata: dict,
        discovered_at: datetime,
    ) -> None:
        event = DomainDiscovery(
            domain_id=domain_id,
            web_entity_id=web_entity_id,
            domain_url_id=domain_url_id,
            discovery_run_id=discovery_run_id,
            provider_id=provider_id,
            query_id=query_id,
            result_position=result_position,
            result_page=result_page,
            result_title=result_title,
            result_snippet=result_snippet,
            source_reference=source_reference,
            source_metadata=source_metadata,
            discovered_at=discovered_at,
        )
        self._db.add(event)

    def finalize_run_success(
        self,
        *,
        run: DiscoveryRun,
        query: DiscoveryQuery,
        external_task_id: str | None,
        results_received: int,
        urls_received: int,
        unique_domains_found: int,
        new_domains_created: int,
        request_cost: Decimal,
        cost_currency: str,
        completed_at: datetime,
    ) -> None:
        run.status = "completed"
        run.external_task_id = external_task_id
        run.results_received = results_received
        run.urls_received = urls_received
        run.unique_domains_found = unique_domains_found
        run.new_domains_created = new_domains_created
        run.request_cost = request_cost
        run.cost_currency = cost_currency.upper()
        run.completed_at = completed_at

        next_run = (
            completed_at + query.run_interval
            if query.run_interval is not None
            else None
        )
        new_currency = (
            cost_currency.upper()
            if query.total_runs == 0
            else query.cost_currency
        )

        self._db.execute(
            update(DiscoveryQuery)
            .where(DiscoveryQuery.id == query.id)
            .values(
                total_runs=DiscoveryQuery.total_runs + 1,
                total_results=DiscoveryQuery.total_results + results_received,
                total_domains=DiscoveryQuery.total_domains + unique_domains_found,
                total_new_domains=DiscoveryQuery.total_new_domains + new_domains_created,
                total_cost=DiscoveryQuery.total_cost + request_cost,
                cost_currency=new_currency,
                last_run_at=completed_at,
                next_run_at=next_run,
            )
        )
        self._db.flush()

    def finalize_run_failure(
        self,
        *,
        run: DiscoveryRun,
        query: DiscoveryQuery,
        error_type: str,
        error_message: str,
        retryable: bool,
        completed_at: datetime,
    ) -> None:
        run.status = "failed"
        run.completed_at = completed_at
        run.error_details = {
            "error_type": error_type,
            "message": error_message,
            "retryable": retryable,
        }

        backoff_next = completed_at + timedelta(minutes=30)
        self._db.execute(
            update(DiscoveryQuery)
            .where(DiscoveryQuery.id == query.id)
            .values(
                total_runs=DiscoveryQuery.total_runs + 1,
                last_run_at=completed_at,
                next_run_at=func.coalesce(backoff_next, DiscoveryQuery.next_run_at),
            )
        )
        self._db.flush()