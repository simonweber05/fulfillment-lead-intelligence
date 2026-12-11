import hashlib
import json
from typing import Any

from app.db.models.crm_models import CrmSyncRecord
from app.db.models.extraction_models import EntityProfile
from app.db.models.registry_models import Domain, WebEntity
from app.db.models.scoring_models import LeadScore
from app.dtos.crm_contract import (
    CONTRACT_SCHEMA_VERSION,
    CanonicalLeadContract,
    ContractCompanyData,
    ContractContactsData,
    ContractFulfillmentData,
    ContractMetadata,
    ContractRevenueData,
    ContractScoresData,
    ProcessingState,
)
from app.scoring.export import extract_top_reasons

MONTHLY_ORDER_BOUNDS: dict[str, tuple[int | None, int | None]] = {
    "under_500": (1, 499),
    "500_1500": (500, 1500),
    "1500_4000": (1501, 4000),
    "4000_plus": (4001, None),
}


def _resolve_processing_state(
    *,
    domain: Domain,
    score: LeadScore,
    sync_record: CrmSyncRecord | None,
) -> ProcessingState:
    if domain.lifecycle_status in ("excluded", "blocked") or score.tier == "disqualified":
        return "excluded"
    if sync_record is not None:
        if sync_record.sync_status == "synced":
            return "synced"
        if sync_record.sync_status == "failed":
            return "sync_failed"
    if score.is_qualified_lead:
        return "ready_for_export"
    return "analyzed"


def build_canonical_lead_contract(
    *,
    score: LeadScore,
    entity: WebEntity,
    domain: Domain,
    profile: EntityProfile,
    sync_record: CrmSyncRecord | None = None,
) -> CanonicalLeadContract:
    emails = [e.strip() for e in (profile.contact_emails or []) if isinstance(e, str) and e.strip()]
    phones = [p.strip() for p in (profile.contact_phones or []) if isinstance(p, str) and p.strip()]
    dms = [
        {"name": str(dm.get("name", "")).strip(), "role": str(dm.get("role", "")).strip()}
        for dm in (profile.decision_makers or [])
        if isinstance(dm, dict) and str(dm.get("name", "")).strip()
    ]
    primary_dm = dms[0] if dms else {}

    orders_min, orders_max = MONTHLY_ORDER_BOUNDS.get(
        profile.monthly_order_range, (None, None)
    )
    if profile.estimated_monthly_orders is not None and profile.estimated_monthly_orders > 0:
        if orders_min is None:
            orders_min = profile.estimated_monthly_orders
        if orders_max is None and profile.monthly_order_range != "4000_plus":
            orders_max = profile.estimated_monthly_orders

    return CanonicalLeadContract(
        company=ContractCompanyData(
            name=profile.legal_name,
            domain=domain.registrable_domain,
            website=entity.canonical_url,
            legal_form=profile.legal_form,
            vat_id=profile.vat_id,
            postal_code=profile.postal_code,
            city=profile.city,
            country_code=profile.country_code or domain.country_code,
            platform=profile.detected_platform,
            sku_count=profile.estimated_sku_count,
            sku_bucket=profile.estimated_sku_bucket,
            sku_evidence_type=profile.sku_count_evidence_type,
        ),
        fulfillment=ContractFulfillmentData(
            type=profile.fulfillment_status,
            type_evidence_type=profile.fulfillment_status_evidence_type,
            monthly_orders_estimate=profile.estimated_monthly_orders,
            monthly_orders_min=orders_min,
            monthly_orders_max=orders_max,
            monthly_order_range=profile.monthly_order_range,
            order_evidence_type=profile.monthly_order_evidence_type,
            warehouse_type=profile.warehouse_type,
            return_process=profile.return_process,
            shipping_carriers=list(profile.shipping_carriers or []),
            marketplaces=list(profile.marketplaces or []),
            self_fulfillment_hint=bool(
                (profile.fulfillment_signals or {}).get("self_fulfillment_hint")
            ),
        ),
        scores=ContractScoresData(
            version=score.scoring_version,
            icp_profile_key=score.icp_profile_key,
            tier=score.tier,
            total=score.total_score,
            fit=score.fit_score,
            intent=score.intent_score,
            confidence=score.confidence_score,
            lead_type=score.lead_type,
            is_qualified=score.is_qualified_lead,
            top_reasons=extract_top_reasons(list(score.score_reasons or []), limit=3),
            recommendation=score.sales_recommendation,
        ),
        revenue=ContractRevenueData(
            estimated_monthly_eur=score.estimated_monthly_revenue_eur,
            estimated_monthly_orders=score.estimated_monthly_parcels,
            revenue_potential_score=score.revenue_potential_score,
            currency="EUR",
        ),
        contacts=ContractContactsData(
            primary_email=emails[0] if emails else None,
            primary_phone=phones[0] if phones else None,
            decision_maker_name=primary_dm.get("name") or None,
            decision_maker_role=primary_dm.get("role") or None,
            decision_makers=dms,
            emails=emails,
            phones=phones,
        ),
        metadata=ContractMetadata(
            entity_public_id=entity.public_id,
            domain_public_id=domain.public_id,
            last_enriched_at=profile.extracted_at,
            scored_at=score.scored_at,
            source="fulfillment-lead-intelligence",
            processing_state=_resolve_processing_state(
                domain=domain,
                score=score,
                sync_record=sync_record,
            ),
        ),
    )


def resolve_contract_path(contract: CanonicalLeadContract, dot_path: str) -> Any:
    """Löst einen Pfad wie 'scores.fit' oder 'company.name' im Datenvertrag auf."""
    current: Any = contract.model_dump(mode="json")
    for part in dot_path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None
    return current


def compute_contract_hash(contract: CanonicalLeadContract) -> str:
    data = contract.model_dump(mode="json")
    # processing_state aus dem Hash ausschließen, damit reine Sync-Statuswechsel keinen Resync auslösen
    if isinstance(data.get("metadata"), dict):
        data["metadata"].pop("processing_state", None)
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


__all__ = [
    "CONTRACT_SCHEMA_VERSION",
    "CanonicalLeadContract",
    "ContractCompanyData",
    "ContractContactsData",
    "ContractFulfillmentData",
    "ContractMetadata",
    "ContractRevenueData",
    "ContractScoresData",
    "MONTHLY_ORDER_BOUNDS",
    "ProcessingState",
    "build_canonical_lead_contract",
    "compute_contract_hash",
    "resolve_contract_path",
]
