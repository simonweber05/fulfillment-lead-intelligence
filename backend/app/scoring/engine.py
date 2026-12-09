from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP

SCORING_VERSION = "icp_v1"

CORE_WMS_PLATFORMS: frozenset[str] = frozenset(
    {"shopify", "woocommerce", "shopware", "jtl_shop"}
)
SECONDARY_PLATFORMS: frozenset[str] = frozenset({"magento", "oxid", "prestashop"})
REGIONAL_CORRIDOR_PREFIXES: tuple[str, ...] = (
    "60",
    "61",
    "63",
    "64",
    "65",
    "67",
    "68",
    "69",
    "76",
)
TARGET_SKU_BUCKETS: frozenset[str] = frozenset({"small_26_250", "medium_251_2500"})


@dataclass(frozen=True)
class ScoringInput:
    domain_lifecycle_status: str
    has_active_exclusion: bool
    is_ecommerce_shop: bool
    shop_confidence: Decimal
    detected_platform: str | None
    is_german_relevant: bool
    legal_form: str | None
    vat_id: str | None
    registration_number: str | None
    postal_code: str | None
    city: str | None
    contact_emails: list[str] = field(default_factory=list)
    contact_phones: list[str] = field(default_factory=list)
    shipping_carriers: list[str] = field(default_factory=list)
    fulfillment_signals: dict[str, object] = field(default_factory=dict)
    estimated_sku_bucket: str = "unknown"


@dataclass(frozen=True)
class ScoreReason:
    dimension: str
    code: str
    points: float
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "dimension": self.dimension,
            "code": self.code,
            "points": self.points,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ScoringResult:
    scoring_version: str
    total_score: Decimal
    tier: str
    is_qualified_lead: bool
    disqualification_reasons: list[str]
    dimension_scores: dict[str, float]
    score_reasons: list[ScoreReason]


def _evaluate_gatekeeper(data: ScoringInput) -> tuple[list[str], list[ScoreReason]]:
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

    if not data.is_ecommerce_shop:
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

    if not data.is_german_relevant:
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


def _determine_tier(total_score: Decimal) -> tuple[str, bool]:
    if total_score >= Decimal("75.00"):
        return "A", True
    if total_score >= Decimal("60.00"):
        return "B", True
    if total_score >= Decimal("40.00"):
        return "C", False
    return "D", False


def evaluate_icp_score(data: ScoringInput) -> ScoringResult:
    """
    Deterministische ICP-Bewertungslogik (icp_v1, 0-100 Punkte)
    für B2B-E-Commerce-Fulfillment-Leads.
    """
    disqualifications, gatekeeper_reasons = _evaluate_gatekeeper(data)
    if disqualifications:
        return ScoringResult(
            scoring_version=SCORING_VERSION,
            total_score=Decimal("0.00"),
            tier="disqualified",
            is_qualified_lead=False,
            disqualification_reasons=disqualifications,
            dimension_scores={
                "shop_fit": 0.0,
                "platform_fit": 0.0,
                "geo_legal_fit": 0.0,
                "fulfillment_need": 0.0,
                "reachability_data_quality": 0.0,
            },
            score_reasons=gatekeeper_reasons,
        )

    reasons: list[ScoreReason] = []

    # 1. shop_fit (0-25 Pkt.)
    shop_fit = 0.0
    if data.is_ecommerce_shop:
        shop_fit += 15.0
        reasons.append(
            ScoreReason(
                dimension="shop_fit",
                code="verified_ecommerce_shop",
                points=15.0,
                reason="Verifizierter E-Commerce-Onlineshop.",
            )
        )
    if data.shop_confidence >= Decimal("0.85"):
        shop_fit += 10.0
        reasons.append(
            ScoreReason(
                dimension="shop_fit",
                code="high_shop_confidence",
                points=10.0,
                reason=f"Hohe Shop-Konfidenz ({data.shop_confidence}).",
            )
        )
    elif data.shop_confidence >= Decimal("0.70"):
        shop_fit += 5.0
        reasons.append(
            ScoreReason(
                dimension="shop_fit",
                code="medium_shop_confidence",
                points=5.0,
                reason=f"Solide Shop-Konfidenz ({data.shop_confidence}).",
            )
        )
    shop_fit = max(0.0, min(25.0, shop_fit))

    # 2. platform_fit (0-20 Pkt.)
    normalized_platform = (data.detected_platform or "").strip().lower() or None
    if normalized_platform in CORE_WMS_PLATFORMS:
        platform_fit = 20.0
        reasons.append(
            ScoreReason(
                dimension="platform_fit",
                code="core_wms_platform",
                points=20.0,
                reason=f"Kern-WMS-Plattform erkannt: {normalized_platform}.",
            )
        )
    elif normalized_platform in SECONDARY_PLATFORMS:
        platform_fit = 13.0
        reasons.append(
            ScoreReason(
                dimension="platform_fit",
                code="secondary_platform",
                points=13.0,
                reason=f"Unterstützte Shopsystem-Plattform erkannt: {normalized_platform}.",
            )
        )
    elif normalized_platform is not None:
        platform_fit = 7.0
        reasons.append(
            ScoreReason(
                dimension="platform_fit",
                code="other_detected_platform",
                points=7.0,
                reason=f"Sonstige Shopsystem-Plattform erkannt: {normalized_platform}.",
            )
        )
    else:
        platform_fit = 4.0
        reasons.append(
            ScoreReason(
                dimension="platform_fit",
                code="unknown_platform",
                points=4.0,
                reason="Shopsystem nicht eindeutig erkannt (Standard-Basiswert).",
            )
        )

    # 3. geo_legal_fit (0-20 Pkt.)
    geo_legal_fit = 0.0
    if data.is_german_relevant:
        geo_legal_fit += 6.0
        reasons.append(
            ScoreReason(
                dimension="geo_legal_fit",
                code="dach_relevance",
                points=6.0,
                reason="DACH-/Deutschland-Relevanz bestätigt.",
            )
        )
    if data.legal_form and data.legal_form.strip():
        geo_legal_fit += 5.0
        reasons.append(
            ScoreReason(
                dimension="geo_legal_fit",
                code="legal_form_identified",
                points=5.0,
                reason=f"Rechtsform identifiziert: {data.legal_form.strip()}.",
            )
        )
    has_vat = bool(data.vat_id and data.vat_id.strip())
    has_reg = bool(data.registration_number and data.registration_number.strip())
    if has_vat or has_reg:
        geo_legal_fit += 5.0
        reasons.append(
            ScoreReason(
                dimension="geo_legal_fit",
                code="tax_or_register_verified",
                points=5.0,
                reason="USt-IdNr. oder Handelsregistereintrag belegt.",
            )
        )
    clean_postal = (data.postal_code or "").strip()
    if clean_postal.startswith(REGIONAL_CORRIDOR_PREFIXES):
        geo_legal_fit += 4.0
        reasons.append(
            ScoreReason(
                dimension="geo_legal_fit",
                code="regional_corridor_bonus",
                points=4.0,
                reason=f"Standort im Zielkorridor (PLZ {clean_postal}).",
            )
        )
    geo_legal_fit = max(0.0, min(20.0, geo_legal_fit))

    # 4. fulfillment_need (0-25 Pkt.)
    raw_fulfillment = 0.0
    signals = data.fulfillment_signals or {}

    if bool(signals.get("self_fulfillment_hint")):
        raw_fulfillment += 12.0
        reasons.append(
            ScoreReason(
                dimension="fulfillment_need",
                code="self_fulfillment_hint",
                points=12.0,
                reason="Hinweis auf Eigenversand / eigenes Lager erkannt.",
            )
        )

    unique_carriers = list(
        dict.fromkeys(c.strip() for c in data.shipping_carriers if isinstance(c, str) and c.strip())
    )
    if unique_carriers:
        carrier_points = min(7.0, 4.0 + float(len(unique_carriers)))
        raw_fulfillment += carrier_points
        reasons.append(
            ScoreReason(
                dimension="fulfillment_need",
                code="active_shipping_carriers",
                points=carrier_points,
                reason=f"Aktive Paketdienstleister erkannt ({', '.join(unique_carriers)}).",
            )
        )

    has_shipping_service_signal = (
        bool(signals.get("international_shipping"))
        or bool(signals.get("fast_dispatch_hint"))
        or signals.get("free_shipping_threshold_eur") is not None
    )
    if has_shipping_service_signal:
        raw_fulfillment += 4.0
        reasons.append(
            ScoreReason(
                dimension="fulfillment_need",
                code="shipping_service_signals",
                points=4.0,
                reason=(
                    "Versandkomplexität erkannt "
                    "(internationaler Versand, Schnellversand oder Versandkostenfrei-Schwelle)."
                ),
            )
        )

    if data.estimated_sku_bucket in TARGET_SKU_BUCKETS:
        raw_fulfillment += 2.0
        reasons.append(
            ScoreReason(
                dimension="fulfillment_need",
                code="target_sku_bucket",
                points=2.0,
                reason=f"Passende Sortimentsgröße: {data.estimated_sku_bucket}.",
            )
        )

    if bool(signals.get("external_3pl_hint")):
        raw_fulfillment -= 10.0
        reasons.append(
            ScoreReason(
                dimension="fulfillment_need",
                code="external_3pl_malus",
                points=-10.0,
                reason="Hinweis auf bereits bestehenden externen 3PL-/Fulfillment-Partner.",
            )
        )

    fulfillment_need = max(0.0, min(25.0, raw_fulfillment))

    # 5. reachability_data_quality (0-10 Pkt.)
    reachability = 0.0
    valid_emails = [e.strip() for e in data.contact_emails if isinstance(e, str) and e.strip()]
    if valid_emails:
        reachability += 5.0
        reasons.append(
            ScoreReason(
                dimension="reachability_data_quality",
                code="contact_email_present",
                points=5.0,
                reason="Kontakt-E-Mail-Adresse vorhanden.",
            )
        )

    valid_phones = [p.strip() for p in data.contact_phones if isinstance(p, str) and p.strip()]
    if valid_phones:
        reachability += 2.0
        reasons.append(
            ScoreReason(
                dimension="reachability_data_quality",
                code="contact_phone_present",
                points=2.0,
                reason="Telefonnummer vorhanden.",
            )
        )

    has_city = bool(data.city and data.city.strip())
    if clean_postal or has_city:
        reachability += 3.0
        reasons.append(
            ScoreReason(
                dimension="reachability_data_quality",
                code="location_data_present",
                points=3.0,
                reason="PLZ/Stadt-Angaben vorhanden.",
            )
        )
    reachability = max(0.0, min(10.0, reachability))

    dimension_scores = {
        "shop_fit": round(shop_fit, 2),
        "platform_fit": round(platform_fit, 2),
        "geo_legal_fit": round(geo_legal_fit, 2),
        "fulfillment_need": round(fulfillment_need, 2),
        "reachability_data_quality": round(reachability, 2),
    }

    raw_total = sum(Decimal(str(val)) for val in dimension_scores.values())
    total_score = max(
        Decimal("0.00"),
        min(Decimal("100.00"), raw_total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
    )
    tier, is_qualified_lead = _determine_tier(total_score)

    return ScoringResult(
        scoring_version=SCORING_VERSION,
        total_score=total_score,
        tier=tier,
        is_qualified_lead=is_qualified_lead,
        disqualification_reasons=[],
        dimension_scores=dimension_scores,
        score_reasons=reasons,
    )
