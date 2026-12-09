from dataclasses import dataclass
from decimal import Decimal
import re

from app.extraction.types import EvidenceDraft, PageSnapshotInput

PLATFORM_SIGNATURES: tuple[tuple[str, str, Decimal, re.Pattern[str]], ...] = (
    (
        "shopify",
        "shopify_assets",
        Decimal("0.980"),
        re.compile(r"(cdn\.shopify\.com|Shopify\.theme|myshopify\.com)", re.IGNORECASE),
    ),
    (
        "woocommerce",
        "woocommerce_markup",
        Decimal("0.960"),
        re.compile(r"(wp-content/plugins/woocommerce|woocommerce-page|wc-block)", re.IGNORECASE),
    ),
    (
        "shopware",
        "shopware_markup",
        Decimal("0.960"),
        re.compile(r"(shopware|sw-cms|is-ctl-navigation|/theme/[a-f0-9]{32})", re.IGNORECASE),
    ),
    (
        "jtl_shop",
        "jtl_shop_markup",
        Decimal("0.950"),
        re.compile(r"(JTL-Shop|jtl_token|evo-slider|templates/NOVA)", re.IGNORECASE),
    ),
    (
        "magento",
        "magento_markup",
        Decimal("0.950"),
        re.compile(r"(Mage\.Cookies|text/x-magento-init|static/version\d+/frontend)", re.IGNORECASE),
    ),
    (
        "oxid",
        "oxid_markup",
        Decimal("0.950"),
        re.compile(r"(OXID eShop|oxid\.js|cl=alist)", re.IGNORECASE),
    ),
    (
        "prestashop",
        "prestashop_markup",
        Decimal("0.940"),
        re.compile(r"(prestashop|id_product=|blockcart)", re.IGNORECASE),
    ),
    (
        "wix",
        "wix_ecommerce",
        Decimal("0.920"),
        re.compile(r"(static\.wixstatic\.com|wix-stores)", re.IGNORECASE),
    ),
)

SHOP_TEXT_SIGNALS: tuple[tuple[str, Decimal, re.Pattern[str]], ...] = (
    (
        "add_to_cart_cta",
        Decimal("0.450"),
        re.compile(r"\b(in den warenkorb|in die einkaufstasche|add to cart|jetzt bestellen)\b", re.I),
    ),
    (
        "cart_or_checkout_nav",
        Decimal("0.300"),
        re.compile(r"\b(warenkorb|zur kasse|checkout|kasse)\b", re.I),
    ),
    (
        "vat_inclusive_price",
        Decimal("0.300"),
        re.compile(r"(inkl\.?\s*(?:19\s*%\s*|7\s*%\s*)?mwst\.?|zzgl\.?\s*versandkosten)", re.I),
    ),
    (
        "currency_price_tag",
        Decimal("0.200"),
        re.compile(r"(\d{1,4}[,.]\d{2}\s*(?:€|eur)|(?:€|eur)\s*\d{1,4}[,.]\d{2})", re.I),
    ),
)

STRUCTURED_PRODUCT_PATTERN = re.compile(
    r"(schema\.org/Product|\"@type\"\s*:\s*\"Product\"|og:type\"?\s*content=\"product)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ShopDetectionResult:
    is_ecommerce_shop: bool
    shop_confidence: Decimal
    detected_platform: str | None
    platform_confidence: Decimal
    evidences: list[EvidenceDraft]


def _extract_snippet(source_text: str, match: re.Match[str], radius: int = 50) -> str:
    start = max(0, match.start() - radius)
    end = min(len(source_text), match.end() + radius)
    return " ".join(source_text[start:end].split())[:240]


def detect_shop_and_platform(
    pages: list[PageSnapshotInput],
    *,
    known_platform_hint: str | None = None,
) -> ShopDetectionResult:
    evidences: list[EvidenceDraft] = []
    platform_scores: dict[str, Decimal] = {}
    matched_signal_keys: set[str] = set()
    total_shop_score = Decimal("0.000")

    if known_platform_hint:
        platform_scores[known_platform_hint] = Decimal("0.990")

    for page in pages:
        for platform_code, signal_key, weight, pattern in PLATFORM_SIGNATURES:
            match = pattern.search(page.html_snapshot) or pattern.search(page.text_content)
            if match:
                current_best = platform_scores.get(platform_code, Decimal("0.000"))
                if weight > current_best:
                    platform_scores[platform_code] = weight
                unique_key = f"{platform_code}:{page.url}"
                if unique_key not in matched_signal_keys:
                    matched_signal_keys.add(unique_key)
                    source_buf = page.html_snapshot if pattern.search(page.html_snapshot) else page.text_content
                    evidences.append(
                        EvidenceDraft(
                            fetched_page_id=page.fetched_page_id,
                            signal_category="platform",
                            signal_key=signal_key,
                            signal_value=platform_code,
                            confidence=weight,
                            source_url=page.url,
                            page_category=page.page_category,
                            evidence_snippet=_extract_snippet(source_buf, match),
                        )
                    )

        struct_match = STRUCTURED_PRODUCT_PATTERN.search(page.html_snapshot)
        if struct_match and "structured_product" not in matched_signal_keys:
            matched_signal_keys.add("structured_product")
            total_shop_score += Decimal("0.350")
            evidences.append(
                EvidenceDraft(
                    fetched_page_id=page.fetched_page_id,
                    signal_category="shop_detection",
                    signal_key="structured_product_schema",
                    signal_value="schema.org/Product",
                    confidence=Decimal("0.850"),
                    source_url=page.url,
                    page_category=page.page_category,
                    evidence_snippet=_extract_snippet(page.html_snapshot, struct_match),
                )
            )

        for sig_key, weight, pattern in SHOP_TEXT_SIGNALS:
            if sig_key in matched_signal_keys:
                continue
            match = pattern.search(page.text_content)
            if match:
                matched_signal_keys.add(sig_key)
                total_shop_score += weight
                evidences.append(
                    EvidenceDraft(
                        fetched_page_id=page.fetched_page_id,
                        signal_category="shop_detection",
                        signal_key=sig_key,
                        signal_value=match.group(0).strip(),
                        confidence=min(Decimal("0.950"), weight + Decimal("0.400")),
                        source_url=page.url,
                        page_category=page.page_category,
                        evidence_snippet=_extract_snippet(page.text_content, match),
                    )
                )

    detected_platform: str | None = None
    platform_confidence = Decimal("0.000")
    if platform_scores:
        detected_platform, platform_confidence = max(
            platform_scores.items(),
            key=lambda item: item[1],
        )
        # Ein erkanntes E-Commerce-Shopsystem ist ein starkes Shop-Indiz
        total_shop_score = max(total_shop_score + Decimal("0.450"), Decimal("0.800"))

    capped_shop_conf = min(Decimal("0.990"), total_shop_score).quantize(Decimal("0.001"))
    is_shop = capped_shop_conf >= Decimal("0.550")

    return ShopDetectionResult(
        is_ecommerce_shop=is_shop,
        shop_confidence=capped_shop_conf,
        detected_platform=detected_platform,
        platform_confidence=platform_confidence.quantize(Decimal("0.001")),
        evidences=evidences,
    )