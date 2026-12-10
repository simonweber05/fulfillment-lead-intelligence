from dataclasses import dataclass, field
from decimal import Decimal
import re

from app.extraction.types import EvidenceDraft, EvidenceType, PageSnapshotInput

CARRIER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("DHL", re.compile(r"\b(DHL(?:\s+Paket|\s+Express|\s+Warenpost)?)\b", re.IGNORECASE)),
    ("Deutsche Post", re.compile(r"\b(Deutsche\s+Post)\b", re.IGNORECASE)),
    ("DPD", re.compile(r"\b(DPD)\b")),
    ("Hermes", re.compile(r"\b(Hermes)\b")),
    ("GLS", re.compile(r"\b(GLS)\b")),
    ("UPS", re.compile(r"\b(UPS)\b")),
    ("FedEx", re.compile(r"\b(FedEx)\b", re.IGNORECASE)),
)

FULFILLMENT_RULES: tuple[tuple[str, Decimal, re.Pattern[str]], ...] = (
    (
        "self_fulfillment_hint",
        Decimal("0.880"),
        re.compile(
            r"(aus\s+unserem\s+eigenen\s+lager|eigenlager|in\s+unserem\s+eigenen\s+lager|"
            r"aus\s+unserer\s+manufaktur|von\s+hand\s+verpackt|liebevoll\s+von\s+hand\s+gepackt|"
            r"direkt\s+aus\s+unserem\s+lager|versenden\s+wir\s+selbst|versand\s+direkt\s+ab\s+werk|"
            r"abholung\s+in\s+unserem\s+lager|selbstabholung\s+vor\s+ort)",
            re.IGNORECASE,
        ),
    ),
    (
        "external_3pl_hint",
        Decimal("0.880"),
        re.compile(
            r"(fulfillment[- ]?partner|fulfillment[- ]?dienstleister|logistikpartner|"
            r"versand\s+durch\s+amazon|amazon\s+fba|externes\s+logistikzentrum|"
            r"fulfillment\s+by\s+[a-z0-9äöüß-]+|\b3pl\b|"
            r"\b(?:warehousing1|alaiko|fiege\s+fulfillment|arvato\s+supply\s+chain|"
            r"dhl\s+fulfillment|jtl[- ]?ffn)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "fast_dispatch_hint",
        Decimal("0.800"),
        re.compile(
            r"(versand\s+innerhalb\s+von\s+24\s*h|noch\s+heute\s+versendet|"
            r"lieferzeit\s*1\s*[-–]\s*2\s*werktage|same[- ]?day[- ]?versand|"
            r"am\s+selben\s+tag\s+versendet)",
            re.IGNORECASE,
        ),
    ),
    (
        "international_shipping",
        Decimal("0.820"),
        re.compile(
            r"(eu[- ]?weiter\s+versand|weltweiter\s+versand|"
            r"lieferung\s+nach\s+österreich\s+und\s+in\s+die\s+schweiz|"
            r"versand\s+in\s+(?:die\s+gesamte\s+eu|über\s+\d+\s+länder))",
            re.IGNORECASE,
        ),
    ),
)

WAREHOUSE_OWN_PATTERN = re.compile(
    r"(eigenes\s+lager|eigenlager|aus\s+unserem\s+lager|lagerverkauf|ab\s+werk|"
    r"lagerhalle|versandlager)",
    re.IGNORECASE,
)

WAREHOUSE_HOME_PATTERN = re.compile(
    r"(aus\s+unserer\s+manufaktur|aus\s+unserem\s+atelier|aus\s+unserer\s+werkstatt|"
    r"kleine\s+manufaktur|von\s+hand\s+verpackt)",
    re.IGNORECASE,
)

RETURN_EXTERNAL_PATTERN = re.compile(
    r"(retourenzentrum|rücksendung\s+an\s+unseren?\s+(?:logistik|fulfillment)[- ]?partner|"
    r"retourenadresse\s*:?\s*[^.\n]{0,60}(?:logistik|fulfillment|gmbh\s+c/o|c/o))",
    re.IGNORECASE,
)

RETURN_INHOUSE_PATTERN = re.compile(
    r"(rücksendung(?:en)?\s+(?:bitte\s+)?an\s+(?:unsere\s+(?:firmen)?adresse|unser\s+lager|uns\s+zurück)|"
    r"retoure(?:n)?\s+(?:bitte\s+)?direkt\s+an\s+uns|"
    r"senden\s+sie\s+die\s+ware\s+an\s+uns\s+zurück)",
    re.IGNORECASE,
)

MARKETPLACE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Amazon",
        re.compile(
            r"(amazon\.de/(?:shops|stores|dp|s\?)|auch\s+auf\s+amazon|amazon\s+brand\s+store)",
            re.IGNORECASE,
        ),
    ),
    ("eBay", re.compile(r"(ebay\.de/(?:str|usr|itm)|unser\s+ebay[- ]?shop)", re.IGNORECASE)),
    ("Kaufland", re.compile(r"(kaufland\.de/(?:product|s/)|auch\s+auf\s+kaufland)", re.IGNORECASE)),
    ("Etsy", re.compile(r"(etsy\.com/(?:de/)?shop/|auch\s+auf\s+etsy)", re.IGNORECASE)),
    ("OTTO", re.compile(r"(otto\.de/shops/|auch\s+auf\s+otto\.de)", re.IGNORECASE)),
    ("Galaxus", re.compile(r"(galaxus\.(?:de|ch)/|auch\s+bei\s+galaxus)", re.IGNORECASE)),
    ("Zalando", re.compile(r"(zalando\.de/|auch\s+auf\s+zalando)", re.IGNORECASE)),
)

GROWTH_SIGNAL_RULES: tuple[tuple[str, str, Decimal, re.Pattern[str]], ...] = (
    (
        "hiring_logistics",
        "Sucht Lager-/Versandpersonal",
        Decimal("0.900"),
        re.compile(
            r"\b(lagermitarbeiter(?:in)?|kommissionierer(?:in)?|versandmitarbeiter(?:in)?|"
            r"lagerlogistik(?:er)?|packer(?:in)?\s+gesucht|mitarbeiter(?:in)?\s+(?:im\s+)?lager|"
            r"fulfillment[- ]?manager(?:in)?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "hiring_general",
        "Aktive Stellenangebote / Teamwachstum",
        Decimal("0.820"),
        re.compile(
            r"(wir\s+stellen\s+ein|offene\s+stellen|verstärkung\s+für\s+unser\s+team|"
            r"werde\s+teil\s+unseres\s+teams|aktuelle\s+stellenangebote)",
            re.IGNORECASE,
        ),
    ),
    (
        "b2b_wholesale",
        "B2B- / Großhandelskanal vorhanden",
        Decimal("0.840"),
        re.compile(
            r"\b(händleranfragen|b2b[- ]?(?:shop|kunden|portal)|großhandel(?:skunden)?|"
            r"wiederverkäufer\s+gesucht)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "international_expansion",
        "Internationaler Versand / Expansion",
        Decimal("0.820"),
        re.compile(
            r"(eu[- ]?weiter\s+versand|weltweiter\s+versand|"
            r"lieferung\s+nach\s+österreich\s+und\s+in\s+die\s+schweiz|"
            r"versand\s+in\s+über\s+\d+\s+länder)",
            re.IGNORECASE,
        ),
    ),
)

FREE_SHIPPING_PATTERN = re.compile(
    r"(?:versandkostenfrei|kostenloser\s+versand)\s+ab\s+(\d{1,3}(?:[,.]\d{2})?)\s*(?:€|eur)",
    re.IGNORECASE,
)

EXPLICIT_DAILY_PARCEL_PATTERN = re.compile(
    r"(?:über|mehr\s+als|rund|ca\.?)\s+(\d{2,5})\s+"
    r"(?:pakete|bestellungen|sendungen)\s+(?:pro\s+tag|täglich|am\s+tag)",
    re.IGNORECASE,
)

EXPLICIT_MONTHLY_ORDER_PATTERN = re.compile(
    r"(?:über|mehr\s+als|rund|ca\.?)\s+(\d{2,6})\s+"
    r"(?:pakete|bestellungen|sendungen)\s+(?:pro\s+monat|monatlich|im\s+monat)",
    re.IGNORECASE,
)

SKU_TEXT_COUNT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:von|aus)\s+(\d{1,5})\s+(?:produkten|artikeln|ergebnissen|products|items)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(\d{2,5})\s+(?:produkte|artikel|products)\s+(?:gefunden|verfügbar|im\s+sortiment|im\s+shop)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:über|mehr\s+als|rund)\s+(\d{2,5})\s+(?:verschiedene\s+)?(?:produkte|artikel|skus)\b",
        re.IGNORECASE,
    ),
    re.compile(r'"numberOfItems"\s*:\s*(\d{1,5})', re.IGNORECASE),
)

UNIQUE_PRODUCT_HREF_PATTERN = re.compile(
    r"""href\s*=\s*["']([^"'?#]*(?:/products/|/produkt/|/product/|/p/|/detail/|/artikel/)[^"'?#]+)["']""",
    re.IGNORECASE,
)

PRODUCT_URL_PATTERN = re.compile(
    r"(/products/|/produkt/|/product/|/p/|/detail/|/artikel/)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FulfillmentExtractionResult:
    shipping_carriers: list[str]
    fulfillment_signals: dict[str, object]
    estimated_sku_bucket: str
    evidences: list[EvidenceDraft]
    fulfillment_status: str = "unknown"
    fulfillment_status_evidence_type: EvidenceType = "unknown"
    daily_parcel_volume: int | None = None
    parcel_volume_range: str = "unknown"
    parcel_volume_evidence_type: EvidenceType = "unknown"
    estimated_sku_count: int | None = None
    sku_count_evidence_type: EvidenceType = "unknown"
    estimated_monthly_orders: int | None = None
    monthly_order_range: str = "unknown"
    monthly_order_evidence_type: EvidenceType = "unknown"
    warehouse_type: str = "unknown"
    return_process: str = "unknown"
    marketplaces: list[str] = field(default_factory=list)
    growth_signals: list[dict[str, str]] = field(default_factory=list)


def _snippet(text: str, match: re.Match[str], radius: int = 45) -> str:
    start = max(0, match.start() - radius)
    end = min(len(text), match.end() + radius)
    return " ".join(text[start:end].split())[:240]


def _sku_count_to_bucket(sku_count: int | None) -> str:
    if sku_count is None or sku_count <= 0:
        return "unknown"
    if sku_count <= 25:
        return "micro_1_25"
    if sku_count <= 250:
        return "small_26_250"
    if sku_count <= 2500:
        return "medium_251_2500"
    return "large_2500_plus"


def _extract_sku_count(
    pages: list[PageSnapshotInput],
    evidences: list[EvidenceDraft],
) -> tuple[int | None, EvidenceType, str]:
    verified_counts: list[int] = []
    unique_product_urls: set[str] = set()
    raw_link_hits = 0

    for page in pages:
        for pat in SKU_TEXT_COUNT_PATTERNS:
            m = pat.search(page.text_content) or pat.search(page.html_snapshot)
            if m:
                val = int(m.group(1))
                if 1 <= val <= 100_000:
                    verified_counts.append(val)
                    src = page.text_content if pat.search(page.text_content) else page.html_snapshot
                    evidences.append(
                        EvidenceDraft(
                            fetched_page_id=page.fetched_page_id,
                            signal_category="catalog_scale",
                            signal_key="sku_count",
                            signal_value=str(val),
                            confidence=Decimal("0.880"),
                            source_url=page.url,
                            page_category=page.page_category,
                            evidence_snippet=_snippet(src, m),
                            evidence_type="verified",
                        )
                    )
                    break

        for href in UNIQUE_PRODUCT_HREF_PATTERN.findall(page.html_snapshot):
            unique_product_urls.add(href.strip().lower())
        raw_link_hits += len(PRODUCT_URL_PATTERN.findall(page.html_snapshot))

    if verified_counts:
        best_verified = max(verified_counts)
        return best_verified, "verified", _sku_count_to_bucket(best_verified)

    if unique_product_urls:
        est_count = len(unique_product_urls)
        # Wenn nur wenige Links auf der Startseite sichtbar waren, konservativ als Untergrenze schätzen
        return est_count, "estimated", _sku_count_to_bucket(est_count)

    if raw_link_hits > 0:
        return raw_link_hits, "estimated", _sku_count_to_bucket(raw_link_hits)

    return None, "unknown", "unknown"


def _volume_to_range(daily_volume: int) -> str:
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


def _estimate_monthly_order_range(
    *,
    explicit_monthly_orders: int | None,
    sku_count: int | None,
    carriers: list[str],
    marketplaces: list[str],
    growth_signal_keys: set[str],
    signals: dict[str, object],
) -> tuple[str, EvidenceType]:
    if explicit_monthly_orders is not None:
        return monthly_orders_to_range(explicit_monthly_orders), "verified"

    # Konservative Schätzung: mindestens 2 unabhängige Skalierungsindizien
    scale_points = 0
    indicator_count = 0

    if sku_count is not None:
        indicator_count += 1
        if sku_count >= 250:
            scale_points += 3
        elif sku_count >= 25:
            scale_points += 2
        else:
            scale_points += 1

    if len(carriers) >= 2:
        scale_points += 2
        indicator_count += 1
    elif len(carriers) == 1:
        scale_points += 1

    if marketplaces:
        scale_points += 2 if len(marketplaces) >= 2 else 1
        indicator_count += 1

    if "hiring_logistics" in growth_signal_keys:
        scale_points += 3
        indicator_count += 1
    elif "hiring_general" in growth_signal_keys or "b2b_wholesale" in growth_signal_keys:
        scale_points += 1
        indicator_count += 1

    if bool(signals.get("fast_dispatch_hint")) or bool(signals.get("international_shipping")):
        scale_points += 1
        indicator_count += 1

    if indicator_count < 2:
        return "unknown", "unknown"

    if scale_points <= 3:
        return "under_500", "estimated"
    if scale_points <= 6:
        return "500_1500", "estimated"
    if scale_points <= 8:
        return "1500_4000", "estimated"
    return "4000_plus", "estimated"


def _estimate_parcel_volume_range(
    *,
    explicit_daily_volume: int | None,
    sku_bucket: str,
    carriers: list[str],
    marketplaces: list[str],
    growth_signal_keys: set[str],
    signals: dict[str, object],
) -> tuple[str, EvidenceType]:
    if explicit_daily_volume is not None:
        return _volume_to_range(explicit_daily_volume), "verified"

    # Konservative Schätzung: mindestens zwei unabhängige Skalierungsindizien erforderlich.
    # Ein einzelner Carrier (z. B. nur DHL) reicht ausdrücklich NICHT für eine Volumenschätzung.
    scale_points = 0
    indicator_count = 0

    if sku_bucket == "micro_1_25":
        scale_points += 1
        indicator_count += 1
    elif sku_bucket == "small_26_250":
        scale_points += 2
        indicator_count += 1
    elif sku_bucket == "medium_251_2500":
        scale_points += 3
        indicator_count += 1

    if len(carriers) >= 2:
        scale_points += 2
        indicator_count += 1
    elif len(carriers) == 1:
        scale_points += 1

    if marketplaces:
        scale_points += 2 if len(marketplaces) >= 2 else 1
        indicator_count += 1

    if "hiring_logistics" in growth_signal_keys:
        scale_points += 3
        indicator_count += 1
    elif "hiring_general" in growth_signal_keys or "b2b_wholesale" in growth_signal_keys:
        scale_points += 1
        indicator_count += 1

    if bool(signals.get("fast_dispatch_hint")) or bool(signals.get("international_shipping")):
        scale_points += 1
        indicator_count += 1

    if indicator_count < 2:
        return "unknown", "unknown"

    if scale_points <= 2:
        return "0-10", "estimated"
    if scale_points <= 4:
        return "10-25", "estimated"
    if scale_points <= 6:
        return "25-50", "estimated"
    if scale_points <= 8:
        return "50-100", "estimated"
    return "100+", "estimated"


def extract_fulfillment_signals(pages: list[PageSnapshotInput]) -> FulfillmentExtractionResult:
    carriers: list[str] = []
    signals: dict[str, object] = {}
    marketplaces: list[str] = []
    growth_signals: list[dict[str, str]] = []
    growth_signal_keys: set[str] = set()
    evidences: list[EvidenceDraft] = []

    warehouse_own_found = False
    warehouse_home_found = False
    return_external_found = False
    return_inhouse_found = False
    explicit_daily_volume: int | None = None
    explicit_monthly_orders: int | None = None

    for page in pages:
        text = page.text_content
        html_and_text = f"{page.html_snapshot}\n{text}"

        for carrier_name, pattern in CARRIER_PATTERNS:
            if carrier_name in carriers:
                continue
            match = pattern.search(text)
            if match:
                carriers.append(carrier_name)
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="shipping_carrier",
                        signal_key=f"carrier_{carrier_name.lower().replace(' ', '_')}",
                        signal_value=carrier_name,
                        confidence=Decimal("0.920"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, match),
                        evidence_type="verified",
                    )
                )

        for sig_key, conf, pattern in FULFILLMENT_RULES:
            if sig_key in signals:
                continue
            match = pattern.search(text)
            if match:
                signals[sig_key] = True
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="fulfillment_indicator",
                        signal_key=sig_key,
                        signal_value=match.group(0).strip(),
                        confidence=conf,
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, match),
                        evidence_type="verified",
                    )
                )

        if "free_shipping_threshold_eur" not in signals:
            m_free = FREE_SHIPPING_PATTERN.search(text)
            if m_free:
                raw_amount = m_free.group(1).replace(",", ".")
                signals["free_shipping_threshold_eur"] = float(raw_amount)
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="fulfillment_indicator",
                        signal_key="free_shipping_threshold_eur",
                        signal_value=raw_amount,
                        confidence=Decimal("0.900"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_free),
                        evidence_type="verified",
                    )
                )

        if not warehouse_own_found:
            m_wh_own = WAREHOUSE_OWN_PATTERN.search(text)
            if m_wh_own:
                warehouse_own_found = True
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="fulfillment_indicator",
                        signal_key="warehouse_own_hint",
                        signal_value=m_wh_own.group(0).strip(),
                        confidence=Decimal("0.850"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_wh_own),
                        evidence_type="verified",
                    )
                )

        if not warehouse_home_found:
            m_wh_home = WAREHOUSE_HOME_PATTERN.search(text)
            if m_wh_home:
                warehouse_home_found = True

        if not return_external_found:
            m_ret_ext = RETURN_EXTERNAL_PATTERN.search(text)
            if m_ret_ext:
                return_external_found = True
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="fulfillment_indicator",
                        signal_key="return_process_external",
                        signal_value=m_ret_ext.group(0).strip(),
                        confidence=Decimal("0.860"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_ret_ext),
                        evidence_type="verified",
                    )
                )

        if not return_inhouse_found:
            m_ret_in = RETURN_INHOUSE_PATTERN.search(text)
            if m_ret_in:
                return_inhouse_found = True
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="fulfillment_indicator",
                        signal_key="return_process_inhouse",
                        signal_value=m_ret_in.group(0).strip(),
                        confidence=Decimal("0.840"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_ret_in),
                        evidence_type="verified",
                    )
                )

        for mp_name, mp_pattern in MARKETPLACE_PATTERNS:
            if mp_name in marketplaces:
                continue
            m_mp = mp_pattern.search(html_and_text)
            if m_mp:
                marketplaces.append(mp_name)
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="marketplace",
                        signal_key=f"marketplace_{mp_name.lower()}",
                        signal_value=mp_name,
                        confidence=Decimal("0.900"),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(html_and_text, m_mp),
                        evidence_type="verified",
                    )
                )

        for g_key, g_label, g_conf, g_pattern in GROWTH_SIGNAL_RULES:
            if g_key in growth_signal_keys:
                continue
            m_growth = g_pattern.search(text)
            if m_growth:
                growth_signal_keys.add(g_key)
                growth_signals.append(
                    {
                        "key": g_key,
                        "label": g_label,
                        "evidence_type": "verified",
                        "source_url": page.url,
                    }
                )
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="growth_signal",
                        signal_key=g_key,
                        signal_value=m_growth.group(0).strip(),
                        confidence=g_conf,
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_snippet(text, m_growth),
                        evidence_type="verified",
                    )
                )

        if explicit_daily_volume is None:
            m_vol = EXPLICIT_DAILY_PARCEL_PATTERN.search(text)
            if m_vol:
                parsed_vol = int(m_vol.group(1))
                if 1 <= parsed_vol <= 50_000:
                    explicit_daily_volume = parsed_vol
                    if explicit_monthly_orders is None:
                        explicit_monthly_orders = parsed_vol * 22
                    evidences.append(
                        EvidenceDraft(
                            fetched_page_id=page.fetched_page_id,
                            signal_category="catalog_scale",
                            signal_key="daily_parcel_volume",
                            signal_value=str(parsed_vol),
                            confidence=Decimal("0.880"),
                            source_url=page.url,
                            page_category=page.page_category,
                            evidence_snippet=_snippet(text, m_vol),
                            evidence_type="verified",
                        )
                    )

        if explicit_monthly_orders is None:
            m_month = EXPLICIT_MONTHLY_ORDER_PATTERN.search(text)
            if m_month:
                parsed_month = int(m_month.group(1))
                if 1 <= parsed_month <= 1_000_000:
                    explicit_monthly_orders = parsed_month
                    evidences.append(
                        EvidenceDraft(
                            fetched_page_id=page.fetched_page_id,
                            signal_category="catalog_scale",
                            signal_key="monthly_orders",
                            signal_value=str(parsed_month),
                            confidence=Decimal("0.900"),
                            source_url=page.url,
                            page_category=page.page_category,
                            evidence_snippet=_snippet(text, m_month),
                            evidence_type="verified",
                        )
                    )

    sku_count, sku_count_ev_type, sku_bucket = _extract_sku_count(pages, evidences)

    has_self_hint = bool(signals.get("self_fulfillment_hint"))
    has_3pl_hint = bool(signals.get("external_3pl_hint"))
    has_hiring_logistics = "hiring_logistics" in growth_signal_keys

    # Return-Prozess ableiten
    if return_external_found:
        return_process = "external"
    elif return_inhouse_found:
        return_process = "inhouse"
    else:
        return_process = "unknown"

    # Lagertyp ableiten
    if has_3pl_hint and not has_self_hint and not warehouse_own_found:
        warehouse_type = "external"
    elif warehouse_own_found or has_hiring_logistics:
        warehouse_type = "own_warehouse"
    elif warehouse_home_found:
        warehouse_type = "home"
    else:
        warehouse_type = "unknown"

    # Fulfillment-Status evidenzbasiert klassifizieren (Carrier allein reicht NICHT)
    fulfillment_status: str = "unknown"
    fulfillment_status_evidence_type: EvidenceType = "unknown"

    if has_self_hint and has_3pl_hint:
        fulfillment_status = "mixed"
        fulfillment_status_evidence_type = "inferred"
    elif has_3pl_hint:
        fulfillment_status = "3pl"
        fulfillment_status_evidence_type = "verified"
    elif has_self_hint:
        fulfillment_status = "self_fulfilled"
        fulfillment_status_evidence_type = "verified"
    elif (return_process == "inhouse" and warehouse_type in ("own_warehouse", "home")) or (
        has_hiring_logistics and not return_external_found
    ):
        fulfillment_status = "self_fulfilled"
        fulfillment_status_evidence_type = "inferred"
    elif return_process == "external":
        fulfillment_status = "3pl"
        fulfillment_status_evidence_type = "inferred"

    parcel_volume_range, parcel_volume_evidence_type = _estimate_parcel_volume_range(
        explicit_daily_volume=explicit_daily_volume,
        sku_bucket=sku_bucket,
        carriers=carriers,
        marketplaces=marketplaces,
        growth_signal_keys=growth_signal_keys,
        signals=signals,
    )
    monthly_order_range, monthly_order_evidence_type = _estimate_monthly_order_range(
        explicit_monthly_orders=explicit_monthly_orders,
        sku_count=sku_count,
        carriers=carriers,
        marketplaces=marketplaces,
        growth_signal_keys=growth_signal_keys,
        signals=signals,
    )

    # Zusammenfassung auch in fulfillment_signals für Abwärtskompatibilität spiegeln
    signals["fulfillment_status"] = fulfillment_status
    signals["fulfillment_status_evidence_type"] = fulfillment_status_evidence_type
    signals["parcel_volume_range"] = parcel_volume_range
    signals["parcel_volume_evidence_type"] = parcel_volume_evidence_type
    signals["monthly_order_range"] = monthly_order_range
    signals["monthly_order_evidence_type"] = monthly_order_evidence_type
    signals["estimated_sku_count"] = sku_count
    signals["warehouse_type"] = warehouse_type
    signals["return_process"] = return_process

    return FulfillmentExtractionResult(
        shipping_carriers=carriers,
        fulfillment_signals=signals,
        estimated_sku_bucket=sku_bucket,
        evidences=evidences,
        fulfillment_status=fulfillment_status,
        fulfillment_status_evidence_type=fulfillment_status_evidence_type,
        daily_parcel_volume=explicit_daily_volume,
        parcel_volume_range=parcel_volume_range,
        parcel_volume_evidence_type=parcel_volume_evidence_type,
        estimated_sku_count=sku_count,
        sku_count_evidence_type=sku_count_ev_type,
        estimated_monthly_orders=explicit_monthly_orders,
        monthly_order_range=monthly_order_range,
        monthly_order_evidence_type=monthly_order_evidence_type,
        warehouse_type=warehouse_type,
        return_process=return_process,
        marketplaces=marketplaces,
        growth_signals=growth_signals,
    )
