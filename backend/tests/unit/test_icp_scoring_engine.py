from decimal import Decimal

from pydantic import ValidationError
import pytest

from app.scoring.engine import SCORING_VERSION, ScoringInput, evaluate_icp_score
from app.scoring.icp_profile import (
    FitWeightsConfig,
    IcpProfileConfig,
    TierThresholdsConfig,
)


def test_scores_ideal_icp_shop_as_tier_a_qualified_lead() -> None:
    inp = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.950"),
        detected_platform="shopify",
        is_german_relevant=True,
        legal_form="GmbH",
        vat_id="DE123456789",
        registration_number="HRB 12345",
        postal_code="67346",
        city="Speyer",
        contact_emails=["info@pfalz-shop.de"],
        contact_phones=["+49 6232 12345"],
        decision_makers=[{"name": "Max Mustermann", "role": "Geschäftsführer"}],
        shipping_carriers=["DHL", "DPD", "GLS"],
        fulfillment_signals={
            "self_fulfillment_hint": True,
            "fast_dispatch_hint": True,
            "international_shipping": True,
            "free_shipping_threshold_eur": 49.0,
        },
        fulfillment_status="self_fulfilled",
        fulfillment_status_evidence_type="verified",
        daily_parcel_volume=35,
        parcel_volume_range="25-50",
        parcel_volume_evidence_type="verified",
        estimated_monthly_orders=1000,
        monthly_order_range="500_1500",
        monthly_order_evidence_type="verified",
        estimated_sku_count=180,
        sku_count_evidence_type="verified",
        warehouse_type="own_warehouse",
        return_process="inhouse",
        marketplaces=["Amazon", "eBay"],
        growth_signals=[
            {"key": "hiring_logistics", "label": "Sucht Lager-/Versandpersonal"},
            {"key": "b2b_wholesale", "label": "B2B-Kanal"},
        ],
        estimated_sku_bucket="small_26_250",
    )

    result = evaluate_icp_score(inp)
    assert result.scoring_version == SCORING_VERSION
    assert result.fit_score == Decimal("100.00")
    assert result.intent_score == Decimal("100.00")
    assert result.confidence_score >= Decimal("95.00")
    assert result.total_score >= Decimal("95.00")
    assert result.tier == "A"
    assert result.is_qualified_lead is True
    assert result.lead_type == "new_fulfillment"
    assert result.disqualification_reasons == []
    assert "Priorität A" in result.sales_recommendation
    assert result.dimension_scores == {
        "outsourcing_potential": 20.0,
        "shipping_volume": 35.0,
        "product_storage_fit": 25.0,
        "geographic_fit": 10.0,
        "growth_potential": 5.0,
        "decision_maker_reachability": 5.0,
    }


def test_missing_data_never_earns_positive_points_and_distinguishes_switch_leads() -> None:
    # 1. Shop ohne Fulfillment-, Volumen-, Plattform- und Wachstumsdaten -> kein Tier A/B
    sparse_shop = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.850"),
        detected_platform=None,
        is_german_relevant=True,
        legal_form=None,
        vat_id=None,
        registration_number=None,
        postal_code=None,
        city=None,
        contact_emails=[],
        contact_phones=[],
        shipping_carriers=["DHL"],
        fulfillment_signals={},
        fulfillment_status="unknown",
        fulfillment_status_evidence_type="unknown",
        parcel_volume_range="unknown",
        parcel_volume_evidence_type="unknown",
        estimated_sku_bucket="unknown",
    )
    sparse_res = evaluate_icp_score(sparse_shop)
    assert sparse_res.dimension_scores["outsourcing_potential"] == 0.0
    assert sparse_res.dimension_scores["shipping_volume"] == 0.0
    assert sparse_res.dimension_scores["product_storage_fit"] == 0.0
    assert sparse_res.dimension_scores["growth_potential"] == 0.0
    assert sparse_res.dimension_scores["decision_maker_reachability"] == 0.0
    assert sparse_res.lead_type == "unknown"
    assert sparse_res.tier == "D"
    assert sparse_res.is_qualified_lead is False
    assert sparse_res.confidence_score < Decimal("40.00")

    # 2. Bestehender 3PL-Kunde mit Wechsel-Indizien -> lead_type = fulfillment_switch
    switch_shop = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.920"),
        detected_platform="shopware",
        is_german_relevant=True,
        legal_form="GmbH",
        vat_id="DE999888777",
        registration_number="HRB 54321",
        postal_code="68161",
        city="Mannheim",
        contact_emails=["logistik@switch-shop.de"],
        contact_phones=["+49 621 99999"],
        decision_makers=[{"name": "Lisa Weber", "role": "Geschäftsführerin"}],
        shipping_carriers=["DHL", "DPD"],
        fulfillment_signals={"external_3pl_hint": True, "international_shipping": True},
        fulfillment_status="3pl",
        fulfillment_status_evidence_type="verified",
        parcel_volume_range="50-100",
        parcel_volume_evidence_type="estimated",
        warehouse_type="external",
        marketplaces=["Amazon", "Kaufland"],
        growth_signals=[{"key": "international_expansion", "label": "International"}],
        estimated_sku_bucket="medium_251_2500",
    )
    switch_res = evaluate_icp_score(switch_shop)
    assert switch_res.lead_type == "fulfillment_switch"
    assert switch_res.fit_score > Decimal("50.00")
    assert switch_res.intent_score >= Decimal("50.00")
    assert "Fulfillment Switch" in switch_res.sales_recommendation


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
        "fulfillment_status": "self_fulfilled",
        "fulfillment_status_evidence_type": "verified",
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
        assert res.fit_score == Decimal("0.00")
        assert res.intent_score == Decimal("0.00")
        assert res.confidence_score == Decimal("0.00")
        assert res.is_qualified_lead is False
        assert expected_reason in res.disqualification_reasons
        assert all(score == 0.0 for score in res.dimension_scores.values())


def test_custom_icp_profile_config_changes_scoring_without_code_changes() -> None:
    sample = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.900"),
        detected_platform="magento",
        is_german_relevant=True,
        legal_form="GmbH",
        vat_id="DE123456789",
        registration_number=None,
        postal_code="80331",
        city="München",
        contact_emails=["info@munich-shop.de"],
        contact_phones=[],
        shipping_carriers=["DHL"],
        fulfillment_signals={"self_fulfillment_hint": True},
        fulfillment_status="self_fulfilled",
        fulfillment_status_evidence_type="verified",
        estimated_sku_bucket="small_26_250",
    )

    default_res = evaluate_icp_score(sample)

    custom_profile = IcpProfileConfig(
        regional_postal_prefixes=["80", "81"],
        core_wms_platforms=["magento", "shopify"],
        fit_weights=FitWeightsConfig(
            outsourcing_potential=25.0,
            shipping_volume=20.0,
            product_storage_fit=25.0,
            geographic_fit=20.0,
            growth_potential=5.0,
            decision_maker_reachability=5.0,
        ),
        tier_thresholds=TierThresholdsConfig(
            tier_a_min=85.0,
            tier_b_min=70.0,
            tier_c_min=50.0,
        ),
    )
    custom_res = evaluate_icp_score(sample, profile_config=custom_profile)

    assert custom_res.dimension_scores["product_storage_fit"] > default_res.dimension_scores[
        "product_storage_fit"
    ]
    assert custom_res.dimension_scores["geographic_fit"] > default_res.dimension_scores[
        "geographic_fit"
    ]
    assert custom_res.fit_score > default_res.fit_score

    # Wählbare Bestell-Korridore: unter_500 auswählen -> Shop mit 300 Best./Monat bekommt volle 35 Pkt.
    small_order_shop = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.900"),
        detected_platform="shopify",
        is_german_relevant=True,
        legal_form="GmbH",
        vat_id="DE123456789",
        registration_number=None,
        postal_code="67346",
        city="Speyer",
        estimated_monthly_orders=300,
        monthly_order_range="under_500",
        monthly_order_evidence_type="verified",
        estimated_sku_count=120,
        sku_count_evidence_type="verified",
    )
    under_500_profile = IcpProfileConfig(target_monthly_order_brackets=["under_500"])
    large_only_profile = IcpProfileConfig(target_monthly_order_brackets=["4000_plus"])
    res_under = evaluate_icp_score(small_order_shop, profile_config=under_500_profile)
    res_large = evaluate_icp_score(small_order_shop, profile_config=large_only_profile)
    assert res_under.dimension_scores["shipping_volume"] == 35.0
    assert res_under.dimension_scores["product_storage_fit"] == 25.0
    assert res_under.fit_score > res_large.fit_score

    # Stufenlose Nähe: 450 Best./Monat liegt näher an 500–1500 als 150 Best./Monat
    near_shop = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.900"),
        detected_platform="shopify",
        is_german_relevant=True,
        legal_form="GmbH",
        vat_id="DE123456789",
        registration_number=None,
        postal_code="67346",
        city="Speyer",
        estimated_monthly_orders=450,
        monthly_order_range="under_500",
        monthly_order_evidence_type="verified",
        estimated_sku_count=600,
        sku_count_evidence_type="verified",
    )
    far_shop = ScoringInput(
        domain_lifecycle_status="active",
        has_active_exclusion=False,
        is_ecommerce_shop=True,
        shop_confidence=Decimal("0.900"),
        detected_platform="shopify",
        is_german_relevant=True,
        legal_form="GmbH",
        vat_id="DE123456789",
        registration_number=None,
        postal_code="67346",
        city="Speyer",
        estimated_monthly_orders=150,
        monthly_order_range="under_500",
        monthly_order_evidence_type="verified",
        estimated_sku_count=2000,
        sku_count_evidence_type="verified",
    )
    mid_profile = IcpProfileConfig(
        target_monthly_order_brackets=["500_1500"],
        min_sku_count=20,
        max_sku_count=500,
    )
    res_near = evaluate_icp_score(near_shop, profile_config=mid_profile)
    res_far = evaluate_icp_score(far_shop, profile_config=mid_profile)
    assert res_near.dimension_scores["shipping_volume"] > res_far.dimension_scores["shipping_volume"]
    assert res_near.dimension_scores["product_storage_fit"] > res_far.dimension_scores["product_storage_fit"]
    assert res_near.fit_score > res_far.fit_score

    with pytest.raises(ValidationError):
        FitWeightsConfig(
            outsourcing_potential=50.0,
            shipping_volume=50.0,
            product_storage_fit=10.0,
            geographic_fit=0.0,
            growth_potential=0.0,
            decision_maker_reachability=0.0,
        )
