from datetime import datetime, timezone
import uuid

from sqlalchemy.orm import Session

from app.db.models.intelligence_models import EntityProfile
from app.extraction.fulfillment_extractor import extract_fulfillment_signals
from app.extraction.imprint_extractor import extract_company_identity
from app.extraction.repository import ExtractionRepository
from app.extraction.schemas import (
    DecisionMakerRead,
    EntityProfileRead,
    ExtractionEvidenceRead,
    GrowthSignalRead,
)
from app.extraction.shop_detector import detect_shop_and_platform
from app.extraction.types import PageSnapshotInput


class EntityExtractionService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._repo = ExtractionRepository(db)

    @staticmethod
    def _to_profile_read(
        profile: EntityProfile,
        web_entity_public_id: uuid.UUID,
    ) -> EntityProfileRead:
        return EntityProfileRead(
            public_id=profile.public_id,
            web_entity_public_id=web_entity_public_id,
            is_ecommerce_shop=profile.is_ecommerce_shop,
            shop_confidence=profile.shop_confidence,
            detected_platform=profile.detected_platform,
            platform_confidence=profile.platform_confidence,
            is_german_relevant=profile.is_german_relevant,
            legal_name=profile.legal_name,
            legal_form=profile.legal_form,
            vat_id=profile.vat_id,
            registration_court=profile.registration_court,
            registration_number=profile.registration_number,
            contact_emails=list(profile.contact_emails),
            contact_phones=list(profile.contact_phones),
            decision_makers=[
                DecisionMakerRead.model_validate(dm) for dm in (profile.decision_makers or [])
            ],
            street_address=profile.street_address,
            postal_code=profile.postal_code,
            city=profile.city,
            country_code=profile.country_code,
            shipping_carriers=list(profile.shipping_carriers),
            fulfillment_signals=dict(profile.fulfillment_signals),
            fulfillment_status=profile.fulfillment_status,
            fulfillment_status_evidence_type=profile.fulfillment_status_evidence_type,
            daily_parcel_volume=profile.daily_parcel_volume,
            parcel_volume_range=profile.parcel_volume_range,
            parcel_volume_evidence_type=profile.parcel_volume_evidence_type,
            warehouse_type=profile.warehouse_type,
            return_process=profile.return_process,
            marketplaces=list(profile.marketplaces or []),
            growth_signals=[
                GrowthSignalRead.model_validate(gs) for gs in (profile.growth_signals or [])
            ],
            estimated_sku_bucket=profile.estimated_sku_bucket,
            estimated_sku_count=profile.estimated_sku_count,
            sku_count_evidence_type=profile.sku_count_evidence_type,
            estimated_monthly_orders=profile.estimated_monthly_orders,
            monthly_order_range=profile.monthly_order_range,
            monthly_order_evidence_type=profile.monthly_order_evidence_type,
            manual_overrides=dict(profile.manual_overrides or {}),
            sales_status=profile.sales_status,
            next_action=profile.next_action,
            internal_notes=profile.internal_notes,
            sales_status_updated_at=profile.sales_status_updated_at,
            extracted_at=profile.extracted_at,
            evidences=[ExtractionEvidenceRead.model_validate(ev) for ev in profile.evidences],
        )

    def extract_for_web_entity(self, web_entity_public_id: uuid.UUID) -> EntityProfileRead:
        web_entity, domain = self._repo.get_web_entity_and_domain(web_entity_public_id)
        crawl_run, fetched_pages = self._repo.get_latest_crawl_with_pages(web_entity.id)

        snapshots = [
            PageSnapshotInput(
                fetched_page_id=page.id,
                page_category=page.page_category,
                url=page.final_url,
                title=page.title,
                meta_description=page.meta_description,
                text_content=page.text_content,
                html_snapshot=page.html_snapshot,
            )
            for page in fetched_pages
        ]

        shop_res = detect_shop_and_platform(
            snapshots,
            known_platform_hint=web_entity.platform,
        )
        company_res = extract_company_identity(
            snapshots,
            top_level_domain=domain.top_level_domain,
        )
        fulfillment_res = extract_fulfillment_signals(snapshots)

        all_evidences = [
            *shop_res.evidences,
            *company_res.evidences,
            *fulfillment_res.evidences,
        ]
        extracted_at = datetime.now(timezone.utc)

        try:
            profile = self._repo.save_extraction_result(
                domain=domain,
                web_entity=web_entity,
                crawl_run_id=crawl_run.id,
                shop_res=shop_res,
                company_res=company_res,
                fulfillment_res=fulfillment_res,
                evidences=all_evidences,
                extracted_at=extracted_at,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        return self._to_profile_read(profile, web_entity.public_id)

    def get_profile(self, web_entity_public_id: uuid.UUID) -> EntityProfileRead:
        profile, entity_uuid = self._repo.get_profile_by_web_entity_public_id(
            web_entity_public_id
        )
        return self._to_profile_read(profile, entity_uuid)