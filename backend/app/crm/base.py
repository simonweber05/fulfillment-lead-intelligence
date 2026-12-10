from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import json
from typing import Literal


class CrmConfigurationError(ValueError):
    """Wird geworfen, wenn der CRM-Connector nicht vollständig konfiguriert ist."""


class CrmSyncError(RuntimeError):
    """Wird geworfen, wenn ein CRM-API-Aufruf fehlschlägt."""


@dataclass(frozen=True)
class CrmLeadPayload:
    registrable_domain: str
    canonical_url: str
    tier: str
    total_score: Decimal
    legal_name: str | None = None
    legal_form: str | None = None
    detected_platform: str | None = None
    postal_code: str | None = None
    city: str | None = None
    country_code: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    decision_maker_name: str | None = None
    decision_maker_role: str | None = None
    shipping_carriers: list[str] = field(default_factory=list)
    self_fulfillment_hint: bool = False
    fulfillment_status: str = "unknown"
    lead_type: str = "unknown"
    fit_score: Decimal | None = None
    intent_score: Decimal | None = None
    confidence_score: Decimal | None = None
    estimated_monthly_orders: int | None = None
    monthly_order_range: str = "unknown"
    estimated_sku_count: int | None = None
    estimated_monthly_revenue_eur: Decimal | None = None
    vat_id: str | None = None
    top_reasons: list[str] = field(default_factory=list)
    mapped_properties: dict[str, str] = field(default_factory=dict)
    include_summary_description: bool = True


@dataclass(frozen=True)
class CrmUpsertResult:
    external_object_id: str
    action: Literal["created", "updated"]


def compute_lead_payload_hash(payload: CrmLeadPayload) -> str:
    canonical = {
        "registrable_domain": payload.registrable_domain.lower(),
        "canonical_url": payload.canonical_url,
        "tier": payload.tier,
        "total_score": f"{payload.total_score:.2f}",
        "legal_name": payload.legal_name,
        "legal_form": payload.legal_form,
        "detected_platform": payload.detected_platform,
        "postal_code": payload.postal_code,
        "city": payload.city,
        "country_code": payload.country_code,
        "contact_email": payload.contact_email,
        "contact_phone": payload.contact_phone,
        "decision_maker_name": payload.decision_maker_name,
        "decision_maker_role": payload.decision_maker_role,
        "shipping_carriers": list(payload.shipping_carriers),
        "self_fulfillment_hint": payload.self_fulfillment_hint,
        "fulfillment_status": payload.fulfillment_status,
        "lead_type": payload.lead_type,
        "fit_score": f"{payload.fit_score:.2f}" if payload.fit_score is not None else None,
        "intent_score": f"{payload.intent_score:.2f}" if payload.intent_score is not None else None,
        "confidence_score": (
            f"{payload.confidence_score:.2f}" if payload.confidence_score is not None else None
        ),
        "estimated_monthly_orders": payload.estimated_monthly_orders,
        "monthly_order_range": payload.monthly_order_range,
        "estimated_sku_count": payload.estimated_sku_count,
        "estimated_monthly_revenue_eur": (
            f"{payload.estimated_monthly_revenue_eur:.2f}"
            if payload.estimated_monthly_revenue_eur is not None
            else None
        ),
        "vat_id": payload.vat_id,
        "top_reasons": list(payload.top_reasons),
        "mapped_properties": dict(payload.mapped_properties),
        "include_summary_description": payload.include_summary_description,
    }
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class CrmConnector(ABC):
    provider_code: str

    def validate_configuration(self) -> None:
        """Prüft, ob der Connector vollständig und sicher konfiguriert ist."""

    @abstractmethod
    async def upsert_lead(self, payload: CrmLeadPayload) -> CrmUpsertResult:
        """Legt einen Lead im CRM an oder aktualisiert ihn idempotent anhand der Domain."""
