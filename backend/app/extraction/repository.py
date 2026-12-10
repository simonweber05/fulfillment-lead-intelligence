from datetime import datetime
import uuid

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, selectinload

from app.db.models.crawler_models import CrawlRun, FetchedPage
from app.db.models.discovery_models import DiscoveryQuery
from app.db.models.intelligence_models import EntityProfile, ExtractionEvidence
from app.db.models.registry_models import Domain, DomainDiscovery, WebEntity
from app.extraction.fulfillment_extractor import FulfillmentExtractionResult
from app.extraction.imprint_extractor import CompanyIdentityResult
from app.extraction.shop_detector import ShopDetectionResult
from app.extraction.types import EvidenceDraft


class ExtractionTargetNotFoundError(LookupError):
    pass


class MissingCrawlSnapshotError(ValueError):
    pass


class ExtractionRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_web_entity_and_domain(self, public_id: uuid.UUID) -> tuple[WebEntity, Domain]:
        stmt = (
            select(WebEntity, Domain)
            .join(Domain, Domain.id == WebEntity.domain_id)
            .where(WebEntity.public_id == public_id)
        )
        row = self._db.execute(stmt).one_or_none()
        if row is None:
            raise ExtractionTargetNotFoundError(f"WebEntity {public_id} nicht gefunden.")
        return row[0], row[1]

    def get_latest_crawl_with_pages(
        self,
        web_entity_id: int,
    ) -> tuple[CrawlRun, list[FetchedPage]]:
        run_stmt = (
            select(CrawlRun)
            .where(
                CrawlRun.web_entity_id == web_entity_id,
                CrawlRun.pages_fetched > 0,
            )
            .order_by(CrawlRun.created_at.desc(), CrawlRun.id.desc())
            .limit(1)
        )
        run = self._db.execute(run_stmt).scalar_one_or_none()
        if run is None:
            raise MissingCrawlSnapshotError(
                "Für diese WebEntity liegen noch keine gecrawlten Seiten vor."
            )

        pages_stmt = (
            select(FetchedPage)
            .where(FetchedPage.crawl_run_id == run.id)
            .order_by(FetchedPage.id.asc())
        )
        pages = list(self._db.execute(pages_stmt).scalars().all())
        return run, pages

    def save_extraction_result(
        self,
        *,
        domain: Domain,
        web_entity: WebEntity,
        crawl_run_id: int,
        shop_res: ShopDetectionResult,
        company_res: CompanyIdentityResult,
        fulfillment_res: FulfillmentExtractionResult,
        evidences: list[EvidenceDraft],
        extracted_at: datetime,
    ) -> EntityProfile:
        existing_stmt = select(EntityProfile).where(
            EntityProfile.web_entity_id == web_entity.id
        )
        profile = self._db.execute(existing_stmt).scalar_one_or_none()

        if profile is None:
            profile = EntityProfile(
                domain_id=domain.id,
                web_entity_id=web_entity.id,
                created_at=extracted_at,
                extracted_at=extracted_at,
                updated_at=extracted_at,
            )
            self._db.add(profile)
            self._db.flush()

        profile.latest_crawl_run_id = crawl_run_id
        profile.is_ecommerce_shop = shop_res.is_ecommerce_shop
        profile.shop_confidence = shop_res.shop_confidence
        profile.detected_platform = shop_res.detected_platform
        profile.platform_confidence = shop_res.platform_confidence
        profile.is_german_relevant = company_res.is_german_relevant
        profile.legal_name = company_res.legal_name
        profile.legal_form = company_res.legal_form
        profile.vat_id = company_res.vat_id
        profile.registration_court = company_res.registration_court
        profile.registration_number = company_res.registration_number
        profile.contact_emails = company_res.contact_emails
        profile.contact_phones = company_res.contact_phones
        profile.decision_makers = company_res.decision_makers
        profile.postal_code = company_res.postal_code
        profile.city = company_res.city
        profile.country_code = company_res.country_code
        profile.shipping_carriers = fulfillment_res.shipping_carriers
        profile.fulfillment_signals = fulfillment_res.fulfillment_signals
        profile.fulfillment_status = fulfillment_res.fulfillment_status
        profile.fulfillment_status_evidence_type = (
            fulfillment_res.fulfillment_status_evidence_type
        )
        profile.daily_parcel_volume = fulfillment_res.daily_parcel_volume
        profile.parcel_volume_range = fulfillment_res.parcel_volume_range
        profile.parcel_volume_evidence_type = fulfillment_res.parcel_volume_evidence_type
        profile.warehouse_type = fulfillment_res.warehouse_type
        profile.return_process = fulfillment_res.return_process
        profile.marketplaces = fulfillment_res.marketplaces
        profile.growth_signals = fulfillment_res.growth_signals
        profile.estimated_sku_bucket = fulfillment_res.estimated_sku_bucket
        profile.estimated_sku_count = fulfillment_res.estimated_sku_count
        profile.sku_count_evidence_type = fulfillment_res.sku_count_evidence_type
        profile.estimated_monthly_orders = fulfillment_res.estimated_monthly_orders
        profile.monthly_order_range = fulfillment_res.monthly_order_range
        profile.monthly_order_evidence_type = fulfillment_res.monthly_order_evidence_type

        # Manuelle Korrekturen bleiben bei Re-Extraktion erhalten
        overrides = dict(profile.manual_overrides or {})
        override_fields = (
            "fulfillment_status",
            "daily_parcel_volume",
            "parcel_volume_range",
            "estimated_sku_count",
            "estimated_monthly_orders",
            "monthly_order_range",
            "warehouse_type",
            "return_process",
            "detected_platform",
            "postal_code",
            "city",
            "legal_name",
            "estimated_sku_bucket",
        )
        for field_name in override_fields:
            if field_name in overrides and overrides[field_name] is not None:
                setattr(profile, field_name, overrides[field_name])
        if overrides.get("fulfillment_status") not in (None, "unknown"):
            profile.fulfillment_status_evidence_type = "verified"
        if overrides.get("daily_parcel_volume") is not None or overrides.get(
            "parcel_volume_range"
        ) not in (None, "unknown"):
            profile.parcel_volume_evidence_type = "verified"
        if overrides.get("estimated_monthly_orders") is not None or overrides.get(
            "monthly_order_range"
        ) not in (None, "unknown"):
            profile.monthly_order_evidence_type = "verified"
        if overrides.get("estimated_sku_count") is not None:
            profile.sku_count_evidence_type = "verified"

        profile.extracted_at = extracted_at
        self._db.flush()

        # Alte Evidenz-Einträge dieses Profils sauber ersetzen
        self._db.execute(
            delete(ExtractionEvidence).where(
                ExtractionEvidence.entity_profile_id == profile.id
            )
        )
        for ev in evidences:
            self._db.add(
                ExtractionEvidence(
                    entity_profile_id=profile.id,
                    web_entity_id=web_entity.id,
                    crawl_run_id=crawl_run_id,
                    fetched_page_id=ev.fetched_page_id,
                    signal_category=ev.signal_category,
                    signal_key=ev.signal_key,
                    signal_value=ev.signal_value,
                    evidence_type=ev.evidence_type,
                    confidence=ev.confidence,
                    source_url=ev.source_url,
                    page_category=ev.page_category,
                    evidence_snippet=ev.evidence_snippet,
                    created_at=extracted_at,
                )
            )

        was_shop_before = bool(domain.is_shop)
        next_is_shop = was_shop_before or shop_res.is_ecommerce_shop
        next_is_german = bool(domain.is_german_relevant) or company_res.is_german_relevant

        domain_updates: dict[str, object] = {
            "is_shop": next_is_shop,
            "is_german_relevant": next_is_german,
            "analysis_status": "completed",
            "analysis_count": Domain.analysis_count + 1,
        }
        if company_res.country_code and not domain.country_code:
            domain_updates["country_code"] = company_res.country_code

        self._db.execute(
            update(Domain).where(Domain.id == domain.id).values(**domain_updates)
        )

        # Wenn erstmals als Shop erkannt -> KPI total_shops auf verknüpften Discovery-Queries erhöhen
        if not was_shop_before and shop_res.is_ecommerce_shop:
            query_ids_stmt = (
                select(DomainDiscovery.query_id)
                .where(
                    DomainDiscovery.domain_id == domain.id,
                    DomainDiscovery.query_id.is_not(None),
                )
                .distinct()
            )
            query_ids = list(self._db.execute(query_ids_stmt).scalars().all())
            if query_ids:
                self._db.execute(
                    update(DiscoveryQuery)
                    .where(DiscoveryQuery.id.in_(query_ids))
                    .values(total_shops=DiscoveryQuery.total_shops + 1)
                )

        self._db.flush()
        stmt = (
            select(EntityProfile)
            .options(selectinload(EntityProfile.evidences))
            .where(EntityProfile.id == profile.id)
        )
        return self._db.execute(stmt).scalar_one()

    def get_profile_by_web_entity_public_id(
        self,
        public_id: uuid.UUID,
    ) -> tuple[EntityProfile, uuid.UUID]:
        stmt = (
            select(EntityProfile, WebEntity.public_id)
            .join(WebEntity, WebEntity.id == EntityProfile.web_entity_id)
            .options(selectinload(EntityProfile.evidences))
            .where(WebEntity.public_id == public_id)
        )
        row = self._db.execute(stmt).one_or_none()
        if row is None:
            raise ExtractionTargetNotFoundError(
                f"Für WebEntity {public_id} existiert noch kein Extraktionsprofil."
            )
        return row[0], row[1]