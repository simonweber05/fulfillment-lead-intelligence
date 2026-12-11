from app.scoring.types import ScoringInput

MONTHLY_BRACKET_ORDER: tuple[str, ...] = (
    "under_500",
    "500_1500",
    "1500_4000",
    "4000_plus",
)

MONTHLY_BRACKET_LABELS: dict[str, str] = {
    "under_500": "unter 500/Monat",
    "500_1500": "500–1.500/Monat",
    "1500_4000": "1.500–4.000/Monat",
    "4000_plus": "4.000+/Monat",
}

MONTHLY_BRACKET_BOUNDS: dict[str, tuple[int, int]] = {
    "under_500": (1, 499),
    "500_1500": (500, 1500),
    "1500_4000": (1501, 4000),
    "4000_plus": (4001, 15000),
}

MONTHLY_BRACKET_MIDPOINTS: dict[str, int] = {
    "under_500": 250,
    "500_1500": 1000,
    "1500_4000": 2500,
    "4000_plus": 5000,
}


def resolve_monthly_order_bracket(data: ScoringInput) -> tuple[str, str, int | None]:
    if data.estimated_monthly_orders is not None and data.estimated_monthly_orders > 0:
        mo = int(data.estimated_monthly_orders)
        if mo < 500:
            return "under_500", "verified", mo
        if mo <= 1500:
            return "500_1500", "verified", mo
        if mo <= 4000:
            return "1500_4000", "verified", mo
        return "4000_plus", "verified", mo

    if data.daily_parcel_volume is not None and data.daily_parcel_volume > 0:
        mo = int(data.daily_parcel_volume) * 22
        if mo < 500:
            return "under_500", "verified", mo
        if mo <= 1500:
            return "500_1500", "verified", mo
        if mo <= 4000:
            return "1500_4000", "verified", mo
        return "4000_plus", "verified", mo

    raw_range = (data.monthly_order_range or "unknown").strip()
    if raw_range in MONTHLY_BRACKET_LABELS:
        ev = (data.monthly_order_evidence_type or "estimated").strip().lower()
        return raw_range, ev if ev != "unknown" else "estimated", None

    legacy_map = {
        "0-10": "under_500",
        "10-25": "under_500",
        "25-50": "500_1500",
        "50-100": "1500_4000",
        "100+": "1500_4000",
    }
    if data.parcel_volume_range in legacy_map:
        ev = (data.parcel_volume_evidence_type or "estimated").strip().lower()
        return legacy_map[data.parcel_volume_range], ev if ev != "unknown" else "estimated", None

    return "unknown", "unknown", None


def compute_range_proximity(value: float, low: float, high: float) -> float:
    """
    Liefert 1.0, wenn `value` im Zielbereich [low, high] liegt,
    und fällt stufenlos ab, je weiter `value` außerhalb liegt.
    """
    if value <= 0.0:
        return 0.0
    if low <= value <= high:
        return 1.0
    if value < low:
        return max(0.05, min(1.0, value / max(1.0, low)))
    return max(0.05, min(1.0, high / value))


def compute_order_bracket_proximity(
    *,
    resolved_monthly_orders: int | None,
    order_bracket: str,
    selected_brackets: set[str],
) -> float:
    if not selected_brackets or order_bracket == "unknown":
        return 0.0
    if order_bracket in selected_brackets:
        return 1.0

    effective_orders = float(
        resolved_monthly_orders
        if resolved_monthly_orders is not None
        else MONTHLY_BRACKET_MIDPOINTS.get(order_bracket, 0)
    )
    if effective_orders <= 0.0:
        return 0.0

    best = 0.0
    for sel in selected_brackets:
        bounds = MONTHLY_BRACKET_BOUNDS.get(sel)
        if bounds is None:
            continue
        prox = compute_range_proximity(effective_orders, float(bounds[0]), float(bounds[1]))
        if prox > best:
            best = prox
    return best
