from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import math

DEFAULT_SEARCH_INTENTS: tuple[str, ...] = (
    "Onlineshop",
    "online kaufen",
    "Shop",
)


@dataclass(frozen=True)
class QueryTemplateSpec:
    query_text: str
    category: str | None
    region: str | None
    intent: str | None
    country_code: str
    language_code: str
    search_engine: str


@dataclass(frozen=True)
class DiscoveryQueryKPIs:
    cost_per_discovered_domain: Decimal | None
    cost_per_new_domain: Decimal | None
    cost_per_detected_shop: Decimal | None
    cost_per_qualified_lead: Decimal | None
    new_domain_yield_per_100_results: Decimal | None


def normalize_query_text(raw_query: str) -> str:
    tokens = raw_query.strip().split()
    normalized = " ".join(tokens)
    if not normalized:
        raise ValueError("Suchanfrage (query_text) darf nicht leer sein.")
    return normalized


def build_query_text(
    *,
    category: str,
    region: str | None = None,
    intent: str | None = "Onlineshop",
) -> str:
    parts = [category.strip()]
    if region and region.strip():
        parts.append(region.strip())
    if intent and intent.strip():
        parts.append(intent.strip())
    return normalize_query_text(" ".join(parts))


def generate_query_combinations(
    *,
    categories: list[str],
    regions: list[str],
    intents: list[str] | None = None,
    country_code: str = "DE",
    language_code: str = "de",
    search_engine: str = "google",
) -> list[QueryTemplateSpec]:
    """
    Erzeugt systematische Suchraum-Kombinationen aus:
    Produktkategorie x Region x Suchintention x Sprache.
    """
    clean_categories = [c.strip() for c in categories if c and c.strip()]
    clean_regions = [r.strip() for r in regions if r and r.strip()]
    clean_intents = [
        i.strip()
        for i in (intents if intents is not None else list(DEFAULT_SEARCH_INTENTS))
        if i and i.strip()
    ]

    if not clean_categories:
        raise ValueError("Mindestens eine Produktkategorie muss angegeben werden.")
    if not clean_regions:
        raise ValueError("Mindestens eine Region muss angegeben werden.")
    if not clean_intents:
        raise ValueError("Mindestens eine Suchintention muss angegeben werden.")

    seen_texts: set[str] = set()
    specs: list[QueryTemplateSpec] = []

    for category in clean_categories:
        for region in clean_regions:
            for intent in clean_intents:
                q_text = build_query_text(category=category, region=region, intent=intent)
                dedup_key = q_text.lower()
                if dedup_key in seen_texts:
                    continue
                seen_texts.add(dedup_key)
                specs.append(
                    QueryTemplateSpec(
                        query_text=q_text,
                        category=category,
                        region=region,
                        intent=intent,
                        country_code=country_code.strip().upper(),
                        language_code=language_code.strip().lower(),
                        search_engine=search_engine.strip().lower(),
                    )
                )
    return specs


def generate_campaign_specs(
    *,
    categories: list[str],
    regions: list[str] | None = None,
    intents: list[str] | None = None,
    country_code: str = "DE",
    language_code: str = "de",
    search_engine: str = "google",
) -> list[QueryTemplateSpec]:
    """
    Erzeugt Suchanfragen für eine Ein-Klick-Discovery-Kampagne.
    Leere Regionen erzeugen bundesweite Queries (ohne Ortszusatz) für maximale Shop-Treffer.
    """
    clean_categories = [c.strip() for c in categories if c and c.strip()]
    clean_regions = [r.strip() for r in (regions or []) if r and r.strip()]
    effective_regions: list[str | None] = list(clean_regions) if clean_regions else [None]
    clean_intents = [
        i.strip()
        for i in (intents if intents is not None else ["Onlineshop"])
        if i and i.strip()
    ]

    if not clean_categories:
        raise ValueError("Mindestens eine Produktkategorie muss angegeben werden.")
    if not clean_intents:
        raise ValueError("Mindestens eine Suchintention muss angegeben werden.")

    seen_texts: set[str] = set()
    specs: list[QueryTemplateSpec] = []

    for category in clean_categories:
        for region in effective_regions:
            for intent in clean_intents:
                q_text = build_query_text(category=category, region=region, intent=intent)
                dedup_key = q_text.lower()
                if dedup_key in seen_texts:
                    continue
                seen_texts.add(dedup_key)
                specs.append(
                    QueryTemplateSpec(
                        query_text=q_text,
                        category=category,
                        region=region,
                        intent=intent,
                        country_code=country_code.strip().upper(),
                        language_code=language_code.strip().lower(),
                        search_engine=search_engine.strip().lower(),
                    )
                )
    return specs


def estimate_dataforseo_cost_usd(*, query_count: int, depth: int) -> Decimal:
    """
    Schätzt die DataForSEO Google Organic Live Advanced Kosten in USD:
    Basispreis $0.0020 für bis zu 10 Ergebnisse + $0.0015 je weitere angefangene 10 Ergebnisse.
    """
    if query_count <= 0:
        return Decimal("0.0000")
    pages = max(1, math.ceil(max(1, depth) / 10))
    cost_per_query = Decimal("0.0020") + Decimal(pages - 1) * Decimal("0.0015")
    return (cost_per_query * Decimal(query_count)).quantize(
        Decimal("0.0001"),
        rounding=ROUND_HALF_UP,
    )


def compute_query_hash(
    *,
    provider_code: str,
    query_text: str,
    country_code: str | None = "DE",
    language_code: str | None = "de",
    location_parameter: str | None = None,
    search_engine: str | None = "google",
) -> str:
    """
    Bildet einen deterministischen SHA-256-Hash (64 Hex-Zeichen) zur Vermeidung
    doppelter Discovery-Queries pro Provider.
    """
    canonical_payload = {
        "provider": provider_code.strip().lower(),
        "query": normalize_query_text(query_text).lower(),
        "country_code": country_code.strip().upper() if country_code else None,
        "language_code": language_code.strip().lower() if language_code else None,
        "location_parameter": location_parameter.strip().lower() if location_parameter else None,
        "search_engine": search_engine.strip().lower() if search_engine else "google",
    }
    serialized = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _safe_divide_cost(total_cost: Decimal, denominator: int) -> Decimal | None:
    if denominator <= 0:
        return None
    return (total_cost / Decimal(denominator)).quantize(
        Decimal("0.0001"),
        rounding=ROUND_HALF_UP,
    )


def compute_query_kpis(
    *,
    total_cost: Decimal,
    total_results: int,
    total_domains: int,
    total_new_domains: int,
    total_shops: int,
    total_qualified_leads: int,
) -> DiscoveryQueryKPIs:
    yield_per_100: Decimal | None = None
    if total_results > 0:
        yield_per_100 = (
            (Decimal(total_new_domains) / Decimal(total_results)) * Decimal(100)
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return DiscoveryQueryKPIs(
        cost_per_discovered_domain=_safe_divide_cost(total_cost, total_domains),
        cost_per_new_domain=_safe_divide_cost(total_cost, total_new_domains),
        cost_per_detected_shop=_safe_divide_cost(total_cost, total_shops),
        cost_per_qualified_lead=_safe_divide_cost(total_cost, total_qualified_leads),
        new_domain_yield_per_100_results=yield_per_100,
    )