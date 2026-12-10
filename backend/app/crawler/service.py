from datetime import datetime, timezone
import logging
import uuid

from sqlalchemy.orm import Session

from app.crawler.link_extractor import ExtractedLink, parse_html_document
from app.crawler.repository import CrawlerRepository
from app.crawler.robots import RobotsPolicyChecker
from app.crawler.safe_client import FetchError, SafeHttpClient
from app.crawler.schemas import CrawlRunRead, FetchedPageRead

logger = logging.getLogger("fli.crawler")

SUBPAGE_PRIORITY: dict[str, int] = {
    "imprint": 1,
    "shipping": 2,
    "returns": 3,
    "contact": 4,
    "careers": 5,
    "shop_catalog": 6,
    "privacy": 7,
}


class WebsiteCrawlerService:
    def __init__(
        self,
        db: Session,
        http_client: SafeHttpClient | None = None,
    ) -> None:
        self._db = db
        self._repo = CrawlerRepository(db)
        self._client = http_client or SafeHttpClient()
        self._robots = RobotsPolicyChecker(self._client)

    def _select_subpages(
        self,
        links: list[ExtractedLink],
        *,
        max_subpages: int,
    ) -> list[ExtractedLink]:
        if max_subpages <= 0:
            return []

        prioritized = [link for link in links if link.category in SUBPAGE_PRIORITY]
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

    async def crawl_web_entity(
        self,
        web_entity_public_id: uuid.UUID,
        *,
        max_subpages: int = 3,
    ) -> CrawlRunRead:
        web_entity, domain = self._repo.get_web_entity_with_domain(web_entity_public_id)
        started_at = datetime.now(timezone.utc)
        target_url = web_entity.canonical_url

        run = self._repo.create_crawl_run(
            domain_id=domain.id,
            web_entity_id=web_entity.id,
            target_url=target_url,
            started_at=started_at,
        )
        self._db.commit()

        try:
            allowed = await self._robots.is_allowed(target_url)
            if not allowed:
                completed_at = datetime.now(timezone.utc)
                self._repo.mark_robots_blocked(domain_id=domain.id)
                finalized = self._repo.finalize_crawl_run(
                    run=run,
                    status="blocked_robots",
                    final_url=target_url,
                    robots_allowed=False,
                    pages_fetched=0,
                    error_code="robots_disallowed",
                    error_message="Crawling durch robots.txt untersagt.",
                    completed_at=completed_at,
                )
                self._db.commit()
                return self._to_run_read(finalized, web_entity.public_id)

            try:
                home_res = await self._client.get_text(target_url)
            except FetchError as exc:
                completed_at = datetime.now(timezone.utc)
                self._repo.record_homepage_reachability(
                    domain=domain,
                    web_entity=web_entity,
                    final_url=target_url,
                    is_reachable=False,
                    seen_at=completed_at,
                )
                finalized = self._repo.finalize_crawl_run(
                    run=run,
                    status="failed",
                    final_url=None,
                    robots_allowed=True,
                    pages_fetched=0,
                    error_code=exc.code,
                    error_message=exc.message,
                    completed_at=completed_at,
                )
                self._db.commit()
                return self._to_run_read(finalized, web_entity.public_id)

            fetched_at = datetime.now(timezone.utc)
            is_reachable = 200 <= home_res.status_code < 400
            self._repo.record_homepage_reachability(
                domain=domain,
                web_entity=web_entity,
                final_url=home_res.final_url,
                is_reachable=is_reachable,
                seen_at=fetched_at,
            )

            parsed_home = parse_html_document(
                home_res.text,
                base_url=home_res.final_url,
                allowed_registrable_domain=domain.registrable_domain,
                allowed_canonical_host=web_entity.canonical_host,
                is_hosted_shop=(web_entity.entity_type == "hosted_shop"),
            )

            self._repo.save_fetched_page(
                crawl_run_id=run.id,
                domain_id=domain.id,
                web_entity_id=web_entity.id,
                page_category="homepage",
                requested_url=home_res.requested_url,
                final_url=home_res.final_url,
                http_status=home_res.status_code,
                content_type=home_res.content_type,
                raw_html=home_res.text,
                title=parsed_home.title,
                meta_description=parsed_home.meta_description,
                text_content=parsed_home.text_content,
                extracted_links=[
                    {"url": lk.url, "anchor_text": lk.anchor_text, "category": lk.category}
                    for lk in parsed_home.links[:50]
                ],
                fetch_duration_ms=home_res.duration_ms,
                fetched_at=fetched_at,
            )
            self._db.commit()
            pages_fetched = 1

            subpages = self._select_subpages(parsed_home.links, max_subpages=max_subpages)
            for sub_link in subpages:
                if not await self._robots.is_allowed(sub_link.url):
                    continue
                try:
                    sub_res = await self._client.get_text(sub_link.url)
                except FetchError as exc:
                    logger.info(
                        "Unterseite übersprungen: url=%s code=%s",
                        sub_link.url,
                        exc.code,
                    )
                    continue

                parsed_sub = parse_html_document(
                    sub_res.text,
                    base_url=sub_res.final_url,
                    allowed_registrable_domain=domain.registrable_domain,
                    allowed_canonical_host=web_entity.canonical_host,
                    is_hosted_shop=(web_entity.entity_type == "hosted_shop"),
                )
                self._repo.save_fetched_page(
                    crawl_run_id=run.id,
                    domain_id=domain.id,
                    web_entity_id=web_entity.id,
                    page_category=sub_link.category,
                    requested_url=sub_res.requested_url,
                    final_url=sub_res.final_url,
                    http_status=sub_res.status_code,
                    content_type=sub_res.content_type,
                    raw_html=sub_res.text,
                    title=parsed_sub.title,
                    meta_description=parsed_sub.meta_description,
                    text_content=parsed_sub.text_content,
                    extracted_links=[],
                    fetch_duration_ms=sub_res.duration_ms,
                    fetched_at=datetime.now(timezone.utc),
                )
                self._db.commit()
                pages_fetched += 1

            completed_at = datetime.now(timezone.utc)
            finalized = self._repo.finalize_crawl_run(
                run=run,
                status="completed" if is_reachable else "partial",
                final_url=home_res.final_url,
                robots_allowed=True,
                pages_fetched=pages_fetched,
                error_code=None if is_reachable else f"http_{home_res.status_code}",
                error_message=None if is_reachable else f"HTTP Status {home_res.status_code}",
                completed_at=completed_at,
            )
            self._db.commit()
            return self._to_run_read(finalized, web_entity.public_id)
        except Exception as exc:
            self._db.rollback()
            try:
                self._repo.finalize_crawl_run(
                    run=run,
                    status="failed",
                    final_url=None,
                    robots_allowed=run.robots_allowed,
                    pages_fetched=0,
                    error_code="unexpected_error",
                    error_message=str(exc)[:1000],
                    completed_at=datetime.now(timezone.utc),
                )
                self._db.commit()
            except Exception:
                self._db.rollback()
            raise

    @staticmethod
    def _to_run_read(run, web_entity_public_id: uuid.UUID) -> CrawlRunRead:
        return CrawlRunRead(
            public_id=run.public_id,
            web_entity_public_id=web_entity_public_id,
            status=run.status,
            target_url=run.target_url,
            final_url=run.final_url,
            robots_allowed=run.robots_allowed,
            pages_fetched=run.pages_fetched,
            error_code=run.error_code,
            error_message=run.error_message,
            started_at=run.started_at,
            completed_at=run.completed_at,
            pages=[FetchedPageRead.model_validate(p) for p in run.pages],
        )