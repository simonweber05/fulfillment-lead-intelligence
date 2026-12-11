from decimal import Decimal, ROUND_HALF_UP

from app.dtos.icp_profiles import IcpProfileConfig
from app.scoring.icp_profile import build_default_weber_simon_config
from app.scoring.proximity import (
    MONTHLY_BRACKET_LABELS,
    compute_order_bracket_proximity,
    compute_range_proximity,
    resolve_monthly_order_bracket,
)
from app.scoring.recommendations import (
    build_sales_recommendation,
    determine_lead_type,
    determine_tier,
    evaluate_gatekeeper,
    resolve_fulfillment_status,
)
from app.scoring.types import (
    SCORING_VERSION,
    LeadType,
    ScoreReason,
    ScoringInput,
    ScoringResult,
)


def _quantize_score(value: float) -> Decimal:
    clamped = max(0.0, min(100.0, value))
    return Decimal(str(clamped)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def evaluate_icp_score(
    data: ScoringInput,
    *,
    profile_config: IcpProfileConfig | None = None,
) -> ScoringResult:
    """
    Multi-dimensionale ICP-Bewertung (icp_v2) mit getrennten Scores für:
      - fit_score (0-100): Geschäftsmodell-Passung (6 gewichtete Dimensionen)
      - intent_score (0-100): Wahrscheinlichkeit für akuten Fulfillment-Bedarf / Wechselpotenzial
      - confidence_score (0-100): Belastbarkeit und Evidenzgrad der Daten
      - total_score (0-100): Vertriebspriorität (55% Fit, 30% Intent, 15% Confidence)

    Grundprinzip: Fehlende Daten erhalten 0 Punkte und werden niemals positiv gewertet.
    """
    profile = profile_config or build_default_weber_simon_config()
    core_platforms = frozenset(p.strip().lower() for p in profile.core_wms_platforms if p.strip())
    secondary_platforms = frozenset(
        p.strip().lower() for p in profile.secondary_platforms if p.strip()
    )
    regional_prefixes = tuple(
        p.strip() for p in profile.regional_postal_prefixes if p.strip()
    )
    target_sku_buckets = frozenset(
        b.strip() for b in profile.target_sku_buckets if b.strip()
    )
    fw = profile.fit_weights

    disqualifications, gatekeeper_reasons = evaluate_gatekeeper(data, profile)
    if disqualifications:
        return ScoringResult(
            scoring_version=SCORING_VERSION,
            total_score=Decimal("0.00"),
            fit_score=Decimal("0.00"),
            intent_score=Decimal("0.00"),
            confidence_score=Decimal("0.00"),
            tier="disqualified",
            is_qualified_lead=False,
            lead_type="unknown",
            sales_recommendation="Lead wurde durch Gatekeeper disqualifiziert.",
            disqualification_reasons=disqualifications,
            dimension_scores={
                "outsourcing_potential": 0.0,
                "shipping_volume": 0.0,
                "product_storage_fit": 0.0,
                "geographic_fit": 0.0,
                "growth_potential": 0.0,
                "decision_maker_reachability": 0.0,
            },
            score_reasons=gatekeeper_reasons,
        )

    reasons: list[ScoreReason] = []
    signals = data.fulfillment_signals or {}
    fulfillment_status, fulfillment_ev_type = resolve_fulfillment_status(data)
    warehouse_type = (data.warehouse_type or "unknown").strip().lower()
    return_process = (data.return_process or "unknown").strip().lower()
    parcel_range = (data.parcel_volume_range or "unknown").strip()
    parcel_ev_type = (data.parcel_volume_evidence_type or "unknown").strip().lower()
    growth_keys = {
        str(item.get("key", "")).strip()
        for item in (data.growth_signals or [])
        if isinstance(item, dict) and item.get("key")
    }
    has_hiring_logistics = "hiring_logistics" in growth_keys
    unique_carriers = list(
        dict.fromkeys(c.strip() for c in data.shipping_carriers if isinstance(c, str) and c.strip())
    )
    unique_marketplaces = list(
        dict.fromkeys(m.strip() for m in data.marketplaces if isinstance(m, str) and m.strip())
    )
    valid_emails = [e.strip() for e in data.contact_emails if isinstance(e, str) and e.strip()]
    valid_phones = [p.strip() for p in data.contact_phones if isinstance(p, str) and p.strip()]
    valid_dms = [
        dm for dm in (data.decision_makers or []) if isinstance(dm, dict) and dm.get("name")
    ]
    clean_postal = (data.postal_code or "").strip()
    has_city = bool(data.city and data.city.strip())
    has_legal_form = bool(data.legal_form and data.legal_form.strip())
    has_vat_or_reg = bool(
        (data.vat_id and data.vat_id.strip())
        or (data.registration_number and data.registration_number.strip())
    )

    lead_type: LeadType = determine_lead_type(fulfillment_status, warehouse_type)

    # 1a. Outsourcing-Potenzial
    outsourcing_ratio = 0.0
    if fulfillment_status == "self_fulfilled":
        outsourcing_ratio = 0.90 if fulfillment_ev_type == "verified" else 0.70
        pts = round(outsourcing_ratio * fw.outsourcing_potential, 2)
        reasons.append(
            ScoreReason(
                dimension="outsourcing_potential",
                code="self_fulfilled_detected",
                points=pts,
                reason=f"Eigenabwicklung erkannt ({fulfillment_ev_type}).",
            )
        )
    elif fulfillment_status == "mixed":
        outsourcing_ratio = 0.70
        pts = round(outsourcing_ratio * fw.outsourcing_potential, 2)
        reasons.append(
            ScoreReason(
                dimension="outsourcing_potential",
                code="mixed_fulfillment_detected",
                points=pts,
                reason="Mischform aus Eigenversand und externem Fulfillment erkannt.",
            )
        )
    elif fulfillment_status == "3pl":
        has_switch_catalyst = (
            has_hiring_logistics
            or "international_expansion" in growth_keys
            or len(unique_marketplaces) >= 2
        )
        outsourcing_ratio = 0.30 if has_switch_catalyst else 0.10
        pts = round(outsourcing_ratio * fw.outsourcing_potential, 2)
        reasons.append(
            ScoreReason(
                dimension="outsourcing_potential",
                code=(
                    "external_3pl_switch_candidate"
                    if has_switch_catalyst
                    else "external_3pl_active"
                ),
                points=pts,
                reason=(
                    "Bestehender 3PL-Partner, aber Wechselindizien vorhanden (Fulfillment Switch)."
                    if has_switch_catalyst
                    else "Bereits externer 3PL-Dienstleister im Einsatz."
                ),
            )
        )

    if warehouse_type in ("own_warehouse", "home") or return_process == "inhouse":
        bonus_ratio = min(0.10, max(0.0, 1.0 - outsourcing_ratio))
        if bonus_ratio > 0:
            outsourcing_ratio += bonus_ratio
            reasons.append(
                ScoreReason(
                    dimension="outsourcing_potential",
                    code="inhouse_warehouse_or_returns",
                    points=round(bonus_ratio * fw.outsourcing_potential, 2),
                    reason="Eigenes Lager oder interne Retourenabwicklung belegt.",
                )
            )
    outsourcing_score = round(min(1.0, outsourcing_ratio) * fw.outsourcing_potential, 2)

    # 1b. Monatliche Bestellungen (stufenlose Nähe zum gewählten Wunsch-Korridor)
    volume_ratio = 0.0
    order_bracket, order_ev_type, resolved_monthly_orders = resolve_monthly_order_bracket(data)
    selected_brackets = set(profile.target_monthly_order_brackets or [])

    if order_bracket != "unknown":
        bracket_label = MONTHLY_BRACKET_LABELS.get(order_bracket, order_bracket)
        count_prefix = (
            f"~{resolved_monthly_orders} Bestellungen/Monat ({bracket_label})"
            if resolved_monthly_orders is not None
            else f"Bestell-Korridor {bracket_label}"
        )
        proximity = compute_order_bracket_proximity(
            resolved_monthly_orders=resolved_monthly_orders,
            order_bracket=order_bracket,
            selected_brackets=selected_brackets,
        )
        ev_factor = 1.0 if order_ev_type == "verified" else 0.80
        volume_ratio = round(proximity * ev_factor, 4)
        pct = int(round(proximity * 100))
        if proximity >= 0.99:
            vol_reason = (
                f"{count_prefix} ({order_ev_type}) trifft deinen Wunsch-Korridor (100 % Passung)."
            )
        else:
            vol_reason = (
                f"{count_prefix} ({order_ev_type}) liegt bei {pct} % Nähe zum Wunsch-Korridor."
            )
        reasons.append(
            ScoreReason(
                dimension="shipping_volume",
                code="monthly_order_bracket_match",
                points=round(volume_ratio * fw.shipping_volume, 2),
                reason=vol_reason,
            )
        )
    shipping_volume_score = round(volume_ratio * fw.shipping_volume, 2)

    # 1c. SKU-Anzahl & Plattform-Fit
    product_ratio = 0.0
    sku_ev_type = (data.sku_count_evidence_type or "unknown").strip().lower()
    if data.estimated_sku_count is not None and data.estimated_sku_count > 0:
        skus = int(data.estimated_sku_count)
        sku_prox = compute_range_proximity(
            float(skus),
            float(profile.min_sku_count),
            float(profile.max_sku_count),
        )
        sku_ev_factor = 1.0 if sku_ev_type == "verified" else 0.85
        sku_sub = round(sku_prox * sku_ev_factor, 4)
        sku_pct = int(round(sku_prox * 100))
        if sku_prox >= 0.99:
            sku_reason = (
                f"{skus} unterschiedliche SKUs ({sku_ev_type}) im Wunschbereich "
                f"({profile.min_sku_count}–{profile.max_sku_count} SKUs)."
            )
        else:
            sku_reason = (
                f"{skus} SKUs ({sku_ev_type}) – {sku_pct} % Nähe zum Wunschbereich "
                f"({profile.min_sku_count}–{profile.max_sku_count} SKUs)."
            )
        product_ratio += 0.70 * sku_sub
        reasons.append(
            ScoreReason(
                dimension="product_storage_fit",
                code="sku_count_fit",
                points=round(0.70 * sku_sub * fw.product_storage_fit, 2),
                reason=sku_reason,
            )
        )
    elif data.estimated_sku_bucket in target_sku_buckets:
        product_ratio += 0.55
        reasons.append(
            ScoreReason(
                dimension="product_storage_fit",
                code="target_sku_bucket",
                points=round(0.55 * fw.product_storage_fit, 2),
                reason=f"Passende Sortimentsgröße: {data.estimated_sku_bucket}.",
            )
        )
    elif data.estimated_sku_bucket == "micro_1_25":
        product_ratio += 0.25
        reasons.append(
            ScoreReason(
                dimension="product_storage_fit",
                code="micro_sku_bucket",
                points=round(0.25 * fw.product_storage_fit, 2),
                reason="Kleines Sortiment (1–25 SKUs) erkannt.",
            )
        )

    normalized_platform = (data.detected_platform or "").strip().lower() or None
    if normalized_platform in core_platforms:
        product_ratio += 0.30
        reasons.append(
            ScoreReason(
                dimension="product_storage_fit",
                code="core_wms_platform",
                points=round(0.30 * fw.product_storage_fit, 2),
                reason=f"Kern-WMS-Plattform erkannt: {normalized_platform}.",
            )
        )
    elif normalized_platform in secondary_platforms:
        product_ratio += 0.18
        reasons.append(
            ScoreReason(
                dimension="product_storage_fit",
                code="secondary_platform",
                points=round(0.18 * fw.product_storage_fit, 2),
                reason=f"Unterstützte Shopsystem-Plattform erkannt: {normalized_platform}.",
            )
        )
    elif normalized_platform is not None:
        product_ratio += 0.08
        reasons.append(
            ScoreReason(
                dimension="product_storage_fit",
                code="other_detected_platform",
                points=round(0.08 * fw.product_storage_fit, 2),
                reason=f"Sonstige Shopsystem-Plattform erkannt: {normalized_platform}.",
            )
        )
    product_storage_score = round(min(1.0, product_ratio) * fw.product_storage_fit, 2)

    # 1d. Geografische & rechtliche Eignung
    geo_ratio = 0.0
    if data.is_german_relevant:
        geo_ratio += 0.20
        reasons.append(
            ScoreReason(
                dimension="geographic_fit",
                code="dach_relevance",
                points=round(0.20 * fw.geographic_fit, 2),
                reason="DACH-/Deutschland-Relevanz bestätigt.",
            )
        )
    if regional_prefixes and clean_postal.startswith(regional_prefixes):
        geo_ratio += 0.50
        reasons.append(
            ScoreReason(
                dimension="geographic_fit",
                code="regional_corridor_bonus",
                points=round(0.50 * fw.geographic_fit, 2),
                reason=(
                    f"Standort im Zielkorridor {profile.target_region_label} (PLZ {clean_postal})."
                ),
            )
        )
    if has_legal_form:
        geo_ratio += 0.15
        reasons.append(
            ScoreReason(
                dimension="geographic_fit",
                code="legal_form_identified",
                points=round(0.15 * fw.geographic_fit, 2),
                reason=f"Rechtsform identifiziert: {data.legal_form.strip()}.",  # type: ignore[union-attr]
            )
        )
    if has_vat_or_reg:
        geo_ratio += 0.15
        reasons.append(
            ScoreReason(
                dimension="geographic_fit",
                code="tax_or_register_verified",
                points=round(0.15 * fw.geographic_fit, 2),
                reason="USt-IdNr. oder Handelsregistereintrag belegt.",
            )
        )
    geographic_score = round(min(1.0, geo_ratio) * fw.geographic_fit, 2)

    # 1e. Wachstumspotenzial
    growth_ratio = 0.0
    if has_hiring_logistics:
        growth_ratio += 0.50
        reasons.append(
            ScoreReason(
                dimension="growth_potential",
                code="hiring_logistics",
                points=round(0.50 * fw.growth_potential, 2),
                reason=(
                    "Sucht aktiv Lager-/Versandpersonal (starkes Wachstums- und Engpasssignal)."
                ),
            )
        )
    if "hiring_general" in growth_keys:
        growth_ratio += 0.20
        reasons.append(
            ScoreReason(
                dimension="growth_potential",
                code="hiring_general",
                points=round(0.20 * fw.growth_potential, 2),
                reason="Aktive Stellenangebote / Teamwachstum erkannt.",
            )
        )
    if "b2b_wholesale" in growth_keys:
        growth_ratio += 0.20
        reasons.append(
            ScoreReason(
                dimension="growth_potential",
                code="b2b_wholesale",
                points=round(0.20 * fw.growth_potential, 2),
                reason="Zusätzlicher B2B-/Großhandelskanal vorhanden.",
            )
        )
    if "international_expansion" in growth_keys or bool(signals.get("international_shipping")):
        growth_ratio += 0.20
        reasons.append(
            ScoreReason(
                dimension="growth_potential",
                code="international_expansion",
                points=round(0.20 * fw.growth_potential, 2),
                reason="Internationaler Versand / Markterweiterung erkannt.",
            )
        )
    if unique_marketplaces:
        mp_ratio = 0.25 if len(unique_marketplaces) >= 2 else 0.15
        growth_ratio += mp_ratio
        reasons.append(
            ScoreReason(
                dimension="growth_potential",
                code="multi_channel_marketplaces",
                points=round(mp_ratio * fw.growth_potential, 2),
                reason=f"Marktplatz-Präsenz erkannt ({', '.join(unique_marketplaces)}).",
            )
        )
    growth_score = round(min(1.0, growth_ratio) * fw.growth_potential, 2)

    # 1f. Erreichbarkeit des Entscheiders
    reach_ratio = 0.0
    if valid_dms:
        reach_ratio += 0.50
        reasons.append(
            ScoreReason(
                dimension="decision_maker_reachability",
                code="decision_maker_identified",
                points=round(0.50 * fw.decision_maker_reachability, 2),
                reason=f"Entscheider identifiziert ({valid_dms[0]['name']}).",
            )
        )
    if valid_phones:
        reach_ratio += 0.25
        reasons.append(
            ScoreReason(
                dimension="decision_maker_reachability",
                code="contact_phone_present",
                points=round(0.25 * fw.decision_maker_reachability, 2),
                reason="Telefonnummer im Impressum/Kontakt vorhanden.",
            )
        )
    if valid_emails:
        reach_ratio += 0.25
        reasons.append(
            ScoreReason(
                dimension="decision_maker_reachability",
                code="contact_email_present",
                points=round(0.25 * fw.decision_maker_reachability, 2),
                reason="Geschäftliche E-Mail-Adresse vorhanden.",
            )
        )
    reachability_score = round(min(1.0, reach_ratio) * fw.decision_maker_reachability, 2)

    dimension_scores = {
        "outsourcing_potential": outsourcing_score,
        "shipping_volume": shipping_volume_score,
        "product_storage_fit": product_storage_score,
        "geographic_fit": geographic_score,
        "growth_potential": growth_score,
        "decision_maker_reachability": reachability_score,
    }
    fit_score = _quantize_score(sum(dimension_scores.values()))

    # 2. INTENT SCORE (0-100)
    raw_intent = 0.0
    if fulfillment_status == "self_fulfilled":
        raw_intent += 35.0 if fulfillment_ev_type == "verified" else 25.0
    elif fulfillment_status == "mixed":
        raw_intent += 28.0
    elif fulfillment_status == "3pl" and (
        has_hiring_logistics
        or "international_expansion" in growth_keys
        or len(unique_marketplaces) >= 2
    ):
        raw_intent += 20.0

    if has_hiring_logistics:
        raw_intent += 30.0
    if "hiring_general" in growth_keys:
        raw_intent += 10.0
    if "b2b_wholesale" in growth_keys:
        raw_intent += 10.0
    if "international_expansion" in growth_keys or bool(signals.get("international_shipping")):
        raw_intent += 10.0
    if len(unique_marketplaces) >= 2:
        raw_intent += 15.0
    elif len(unique_marketplaces) == 1:
        raw_intent += 8.0

    shipping_complexity = (
        len(unique_carriers) >= 2
        or bool(signals.get("fast_dispatch_hint"))
        or signals.get("free_shipping_threshold_eur") is not None
    )
    if shipping_complexity:
        raw_intent += 12.0
    elif len(unique_carriers) == 1:
        raw_intent += 5.0

    intent_score = _quantize_score(raw_intent)

    # 3. CONFIDENCE SCORE (0-100)
    raw_conf = 0.0
    raw_conf += float(min(Decimal("1.000"), max(Decimal("0.000"), data.shop_confidence))) * 15.0
    if normalized_platform is not None:
        raw_conf += 10.0
    if has_legal_form:
        raw_conf += 7.5
    if has_vat_or_reg:
        raw_conf += 7.5
    if clean_postal or has_city:
        raw_conf += 10.0

    if fulfillment_ev_type == "verified":
        raw_conf += 20.0
    elif fulfillment_ev_type == "inferred":
        raw_conf += 12.0

    if order_ev_type == "verified":
        raw_conf += 15.0
    elif order_ev_type == "estimated":
        raw_conf += 7.0

    if sku_ev_type == "verified":
        raw_conf += 5.0
    elif sku_ev_type == "estimated":
        raw_conf += 3.0
    elif unique_carriers or data.estimated_sku_bucket != "unknown":
        raw_conf += 2.0

    if valid_dms:
        raw_conf += 5.0
    if valid_emails or valid_phones:
        raw_conf += 5.0

    confidence_score = _quantize_score(raw_conf)

    # 4. GESAMT-VERTRIEBSPRIORITÄT & TIER
    total_score = _quantize_score(
        0.55 * float(fit_score) + 0.30 * float(intent_score) + 0.15 * float(confidence_score)
    )
    tier, is_qualified_lead = determine_tier(total_score, profile)
    sales_recommendation = build_sales_recommendation(
        tier=tier,
        lead_type=lead_type,
        parcel_volume_range=parcel_range,
        parcel_volume_evidence_type=parcel_ev_type,
        confidence_score=confidence_score,
        has_hiring_logistics=has_hiring_logistics,
    )

    return ScoringResult(
        scoring_version=SCORING_VERSION,
        total_score=total_score,
        fit_score=fit_score,
        intent_score=intent_score,
        confidence_score=confidence_score,
        tier=tier,
        is_qualified_lead=is_qualified_lead,
        lead_type=lead_type,
        sales_recommendation=sales_recommendation,
        disqualification_reasons=[],
        dimension_scores=dimension_scores,
        score_reasons=reasons,
    )
