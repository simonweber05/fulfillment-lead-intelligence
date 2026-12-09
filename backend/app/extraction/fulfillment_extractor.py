from dataclasses import dataclass
from decimal import Decimal
import re

from app.extraction.types import EvidenceDraft, PageSnapshotInput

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
            r"(aus\s+unserem\s+eigenen\s+lager|eigenlager|aus\s+unserer\s+manufaktur|"
            r"von\s+hand\s+verpackt|direkt\s+aus\s+unserem\s+lager)",
            re.IGNORECASE,
        ),
    ),
    (
        "external_3pl_hint",
        Decimal("0.880"),
        re.compile(
            r"(fulfillment[- ]?partner|logistikpartner|versand\s+durch\s+amazon|"
            r"externes\s+logistikzentrum)",
            re.IGNORECASE,
        ),
    ),
    (
        "fast_dispatch_hint",
        Decimal("0.800"),
        re.compile(
            r"(versand\s+innerhalb\s+von\s+24\s*h|noch\s+heute\s+versendet|"
            r"lieferzeit\s*1\s*[-–]\s*2\s*werktage)",
            re.IGNORECASE,
        ),
    ),
    (
        "international_shipping",
        Decimal("0.820"),
        re.compile(
            r"(eu[- ]?weiter\s+versand|weltweiter\s+versand|"
            r"lieferung\s+nach\s+österreich\s+und\s+in\s+die\s+schweiz)",
            re.IGNORECASE,
        ),
    ),
)

FREE_SHIPPING_PATTERN = re.compile(
    r"(?:versandkostenfrei|kostenloser\s+versand)\s+ab\s+(\d{1,3}(?:[,.]\d{2})?)\s*(?:€|eur)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FulfillmentExtractionResult:
    shipping_carriers: list[str]
    fulfillment_signals: dict[str, object]
    estimated_sku_bucket: str
    evidences: list[EvidenceDraft]


def _snippet(text: str, match: re.Match[str], radius: int = 45) -> str:
    start = max(0, match.start() - radius)
    end = min(len(text), match.end() + radius)
    return " ".join(text[start:end].split())[:240]


def _estimate_sku_bucket(pages: list[PageSnapshotInput]) -> str:
    product_link_count = 0
    for page in pages:
        product_link_count += len(
            re.findall(r"(/products/|/produkt/|/p/)", page.html_snapshot, flags=re.IGNORECASE)
        )
    if product_link_count == 0:
        return "unknown"
    if product_link_count <= 10:
        return "micro_1_25"
    if product_link_count <= 40:
        return "small_26_250"
    return "medium_251_2500"


def extract_fulfillment_signals(pages: list[PageSnapshotInput]) -> FulfillmentExtractionResult:
    carriers: list[str] = []
    signals: dict[str, object] = {}
    evidences: list[EvidenceDraft] = []

    for page in pages:
        text = page.text_content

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
                    )
                )

    sku_bucket = _estimate_sku_bucket(pages)

    return FulfillmentExtractionResult(
        shipping_carriers=carriers,
        fulfillment_signals=signals,
        estimated_sku_bucket=sku_bucket,
        evidences=evidences,
    )