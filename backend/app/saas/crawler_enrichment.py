from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crawler.link_extractor import ExtractedLink, parse_html_document
from app.crawler.robots import RobotsPolicyChecker
from app.crawler.safe_client import FetchError, SafeHttpClient
from app.db.models.saas_models import (
    GlobalContact,
    GlobalShop,
    compute_contact_dedup_key,
)
from app.extraction.fulfillment_extractor import extract_fulfillment_signals
from app.extraction.imprint_extractor import extract_company_identity
from app.extraction.shop_detector import detect_shop_and_platform
from app.extraction.types import PageSnapshotInput
from app.saas.domain_utils import normalize_shop_domain

logger = logging.getLogger("fli.saas.crawler")

SUBPAGE_PRIORITY: dict[str, int] = {
    "imprint": 1,
    "shipping": 2,
    "returns": 3,
    "contact": 4,
    "careers": 5,
    "shop_catalog": 6,
    "privacy": 7,
}


@dataclass(frozen=True)
class ShopCrawlEnrichmentSummary:
    shop_id: uuid.UUID
    domain: str
    crawl_status: str
    pages_fetched: int
    is_ecommerce_shop: bool
    shop_system: str | None
    contacts_upserted: int


class GlobalShopCrawlerEnricher:
    """
    Reichert einen GlobalShop über den eigenen SSRF-gesicherten Crawler (0,00 € API-Kosten)
    mit Tech-Stack, Fulfillment-Signalen, Firmendaten und Kontakten an.
    Bestehende DSGVO-Opt-outs (is_opted_out = True) bleiben strikt unberührt.
    """

    def __init__(
        self,
        db: Session,
        http_client: SafeHttpClient | None = None,
    ) -> None:
        self._db = db
        self._client = http_client or SafeHttpClient()
        self._robots = RobotsPolicyChecker(self._client)

    @staticmethod
    def _select_subpages(
        links: list[ExtractedLink],
        *,
        max_subpages: int,
    ) -> list[ExtractedLink]:
        if max_subpages <= 0:
            return []
        prioritized = [lk for lk in links if lk.category in SUBPAGE_PRIORITY]
        prioritized.sort(key=lambda item: SUBPAGE_PRIORITY[item.category])

        selected: list[ExtractedLink] = []
        seen_categories: set[str] = set()
        for item in prioritized:
            if item.category in seen_categories:
                continue
            seen_categories.add(item.category)
            selected.append(item)
            if len(selected) >= max_subpages:
                break
        return selected

    async def enrich_shop(
        self,
        shop_id: uuid.UUID,
        *,
        max_subpages: int = 3,
    ) -> ShopCrawlEnrichmentSummary:
        shop = self._db.get(GlobalShop, shop_id)
        if shop is None:
            raise LookupError(f"GlobalShop {shop_id} nicht gefunden.")

        norm = normalize_shop_domain(shop.canonical_url or shop.domain)
        target_url = shop.canonical_url or norm.canonical_url
        now = datetime.now(timezone.utc)

        if not await self._robots.is_allowed(target_url):
            shop.crawler_fetched_at = now
            shop.updated_at = now
            self._db.commit()
            return ShopCrawlEnrichmentSummary(
                shop_id=shop.id,
                domain=shop.domain,
                crawl_status="blocked_robots",
                pages_fetched=0,
                is_ecommerce_shop=shop.is_ecommerce_shop,
                shop_system=shop.shop_system,
                contacts_upserted=0,
            )

        try:
            home_res = await self._client.get_text(target_url)
        except FetchError as exc:
            logger.info("Crawl fehlgeschlagen für %s: %s", target_url, exc.code)
            shop.crawler_fetched_at = now
            shop.updated_at = now
            self._db.commit()
            return ShopCrawlEnrichmentSummary(
                shop_id=shop.id,
                domain=shop.domain,
                crawl_status="unreachable",
                pages_fetched=0,
                is_ecommerce_shop=shop.is_ecommerce_shop,
                shop_system=shop.shop_system,
                contacts_upserted=0,
            )

        is_hosted = norm.entity_type == "hosted_shop"
        parsed_home = parse_html_document(
            home_res.text,
            base_url=home_res.final_url,
            allowed_registrable_domain=norm.registrable_domain,
            allowed_canonical_host=norm.canonical_host,
            is_hosted_shop=is_hosted,
        )

        snapshots: list[PageSnapshotInput] = [
            PageSnapshotInput(
                fetched_page_id=None,
                page_category="homepage",
                url=home_res.final_url,
                title=parsed_home.title,
                meta_description=parsed_home.meta_description,
                text_content=parsed_home.text_content,
                html_snapshot=home_res.text,
            )
        ]

        for idx, sub_link in enumerate(
            self._select_subpages(parsed_home.links, max_subpages=max_subpages),
            start=1,
        ):
            if not await self._robots.is_allowed(sub_link.url):
                continue
            try:
                sub_res = await self._client.get_text(sub_link.url)
            except FetchError:
                continue
            parsed_sub = parse_html_document(
                sub_res.text,
                base_url=sub_res.final_url,
                allowed_registrable_domain=norm.registrable_domain,
                allowed_canonical_host=norm.canonical_host,
                is_hosted_shop=is_hosted,
            )
            snapshots.append(
                PageSnapshotInput(
                    fetched_page_id=idx,
                    page_category=sub_link.category,
                    url=sub_res.final_url,
                    title=parsed_sub.title,
                    meta_description=parsed_sub.meta_description,
                    text_content=parsed_sub.text_content,
                    html_snapshot=sub_res.text,
                )
            )

        shop_res = detect_shop_and_platform(
            snapshots,
            known_platform_hint=shop.shop_system or norm.platform_hint,
        )
        company_res = extract_company_identity(
            snapshots,
            top_level_domain=norm.top_level_domain,
        )
        fulfillment_res = extract_fulfillment_signals(snapshots)

        detected_system = shop_res.detected_platform or shop.shop_system or norm.platform_hint
        tech_stack: dict[str, Any] = {
            "shop_system": detected_system,
            "shop_confidence": float(shop_res.shop_confidence),
            "platform_confidence": float(shop_res.platform_confidence),
            "shipping_carriers": list(fulfillment_res.shipping_carriers),
            "marketplaces": list(fulfillment_res.marketplaces),
        }
        fulfillment_payload: dict[str, Any] = {
            "is_german_relevant": company_res.is_german_relevant,
            "registration_number": company_res.registration_number,
            "registration_court": company_res.registration_court,
            "contact_phones": list(company_res.contact_phones),
            "fulfillment_status": fulfillment_res.fulfillment_status,
            "fulfillment_status_evidence_type": fulfillment_res.fulfillment_status_evidence_type,
            "daily_parcel_volume": fulfillment_res.daily_parcel_volume,
            "parcel_volume_range": fulfillment_res.parcel_volume_range,
            "parcel_volume_evidence_type": fulfillment_res.parcel_volume_evidence_type,
            "warehouse_type": fulfillment_res.warehouse_type,
            "return_process": fulfillment_res.return_process,
            "estimated_sku_bucket": fulfillment_res.estimated_sku_bucket,
            "estimated_sku_count": fulfillment_res.estimated_sku_count,
            "sku_count_evidence_type": fulfillment_res.sku_count_evidence_type,
            "estimated_monthly_orders": fulfillment_res.estimated_monthly_orders,
            "monthly_order_range": fulfillment_res.monthly_order_range,
            "monthly_order_evidence_type": fulfillment_res.monthly_order_evidence_type,
            "shipping_carriers": list(fulfillment_res.shipping_carriers),
            "marketplaces": list(fulfillment_res.marketplaces),
            "growth_signals": list(fulfillment_res.growth_signals),
            "signals": dict(fulfillment_res.fulfillment_signals),
        }

        completed_at = datetime.now(timezone.utc)
        shop.canonical_url = home_res.final_url or target_url
        shop.company_name = company_res.legal_name or shop.company_name
        shop.legal_form = company_res.legal_form or shop.legal_form
        shop.vat_id = company_res.vat_id or shop.vat_id
        shop.postal_code = company_res.postal_code or shop.postal_code
        shop.city = company_res.city or shop.city
        shop.country_code = company_res.country_code or shop.country_code
        shop.shop_system = detected_system
        shop.is_ecommerce_shop = shop_res.is_ecommerce_shop
        shop.tech_stack = tech_stack
        shop.fulfillment_signals = fulfillment_payload
        shop.crawler_fetched_at = completed_at
        shop.updated_at = completed_at

        contacts_upserted = self._upsert_contacts(
            shop_id=shop.id,
            decision_makers=company_res.decision_makers,
            contact_emails=company_res.contact_emails,
            contact_phones=company_res.contact_phones,
            now=completed_at,
        )
        self._db.commit()
        self._db.refresh(shop)

        return ShopCrawlEnrichmentSummary(
            shop_id=shop.id,
            domain=shop.domain,
            crawl_status="completed",
            pages_fetched=len(snapshots),
            is_ecommerce_shop=shop.is_ecommerce_shop,
            shop_system=shop.shop_system,
            contacts_upserted=contacts_upserted,
        )

    def _upsert_contacts(
        self,
        *,
        shop_id: uuid.UUID,
        decision_makers: list[dict[str, str]],
        contact_emails: list[str],
        contact_phones: list[str],
        now: datetime,
    ) -> int:
        existing_by_key = {
            c.dedup_key: c
            for c in self._db.execute(
                select(GlobalContact).where(GlobalContact.shop_id == shop_id)
            )
            .scalars()
            .all()
        }
        primary_phone = (
            contact_phones[0].strip()[:64]
            if contact_phones and contact_phones[0].strip()
            else None
        )
        upserted = 0

        for dm in decision_makers:
            full_name = (dm.get("name") or "").strip() or None
            role = (dm.get("role") or "").strip() or None
            if not full_name:
                continue
            dedup_key = compute_contact_dedup_key(
                full_name=full_name,
                email=None,
                role=role,
            )
            existing = existing_by_key.get(dedup_key)
            if existing is not None:
                # Niemals einen DSGVO-Widerspruch überschreiben!
                if existing.is_opted_out:
                    continue
                existing.role = role or existing.role
                existing.verified_at = now
                existing.updated_at = now
                continue

            contact = GlobalContact(
                shop_id=shop_id,
                dedup_key=dedup_key,
                full_name=full_name,
                role=role,
                email=None,
                phone=primary_phone if upserted == 0 else None,
                is_opted_out=False,
                verified_at=now,
                created_at=now,
                updated_at=now,
            )
            self._db.add(contact)
            existing_by_key[dedup_key] = contact
            upserted += 1

        for idx, raw_email in enumerate(contact_emails):
            clean_email = raw_email.strip().lower()
            if not clean_email:
                continue
            dedup_key = compute_contact_dedup_key(
                full_name=None,
                email=clean_email,
                role=None,
            )
            existing = existing_by_key.get(dedup_key)
            if existing is not None:
                if existing.is_opted_out:
                    continue
                existing.verified_at = now
                existing.updated_at = now
                continue

            contact = GlobalContact(
                shop_id=shop_id,
                dedup_key=dedup_key,
                full_name=None,
                role="Allgemeiner Kontakt",
                email=clean_email,
                phone=primary_phone if (upserted == 0 and idx == 0) else None,
                is_opted_out=False,
                verified_at=now,
                created_at=now,
                updated_at=now,
            )
            self._db.add(contact)
            existing_by_key[dedup_key] = contact
            upserted += 1

        return upserted
