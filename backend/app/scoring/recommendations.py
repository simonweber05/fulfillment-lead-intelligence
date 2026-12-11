from decimal import Decimal

from app.dtos.icp_profiles import IcpProfileConfig
from app.scoring.types import LeadType, ScoreReason, ScoringInput


def evaluate_gatekeeper(
    data: ScoringInput,
    profile: IcpProfileConfig,
) -> tuple[list[str], list[ScoreReason]]:
    disqualifications: list[str] = []
    reasons: list[ScoreReason] = []

    if data.domain_lifecycle_status in ("excluded", "blocked"):
        code = "domain_excluded_or_blocked"
        disqualifications.append(code)
        reasons.append(
            ScoreReason(
                dimension="gatekeeper",
                code=code,
                points=0.0,
                reason=f"Domain hat Lifecycle-Status '{data.domain_lifecycle_status}'.",
            )
        )

    if data.has_active_exclusion:
        code = "active_domain_exclusion"
        disqualifications.append(code)
        reasons.append(
            ScoreReason(
                dimension="gatekeeper",
                code=code,
                points=0.0,
                reason="Aktive Domain-Sperre für Scope 'all' oder 'sales' vorhanden.",
            )
        )

    if profile.require_ecommerce_shop and not data.is_ecommerce_shop:
        code = "not_ecommerce_shop"
        disqualifications.append(code)
        reasons.append(
            ScoreReason(
                dimension="gatekeeper",
                code=code,
                points=0.0,
                reason="WebEntity wurde nicht als E-Commerce-Shop verifiziert.",
            )
        )

    if profile.require_german_relevance and not data.is_german_relevant:
        code = "not_german_relevant"
        disqualifications.append(code)
        reasons.append(
            ScoreReason(
                dimension="gatekeeper",
                code=code,
                points=0.0,
                reason="Kein DACH-/Deutschland-Bezug erkannt.",
            )
        )

    return disqualifications, reasons


def determine_tier(
    total_score: Decimal,
    profile: IcpProfileConfig,
) -> tuple[str, bool]:
    thresholds = profile.tier_thresholds
    if total_score >= Decimal(str(thresholds.tier_a_min)):
        return "A", True
    if total_score >= Decimal(str(thresholds.tier_b_min)):
        return "B", True
    if total_score >= Decimal(str(thresholds.tier_c_min)):
        return "C", False
    return "D", False


def resolve_fulfillment_status(data: ScoringInput) -> tuple[str, str]:
    status = (data.fulfillment_status or "unknown").strip().lower()
    ev_type = (data.fulfillment_status_evidence_type or "unknown").strip().lower()
    if status != "unknown":
        return status, ev_type

    signals = data.fulfillment_signals or {}
    has_self = bool(signals.get("self_fulfillment_hint"))
    has_3pl = bool(signals.get("external_3pl_hint"))
    if has_self and has_3pl:
        return "mixed", "inferred"
    if has_3pl:
        return "3pl", "verified"
    if has_self:
        return "self_fulfilled", "verified"
    return "unknown", "unknown"


def determine_lead_type(fulfillment_status: str, warehouse_type: str) -> LeadType:
    if fulfillment_status in ("self_fulfilled", "mixed") or warehouse_type in (
        "home",
        "own_warehouse",
    ):
        return "new_fulfillment"
    if fulfillment_status == "3pl" or warehouse_type == "external":
        return "fulfillment_switch"
    return "unknown"


def build_sales_recommendation(
    *,
    tier: str,
    lead_type: LeadType,
    parcel_volume_range: str,
    parcel_volume_evidence_type: str,
    confidence_score: Decimal,
    has_hiring_logistics: bool,
) -> str:
    if lead_type == "new_fulfillment":
        vol_hint = (
            "Versandvolumen vor konkreter Angebotskalkulation verifizieren."
            if parcel_volume_range == "unknown" or parcel_volume_evidence_type != "verified"
            else f"Versandvolumen ({parcel_volume_range}/Tag) liegt vor."
        )
        if has_hiring_logistics:
            return (
                f"Priorität {tier}: Akutes Outsourcing-Potenzial (Eigenabwicklung + Suche nach Lagerpersonal). "
                f"{vol_hint}"
            )
        return (
            f"Priorität {tier}: Kontaktaufnahme prüfen – Eigenabwicklung erkennbar (New Fulfillment). "
            f"{vol_hint}"
        )

    if lead_type == "fulfillment_switch":
        return (
            f"Priorität {tier}: Bestehender 3PL-Partner erkannt (Fulfillment Switch). "
            "Vor Ansprache Wechselanlässe (Wachstum, neue Kanäle, Standortnähe) prüfen."
        )

    if confidence_score < Decimal("50.00"):
        return (
            f"Priorität {tier}: Geringe Datenbelastbarkeit (Confidence {confidence_score}%). "
            "Versandprozess und Paketvolumen zunächst manuell recherchieren."
        )
    return (
        f"Priorität {tier}: Versandabwicklung noch unbekannt. "
        "Im ersten Schritt Eigenversand und tägliches Paketvolumen qualifizieren."
    )
