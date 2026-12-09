from decimal import Decimal

from app.scoring.engine import SCORING_VERSION, ScoringInput, evaluate_icp_score


def test_scores_ideal_icp_shop_as_tier_a_qualified_lead() -> None:
    scoring_input = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.950"),
        detected_platform="shopify",
        is_german_relevant=True,
        legal_form="GmbH",
        vat_id="DE312456789",
        registration_number="HRB 68123",
        postal_code="67346",
        city="Speyer",
        contact_emails=["kontakt@pfalz-roesterei.de"],
        contact_phones=["+49 6232 123456"],
        shipping_carriers=["DHL", "DPD", "Hermes"],
        fulfillment_signals={
            "self_fulfillment_hint": True,
            "international_shipping": True,
            "free_shipping_threshold_eur": 49.0,
        },
        estimated_sku_bucket="small_26_250",
    )

    result = evaluate_icp_score(scoring_input)

    assert result.scoring_version == SCORING_VERSION
    assert result.tier == "A"
    assert result.is_qualified_lead is True
    assert result.disqualification_reasons == []
    assert result.dimension_scores == {
        "shop_fit": 25.0,
        "platform_fit": 20.0,
        "geo_legal_fit": 20.0,
        "fulfillment_need": 25.0,
        "reachability_data_quality": 10.0,
    }
    assert result.total_score == Decimal("100.00")
    reason_dimensions = {reason.dimension for reason in result.score_reasons}
    assert reason_dimensions == {
        "shop_fit",
        "platform_fit",
        "geo_legal_fit",
        "fulfillment_need",
        "reachability_data_quality",
    }


def test_applies_platform_tiers_external_3pl_malus_and_tier_thresholds() -> None:
    # Tier B (>= 60): 20 (shop) + 13 (magento) + 16 (geo) + 12 (fulfillment w/ 3PL) + 8 = 69
    tier_b_input = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.750"),
        detected_platform="magento",
        is_german_relevant=True,
        legal_form="GmbH",
        vat_id="DE111222333",
        registration_number=None,
        postal_code="20095",
        city="Hamburg",
        contact_emails=["shop@example.de"],
        contact_phones=[],
        shipping_carriers=["DHL", "UPS"],  # min(7, 4+2) = 6
        fulfillment_signals={
            "self_fulfillment_hint": True,  # +12
            "fast_dispatch_hint": True,  # +4
            "external_3pl_hint": True,  # -10 -> 12+6+4-10 = 12 -> total 20+13+16+12+8 = 69
        },
        estimated_sku_bucket="unknown",
    )
    res_b = evaluate_icp_score(tier_b_input)
    assert res_b.dimension_scores["shop_fit"] == 20.0
    assert res_b.dimension_scores["platform_fit"] == 13.0
    assert res_b.dimension_scores["geo_legal_fit"] == 16.0
    assert res_b.dimension_scores["fulfillment_need"] == 12.0
    assert res_b.dimension_scores["reachability_data_quality"] == 8.0
    assert res_b.total_score == Decimal("69.00")
    assert res_b.tier == "B"
    assert res_b.is_qualified_lead is True

    # Tier C (40..59.99) mit Clamp auf 0 bei external_3pl_hint ohne positive Fulfillment-Signale
    tier_c_input = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.880"),  # 25
        detected_platform="wix",  # 7 (sonstige Plattform)
        is_german_relevant=True,  # 6
        legal_form=None,
        vat_id=None,
        registration_number=None,
        postal_code=None,
        city=None,
        contact_emails=["hi@example.de"],  # 5
        contact_phones=[],
        shipping_carriers=[],
        fulfillment_signals={"external_3pl_hint": True},  # -10 clamped -> 0
        estimated_sku_bucket="micro_1_25",
    )
    res_c = evaluate_icp_score(tier_c_input)
    assert res_c.dimension_scores["platform_fit"] == 7.0
    assert res_c.dimension_scores["fulfillment_need"] == 0.0
    assert res_c.total_score == Decimal("43.00")
    assert res_c.tier == "C"
    assert res_c.is_qualified_lead is False

    # Tier D (< 40) mit unbekannter Plattform (4 Pkt.) und geringer Shop-Konfidenz
    tier_d_input = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.600"),  # 15
        detected_platform=None,  # 4
        is_german_relevant=True,  # 6
        legal_form=None,
        vat_id=None,
        registration_number=None,
        postal_code=None,
        city=None,
        contact_emails=[],
        contact_phones=[],
        shipping_carriers=[],
        fulfillment_signals={},
        estimated_sku_bucket="unknown",
    )
    res_d = evaluate_icp_score(tier_d_input)
    assert res_d.dimension_scores["platform_fit"] == 4.0
    assert res_d.total_score == Decimal("25.00")
    assert res_d.tier == "D"
    assert res_d.is_qualified_lead is False


def test_disqualifies_leads_via_gatekeeper_rules() -> None:
    base_kwargs = {
        "domain_lifecycle_status": "active",
        "has_active_exclusion": False,
        "is_ecommerce_shop": True,
        "shop_confidence": Decimal("0.950"),
        "detected_platform": "shopify",
        "is_german_relevant": True,
        "legal_form": "GmbH",
        "vat_id": "DE123456789",
        "registration_number": "HRB 12345",
        "postal_code": "67346",
        "city": "Speyer",
        "contact_emails": ["info@example.de"],
        "contact_phones": ["+49 6232 11111"],
        "shipping_carriers": ["DHL"],
        "fulfillment_signals": {"self_fulfillment_hint": True},
        "estimated_sku_bucket": "small_26_250",
    }

    cases = [
        ({"domain_lifecycle_status": "excluded"}, "domain_excluded_or_blocked"),
        ({"domain_lifecycle_status": "blocked"}, "domain_excluded_or_blocked"),
        ({"has_active_exclusion": True}, "active_domain_exclusion"),
        ({"is_ecommerce_shop": False}, "not_ecommerce_shop"),
        ({"is_german_relevant": False}, "not_german_relevant"),
    ]

    for overrides, expected_reason in cases:
        res = evaluate_icp_score(ScoringInput(**{**base_kwargs, **overrides}))
        assert res.tier == "disqualified"
        assert res.total_score == Decimal("0.00")
        assert res.is_qualified_lead is False
        assert expected_reason in res.disqualification_reasons
        assert all(score == 0.0 for score in res.dimension_scores.values())
