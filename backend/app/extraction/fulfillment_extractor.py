from dataclasses import dataclass, field
from decimal import Decimal
import re

from app.extraction.fulfillment_patterns import (
    CARRIER_PATTERNS,
    EXPLICIT_DAILY_PARCEL_PATTERN,
    EXPLICIT_MONTHLY_ORDER_PATTERN,
    FREE_SHIPPING_PATTERN,
    FULFILLMENT_RULES,
    GROWTH_SIGNAL_RULES,
    MARKETPLACE_PATTERNS,
    PRODUCT_URL_PATTERN,
    RETURN_EXTERNAL_PATTERN,
    RETURN_INHOUSE_PATTERN,
    SKU_TEXT_COUNT_PATTERNS,
    UNIQUE_PRODUCT_HREF_PATTERN,
    WAREHOUSE_HOME_PATTERN,
    WAREHOUSE_OWN_PATTERN,
)
from app.extraction.types import EvidenceDraft, EvidenceType, PageSnapshotInput
from app.extraction.volume_buckets import (
    monthly_orders_to_range,
    sku_count_to_bucket,
    volume_to_range,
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
        return best_verified, "verified", sku_count_to_bucket(best_verified)

    if unique_product_urls:
        est_count = len(unique_product_urls)
        return est_count, "estimated", sku_count_to_bucket(est_count)

    if raw_link_hits > 0:
        return raw_link_hits, "estimated", sku_count_to_bucket(raw_link_hits)

    return None, "unknown", "unknown"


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
        return volume_to_range(explicit_daily_volume), "verified"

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

    if return_external_found:
        return_process = "external"
    elif return_inhouse_found:
        return_process = "inhouse"
    else:
        return_process = "unknown"

    if has_3pl_hint and not has_self_hint and not warehouse_own_found:
        warehouse_type = "external"
    elif warehouse_own_found or has_hiring_logistics:
        warehouse_type = "own_warehouse"
    elif warehouse_home_found:
        warehouse_type = "home"
    else:
        warehouse_type = "unknown"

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
