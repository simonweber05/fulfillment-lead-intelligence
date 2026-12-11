from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crm.contract import CanonicalLeadContract, resolve_contract_path
from app.db.models.crm_models import CrmFieldMapping
from app.dtos.crm_mapping import (
    PROTECTED_CRM_FIELDS,
    CrmFieldMappingRead,
    CrmFieldMappingUpdate,
    FieldMappingRule,
)


def default_hubspot_field_mappings() -> list[FieldMappingRule]:
    return [
        # A. Unternehmensdaten (Standard HubSpot Company Properties – standardmäßig aktiv)
        FieldMappingRule(source_path="company.name", target_field="name", enabled=True, group="company"),
        FieldMappingRule(source_path="company.domain", target_field="domain", enabled=True, group="company"),
        FieldMappingRule(source_path="company.website", target_field="website", enabled=True, group="company"),
        FieldMappingRule(source_path="company.city", target_field="city", enabled=True, group="company"),
        FieldMappingRule(source_path="company.postal_code", target_field="zip", enabled=True, group="company"),
        FieldMappingRule(source_path="company.country_code", target_field="country", enabled=True, group="company"),
        FieldMappingRule(source_path="contacts.primary_phone", target_field="phone", enabled=True, group="company"),
        # B. Intelligence- & Fulfillment-Custom-Properties (aktivierbar sobald in HubSpot angelegt)
        FieldMappingRule(source_path="company.platform", target_field="fli_platform", enabled=False, group="company"),
        FieldMappingRule(source_path="company.sku_count", target_field="fli_sku_count", enabled=False, group="company"),
        FieldMappingRule(source_path="fulfillment.type", target_field="fli_fulfillment_type", enabled=False, group="company"),
        FieldMappingRule(source_path="fulfillment.monthly_orders_min", target_field="fli_monthly_orders_min", enabled=False, group="company"),
        FieldMappingRule(source_path="fulfillment.monthly_orders_max", target_field="fli_monthly_orders_max", enabled=False, group="company"),
        FieldMappingRule(source_path="scores.fit", target_field="fli_fit_score", enabled=False, group="intelligence"),
        FieldMappingRule(source_path="scores.intent", target_field="fli_intent_score", enabled=False, group="intelligence"),
        FieldMappingRule(source_path="scores.confidence", target_field="fli_confidence_score", enabled=False, group="intelligence"),
        FieldMappingRule(source_path="revenue.estimated_monthly_eur", target_field="fli_estimated_monthly_revenue", enabled=False, group="intelligence"),
        FieldMappingRule(source_path="metadata.last_enriched_at", target_field="fli_last_enriched_at", enabled=False, group="intelligence"),
        FieldMappingRule(source_path="metadata.source", target_field="fli_source", enabled=False, group="intelligence"),
    ]


def apply_field_mappings(
    contract: CanonicalLeadContract,
    rules: list[FieldMappingRule],
) -> dict[str, str]:
    """
    Wendet aktive Feld-Mappings auf den kanonischen Lead-Vertrag an.
    Überspringt leere/unbekannte Werte und blockiert geschützte CRM-Felder.
    """
    properties: dict[str, str] = {}
    for rule in rules:
        if not rule.enabled:
            continue
        target = rule.target_field.strip()
        if not target or target.lower() in PROTECTED_CRM_FIELDS:
            continue
        raw_val = resolve_contract_path(contract, rule.source_path)
        if raw_val is None:
            continue
        if isinstance(raw_val, list):
            cleaned_list = [str(v).strip() for v in raw_val if str(v).strip()]
            if not cleaned_list:
                continue
            properties[target] = ", ".join(cleaned_list)
        else:
            text_val = str(raw_val).strip()
            if not text_val or text_val == "unknown":
                continue
            properties[target] = text_val

    # Fallback: name mindestens auf Domain setzen, falls company.name fehlt
    if "name" not in properties and any(
        r.enabled and r.target_field == "name" for r in rules
    ):
        properties["name"] = contract.company.domain
    return properties


class CrmFieldMappingService:
    def __init__(self, db: Session) -> None:
        self._db = db

    def ensure_mapping(self, provider: str) -> CrmFieldMapping:
        key = provider.strip().lower()
        row = self._db.execute(
            select(CrmFieldMapping).where(CrmFieldMapping.crm_provider == key)
        ).scalar_one_or_none()
        if row is not None:
            return row

        now = datetime.now(timezone.utc)
        defaults = default_hubspot_field_mappings()
        row = CrmFieldMapping(
            crm_provider=key,
            mappings=[r.model_dump(mode="json") for r in defaults],
            include_summary_description=True,
            created_at=now,
            updated_at=now,
        )
        self._db.add(row)
        self._db.flush()
        self._db.refresh(row)
        return row

    @staticmethod
    def _to_read(row: CrmFieldMapping) -> CrmFieldMappingRead:
        return CrmFieldMappingRead(
            public_id=row.public_id,
            crm_provider=row.crm_provider,
            include_summary_description=row.include_summary_description,
            mappings=[FieldMappingRule.model_validate(item) for item in (row.mappings or [])],
            updated_at=row.updated_at,
        )

    def get_mapping(self, provider: str) -> CrmFieldMappingRead:
        row = self.ensure_mapping(provider)
        self._db.commit()
        return self._to_read(row)

    def update_mapping(
        self,
        provider: str,
        payload: CrmFieldMappingUpdate,
    ) -> CrmFieldMappingRead:
        row = self.ensure_mapping(provider)
        try:
            if payload.include_summary_description is not None:
                row.include_summary_description = payload.include_summary_description
            if payload.mappings is not None:
                row.mappings = [r.model_dump(mode="json") for r in payload.mappings]
            row.updated_at = datetime.now(timezone.utc)
            self._db.commit()
            self._db.refresh(row)
        except Exception:
            self._db.rollback()
            raise
        return self._to_read(row)
