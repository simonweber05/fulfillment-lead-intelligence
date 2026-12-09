from decimal import Decimal

import pytest

from app.discovery.query_engine import (
    build_query_text,
    compute_query_hash,
    compute_query_kpis,
    estimate_dataforseo_cost_usd,
    generate_campaign_specs,
    generate_query_combinations,
)


def test_query_hash_is_deterministic_across_whitespace_and_case() -> None:
    hash_a = compute_query_hash(
        provider_code="DataForSEO",
        query_text="  Naturkosmetik   Mannheim  Onlineshop ",
        country_code="de",
        language_code="DE",
    )
    hash_b = compute_query_hash(
        provider_code="dataforseo",
        query_text="naturkosmetik mannheim onlineshop",
        country_code="DE",
        language_code="de",
    )
    hash_different_region = compute_query_hash(
        provider_code="dataforseo",
        query_text="naturkosmetik heidelberg onlineshop",
        country_code="DE",
        language_code="de",
    )

    assert len(hash_a) == 64
    assert hash_a == hash_b
    assert hash_a != hash_different_region


def test_generate_query_combinations_builds_cartesian_product() -> None:
    specs = generate_query_combinations(
        categories=["Naturkosmetik", "Kerzen"],
        regions=["Mannheim", "Speyer"],
        intents=["Onlineshop", "online kaufen"],
    )

    assert len(specs) == 8
    assert specs[0].query_text == "Naturkosmetik Mannheim Onlineshop"
    assert specs[0].category == "Naturkosmetik"
    assert specs[0].region == "Mannheim"
    assert specs[0].intent == "Onlineshop"
    assert build_query_text(category="Tierbedarf", region="Hessen", intent="Shop") == (
        "Tierbedarf Hessen Shop"
    )


def test_generate_query_combinations_rejects_empty_dimensions() -> None:
    with pytest.raises(ValueError):
        generate_query_combinations(categories=[], regions=["Speyer"])


def test_compute_query_kpis_calculates_costs_and_yield() -> None:
    kpis = compute_query_kpis(
        total_cost=Decimal("0.012000"),
        total_results=20,
        total_domains=10,
        total_new_domains=4,
        total_shops=2,
        total_qualified_leads=1,
    )

    assert kpis.cost_per_discovered_domain == Decimal("0.0012")
    assert kpis.cost_per_new_domain == Decimal("0.0030")
    assert kpis.cost_per_detected_shop == Decimal("0.0060")
    assert kpis.cost_per_qualified_lead == Decimal("0.0120")
    assert kpis.new_domain_yield_per_100_results == Decimal("20.00")


def test_compute_query_kpis_handles_zero_denominators() -> None:
    kpis = compute_query_kpis(
        total_cost=Decimal("0.005000"),
        total_results=0,
        total_domains=0,
        total_new_domains=0,
        total_shops=0,
        total_qualified_leads=0,
    )

    assert kpis.cost_per_discovered_domain is None
    assert kpis.cost_per_new_domain is None
    assert kpis.cost_per_detected_shop is None
    assert kpis.cost_per_qualified_lead is None
    assert kpis.new_domain_yield_per_100_results is None


def test_generate_campaign_specs_supports_nationwide_empty_regions_and_cost_estimation() -> None:
    nationwide = generate_campaign_specs(
        categories=["Naturkosmetik", "Kaffee & Tee"],
        regions=[],
        intents=["Onlineshop"],
    )
    assert [s.query_text for s in nationwide] == [
        "Naturkosmetik Onlineshop",
        "Kaffee & Tee Onlineshop",
    ]
    assert all(s.region is None for s in nationwide)

    assert estimate_dataforseo_cost_usd(query_count=0, depth=50) == Decimal("0.0000")
    assert estimate_dataforseo_cost_usd(query_count=1, depth=10) == Decimal("0.0020")
    assert estimate_dataforseo_cost_usd(query_count=10, depth=50) == Decimal("0.0800")
    assert estimate_dataforseo_cost_usd(query_count=1, depth=100) == Decimal("0.0155")
