from dataclasses import dataclass
from html.parser import HTMLParser
import re
from urllib.parse import urljoin, urlparse, urlunparse

from app.domain_registry.normalizer import normalize_url

PageCategory = str

CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("imprint", ("impressum", "imprint", "legal-notice", "anbieterkennzeichnung")),
    ("contact", ("kontakt", "contact", "ueber-uns", "über-uns", "about-us", "about")),
    ("shipping", ("versand", "lieferung", "shipping", "delivery", "versandkosten")),
    (
        "returns",
        ("retoure", "widerruf", "rueckgabe", "rückgabe", "ruecksendung", "rücksendung", "returns"),
    ),
    ("careers", ("karriere", "jobs", "stellenangebote", "offene-stellen", "careers")),
    (
        "shop_catalog",
        ("shop", "produkte", "products", "collections", "kategorien", "warenkorb", "cart"),
    ),
    ("privacy", ("datenschutz", "privacy")),
)

IGNORED_TAGS: frozenset[str] = frozenset({"script", "style", "noscript", "svg"})


@dataclass(frozen=True)
class ExtractedLink:
    url: str
    anchor_text: str
    category: PageCategory


@dataclass(frozen=True)
class ParsedHtmlDocument:
    title: str | None
    meta_description: str | None
    text_content: str
    links: list[ExtractedLink]


class _PageHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignored_depth = 0
        self._in_title = False
        self._current_href: str | None = None
        self._current_anchor_parts: list[str] = []

        self.title_parts: list[str] = []
        self.meta_description: str | None = None
        self.text_parts: list[str] = []
        self.raw_links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if lower_tag in IGNORED_TAGS:
            self._ignored_depth += 1
            return

        if self._ignored_depth > 0:
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if lower_tag == "title":
            self._in_title = True
        elif lower_tag == "meta":
            name_val = attr_map.get("name", "").strip().lower()
            if name_val == "description" and self.meta_description is None:
                desc = attr_map.get("content", "").strip()
                if desc:
                    self.meta_description = desc
        elif lower_tag == "a":
            href = attr_map.get("href", "").strip()
            if href:
                self._current_href = href
                self._current_anchor_parts = []

    def handle_endtag(self, tag: str) -> None:
        lower_tag = tag.lower()
        if lower_tag in IGNORED_TAGS and self._ignored_depth > 0:
            self._ignored_depth -= 1
            return

        if lower_tag == "title":
            self._in_title = False
        elif lower_tag == "a" and self._current_href is not None:
            anchor = " ".join(" ".join(self._current_anchor_parts).split())
            self.raw_links.append((self._current_href, anchor))
            self._current_href = None
            self._current_anchor_parts = []

    def handle_data(self, data: str) -> None:
        if self._ignored_depth > 0:
            return
        cleaned = " ".join(data.split())
        if not cleaned:
            return
        if self._in_title:
            self.title_parts.append(cleaned)
        if self._current_href is not None:
            self._current_anchor_parts.append(cleaned)
        self.text_parts.append(cleaned)


def classify_internal_link(path: str, anchor_text: str) -> PageCategory:
    haystack = f"{path.lower()} {anchor_text.lower()}"
    for category, keywords in CATEGORY_RULES:
        if any(kw in haystack for kw in keywords):
            return category
    return "other"


def parse_html_document(
    html: str,
    *,
    base_url: str,
    allowed_registrable_domain: str,
    allowed_canonical_host: str,
    is_hosted_shop: bool,
    max_text_chars: int = 120_000,
) -> ParsedHtmlDocument:
    parser = _PageHtmlParser()
    parser.feed(html.replace("\x00", ""))
    parser.close()

    title = (" ".join(" ".join(parser.title_parts).split()).replace("\x00", "")) or None
    meta_description = (
        parser.meta_description.replace("\x00", "")
        if parser.meta_description is not None
        else None
    )
    full_text = (
        re.sub(r"\s+", " ", " ".join(parser.text_parts))
        .replace("\x00", "")
        .strip()[:max_text_chars]
    )

    seen_urls: set[str] = set()
    extracted_links: list[ExtractedLink] = []

    for raw_href, anchor_text in parser.raw_links:
        lower_href = raw_href.lower()
        if lower_href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue

        resolved = urljoin(base_url, raw_href)
        parsed = urlparse(resolved)
        if parsed.scheme.lower() not in ("http", "https"):
            continue

        # Fragment entfernen
        clean_target = urlunparse(
            (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", "", parsed.query, "")
        )
        if clean_target in seen_urls or clean_target == base_url:
            continue

        try:
            norm = normalize_url(clean_target)
        except ValueError:
            continue

        # Strikte Domain-/Shop-Grenze einhalten
        if is_hosted_shop:
            if norm.canonical_host != allowed_canonical_host:
                continue
        else:
            if norm.registrable_domain != allowed_registrable_domain:
                continue

        seen_urls.add(clean_target)
        category = classify_internal_link(norm.path, anchor_text)
        extracted_links.append(
            ExtractedLink(
                url=clean_target.replace("\x00", ""),
                anchor_text=anchor_text.replace("\x00", "")[:200],
                category=category,
            )
        )

    return ParsedHtmlDocument(
        title=title,
        meta_description=meta_description,
        text_content=full_text,
        links=extracted_links,
    )