from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.domain_registry.hosted_platforms import WebEntityType
from app.domain_registry.normalizer import normalize_url

DEFAULT_CACHE_TTL_DAYS = 30


@dataclass(frozen=True)
class NormalizedShopTarget:
    domain: str
    registrable_domain: str
    canonical_host: str
    canonical_url: str
    top_level_domain: str
    entity_type: WebEntityType
    platform_hint: str | None


def normalize_shop_domain(raw_input: str) -> NormalizedShopTarget:
    """
    Normalisiert eine beliebige Domain oder URL auf den eindeutigen global_shops-Schlüssel:
    - Standard-Websites: registrable_domain ("www.Beispiel.de/shop" -> "beispiel.de")
    - Hosted-Shops: canonical_host ("brand-x.myshopify.com/products" -> "brand-x.myshopify.com")
    """
    norm = normalize_url(raw_input)
    canonical_domain = (
        norm.canonical_host.lower()
        if norm.entity_type == "hosted_shop"
        else norm.registrable_domain.lower()
    )
    return NormalizedShopTarget(
        domain=canonical_domain,
        registrable_domain=norm.registrable_domain.lower(),
        canonical_host=norm.canonical_host.lower(),
        canonical_url=norm.canonical_url,
        top_level_domain=norm.top_level_domain.lower(),
        entity_type=norm.entity_type,
        platform_hint=norm.platform,
    )


def is_timestamp_fresh(
    fetched_at: datetime | None,
    *,
    now: datetime | None = None,
    ttl_days: int = DEFAULT_CACHE_TTL_DAYS,
) -> bool:
    if fetched_at is None:
        return False
    ref_now = now or datetime.now(timezone.utc)
    aware_ts = (
        fetched_at.replace(tzinfo=timezone.utc)
        if fetched_at.tzinfo is None
        else fetched_at
    )
    return aware_ts > (ref_now - timedelta(days=ttl_days))
