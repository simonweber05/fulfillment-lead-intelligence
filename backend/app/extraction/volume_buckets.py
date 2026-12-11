def sku_count_to_bucket(sku_count: int | None) -> str:
    if sku_count is None or sku_count <= 0:
        return "unknown"
    if sku_count <= 25:
        return "micro_1_25"
    if sku_count <= 250:
        return "small_26_250"
    if sku_count <= 2500:
        return "medium_251_2500"
    return "large_2500_plus"


def volume_to_range(daily_volume: int) -> str:
    if daily_volume < 10:
        return "0-10"
    if daily_volume < 25:
        return "10-25"
    if daily_volume < 50:
        return "25-50"
    if daily_volume < 100:
        return "50-100"
    return "100+"


def monthly_orders_to_range(monthly_orders: int) -> str:
    if monthly_orders < 500:
        return "under_500"
    if monthly_orders <= 1500:
        return "500_1500"
    if monthly_orders <= 4000:
        return "1500_4000"
    return "4000_plus"
