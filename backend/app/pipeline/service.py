from datetime import datetime, timedelta, timezone
import uuid

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.auth.integration_service import (
    get_active_dataforseo_credentials_from_db,
    get_active_hubspot_token_from_db,
)
from app.core.config import settings
from app.crawler.safe_client import SafeHttpClient
from app.crawler.service import WebsiteCrawlerService
from app.db.models.crawler_models import CrawlRun
from app.db.models.discovery_models import DiscoveryRun
from app.db.models.extraction_models import EntityProfile
from app.db.models.registry_models import Domain, DomainDiscovery, DomainExclusion, WebEntity
from app.db.models.scoring_models import LeadScore
from app.dtos.pipeline import EntityEnrichmentResult, PipelineWorkflowStatusRead
from app.extraction.service import EntityExtractionService
from app.scoring.service import LeadScoringService


class PipelineTargetNotFoundError(LookupError):
    pass


class LeadPipelineService:
    """
    Orchestrierung der End-to-End-Anreicherungskette für eine WebEntity:
    Exclusion-Prüfung -> Crawl -> Extraktion -> ICP-Scoring.
    """

    def __init__(
        self,
        db: Session,
        http_client: SafeHttpClient | None = None,
    ) -> None:
        self._db = db
        self._http_client = http_client

    def _get_entity_and_domain(self, web_entity_public_id: uuid.UUID) -> tuple[WebEntity, Domain]:
        stmt = (
            select(WebEntity, Domain)
            .join(Domain, Domain.id == WebEntity.domain_id)
            .where(WebEntity.public_id == web_entity_public_id)
        )
        row = self._db.execute(stmt).one_or_none()
        if row is None:
            raise PipelineTargetNotFoundError(
                f"WebEntity {web_entity_public_id} nicht gefunden."
            )
        return row[0], row[1]

    def _is_domain_excluded_for_analysis(self, domain: Domain) -> bool:
        if domain.lifecycle_status in ("excluded", "blocked"):
            return True

        now = datetime.now(timezone.utc)
        exclusion_count = self._db.execute(
            select(func.count(DomainExclusion.id)).where(
                DomainExclusion.domain_id == domain.id,
                DomainExclusion.scope.in_(("all", "analysis")),
                DomainExclusion.revoked_at.is_(None),
                or_(
                    DomainExclusion.expires_at.is_(None),
                    DomainExclusion.expires_at > now,
                ),
            )
        ).scalar_one()
        return exclusion_count > 0

    async def enrich_web_entity(
        self,
        web_entity_public_id: uuid.UUID,
        *,
        max_subpages: int = 3,
    ) -> EntityEnrichmentResult:
        web_entity, domain = self._get_entity_and_domain(web_entity_public_id)

        if self._is_domain_excluded_for_analysis(domain):
            return EntityEnrichmentResult(
                web_entity_public_id=web_entity.public_id,
                status="skipped_excluded",
                crawl_status=None,
                pages_fetched=0,
            )

        crawler = WebsiteCrawlerService(db=self._db, http_client=self._http_client)
        crawl_run = await crawler.crawl_web_entity(
            web_entity_public_id,
            max_subpages=max_subpages,
        )

        if crawl_run.pages_fetched == 0:
            return EntityEnrichmentResult(
                web_entity_public_id=web_entity.public_id,
                status=crawl_run.status,
                crawl_status=crawl_run.status,
                pages_fetched=0,
            )

        extractor = EntityExtractionService(db=self._db)
        profile = extractor.extract_for_web_entity(web_entity_public_id)

        scorer = LeadScoringService(db=self._db)
        score = scorer.score_web_entity(web_entity_public_id)

        return EntityEnrichmentResult(
            web_entity_public_id=web_entity.public_id,
            status="completed",
            crawl_status=crawl_run.status,
            pages_fetched=crawl_run.pages_fetched,
            is_ecommerce_shop=profile.is_ecommerce_shop,
            detected_platform=profile.detected_platform,
            total_score=score.total_score,
            previous_score=score.previous_score,
            score_delta=score.score_delta,
            tier=score.tier,
            previous_tier=score.previous_tier,
            promoted_to_tier_a=score.promoted_to_tier_a,
            is_qualified_lead=score.is_qualified_lead,
        )

    def _active_analysis_exclusion_clause(self):
        now = datetime.now(timezone.utc)
        return exists(
            select(1).where(
                DomainExclusion.domain_id == Domain.id,
                DomainExclusion.scope.in_(("all", "analysis")),
                DomainExclusion.revoked_at.is_(None),
                or_(
                    DomainExclusion.expires_at.is_(None),
                    DomainExclusion.expires_at > now,
                ),
            )
        )

    def find_unanalyzed_entity_ids(self, *, limit: int = 25) -> list[uuid.UUID]:
        active_exclusion = self._active_analysis_exclusion_clause()
        stmt = (
            select(WebEntity.public_id)
            .join(Domain, Domain.id == WebEntity.domain_id)
            .where(
                Domain.analysis_status == "not_analyzed",
                Domain.lifecycle_status.notin_(("excluded", "blocked", "unreachable")),
                ~active_exclusion,
            )
            .order_by(Domain.priority.desc(), WebEntity.id.asc())
            .limit(limit)
        )
        return list(self._db.execute(stmt).scalars().all())

    def find_unanalyzed_entity_ids_for_discovery_run(
        self,
        discovery_run_public_id: uuid.UUID,
    ) -> list[uuid.UUID]:
        active_exclusion = self._active_analysis_exclusion_clause()
        stmt = (
            select(WebEntity.public_id)
            .join(DomainDiscovery, DomainDiscovery.web_entity_id == WebEntity.id)
            .join(DiscoveryRun, DiscoveryRun.id == DomainDiscovery.discovery_run_id)
            .join(Domain, Domain.id == WebEntity.domain_id)
            .where(
                DiscoveryRun.public_id == discovery_run_public_id,
                Domain.analysis_status == "not_analyzed",
                Domain.lifecycle_status.notin_(("excluded", "blocked", "unreachable")),
                ~active_exclusion,
            )
            .group_by(WebEntity.id, WebEntity.public_id, Domain.priority)
            .order_by(Domain.priority.desc(), WebEntity.id.asc())
        )
        return list(self._db.execute(stmt).scalars().all())

    def find_stale_entity_ids(
        self,
        *,
        older_than_hours: int = 168,
        limit: int = 25,
    ) -> list[uuid.UUID]:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=older_than_hours)
        active_exclusion = self._active_analysis_exclusion_clause()
        last_activity = func.coalesce(LeadScore.scored_at, EntityProfile.extracted_at)

        stmt = (
            select(WebEntity.public_id)
            .join(Domain, Domain.id == WebEntity.domain_id)
            .join(EntityProfile, EntityProfile.web_entity_id == WebEntity.id)
            .outerjoin(LeadScore, LeadScore.web_entity_id == WebEntity.id)
            .where(
                Domain.lifecycle_status.notin_(("excluded", "blocked", "unreachable")),
                ~active_exclusion,
                last_activity <= cutoff,
            )
            .order_by(last_activity.asc(), Domain.priority.desc(), WebEntity.id.asc())
            .limit(limit)
        )
        return list(self._db.execute(stmt).scalars().all())

    def get_workflow_status(
        self,
        *,
        queue_metrics: dict[str, int],
    ) -> PipelineWorkflowStatusRead:
        domains_discovered = int(self._db.execute(select(func.count(Domain.id))).scalar_one())
        entities_total = int(self._db.execute(select(func.count(WebEntity.id))).scalar_one())
        entities_crawled = int(
            self._db.execute(
                select(func.count(func.distinct(CrawlRun.web_entity_id)))
            ).scalar_one()
        )
        entities_profiled = int(
            self._db.execute(select(func.count(EntityProfile.id))).scalar_one()
        )
        leads_scored = int(self._db.execute(select(func.count(LeadScore.id))).scalar_one())
        qualified_leads = int(
            self._db.execute(
                select(func.count(LeadScore.id)).where(LeadScore.is_qualified_lead.is_(True))
            ).scalar_one()
        )
        entities_unanalyzed = len(self.find_unanalyzed_entity_ids(limit=10000))
        entities_unscored = max(0, entities_profiled - leads_scored)

        db_dfs_login, db_dfs_pw = get_active_dataforseo_credentials_from_db(self._db)
        dataforseo_connected = bool(
            (db_dfs_login and db_dfs_pw)
            or (settings.dataforseo_login and settings.dataforseo_password)
        )
        hubspot_connected = bool(
            get_active_hubspot_token_from_db(self._db) or settings.hubspot_access_token
        )

        return PipelineWorkflowStatusRead(
            domains_discovered=domains_discovered,
            entities_total=entities_total,
            entities_unanalyzed=entities_unanalyzed,
            entities_crawled=entities_crawled,
            entities_profiled=entities_profiled,
            entities_unscored=entities_unscored,
            leads_scored=leads_scored,
            qualified_leads=qualified_leads,
            queue_pending=int(queue_metrics.get("pending", 0)),
            queue_pending_discovery=int(queue_metrics.get("pending_discovery", 0)),
            queue_processing=int(queue_metrics.get("processing", 0)),
            dataforseo_connected=dataforseo_connected,
            hubspot_connected=hubspot_connected,
        )
