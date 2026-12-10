from decimal import Decimal

from app.scoring.revenue import calculate_revenue_potential


def test_calculates_exact_monthly_service_revenue_from_daily_parcels() -> None:
    est = calculate_revenue_potential(
        daily_parcel_volume=30,
        parcel_volume_range="25-50",
        working_days_per_month=22,
        pick_pack_fee_eur=Decimal("2.50"),
        monthly_storage_fee_eur=Decimal("30.00"),
        monthly_base_fee_eur=Decimal("0.00"),
        target_monthly_revenue_eur=Decimal("2500.00"),
    )
    assert est.estimated_monthly_parcels == 660
    assert est.estimated_monthly_revenue_eur == Decimal("1680.00")
    assert est.revenue_potential_score == Decimal("67.20")
    assert est.breakdown["status"] == "calculated"
    assert est.breakdown["volume_source"] == "daily_parcel_volume"


def test_calculates_revenue_from_range_midpoint_and_returns_none_for_unknown() -> None:
    est_range = calculate_revenue_potential(
        daily_parcel_volume=None,
        parcel_volume_range="50-100",
        working_days_per_month=22,
        pick_pack_fee_eur=Decimal("2.50"),
        monthly_storage_fee_eur=Decimal("50.00"),
        monthly_base_fee_eur=Decimal("100.00"),
        target_monthly_revenue_eur=Decimal("2500.00"),
    )
    # Midpoint 75 * 22 = 1650 * 2.50 + 50 + 100 = 4275.00 -> score capped at 100
    assert est_range.estimated_monthly_parcels == 1650
    assert est_range.estimated_monthly_revenue_eur == Decimal("4275.00")
    assert est_range.revenue_potential_score == Decimal("100.00")

    est_unknown = calculate_revenue_potential(
        daily_parcel_volume=None,
        parcel_volume_range="unknown",
    )
    assert est_unknown.estimated_monthly_parcels is None
    assert est_unknown.estimated_monthly_revenue_eur is None
    assert est_unknown.revenue_potential_score == Decimal("0.00")
    assert est_unknown.breakdown["status"] == "insufficient_volume_data"
