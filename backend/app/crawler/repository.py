from datetime import datetime
import hashlib
import uuid

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, selectinload

from app.db.models.crawler_models import CrawlRun, FetchedPage
from app.db.models.registry_models import Domain, DomainUrl, WebEntity
from app.domain_registry.normalizer import normalize_url


class WebEntityNotFoundError(LookupError):
    pass


def _strip_nul(value: str) -> str:
    return value.replace("\x00", "")


def _strip_nul_opt(value: str | None) -> str | None:
    return value.replace("\x00", "") if value is not None else None


class CrawlerRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_web_entity_with_domain(self, public_id: uuid.UUID) -> tuple[WebEntity, Domain]:
        stmt = (
            select(WebEntity, Domain)
            .join(Domain, Domain.id == WebEntity.domain_id)
            .where(WebEntity.public_id == public_id)
        )
        row = self._db.execute(stmt).one_or_none()
        if row is None:
            raise WebEntityNotFoundError(f"WebEntity {public_id} nicht gefunden.")
        return row[0], row[1]

    def create_crawl_run(
        self,
        *,
        domain_id: int,
        web_entity_id: int,
        target_url: str,
        started_at: datetime,
    ) -> CrawlRun:
        run = CrawlRun(
            domain_id=domain_id,
            web_entity_id=web_entity_id,
            status="running",
            target_url=target_url,
            started_at=started_at,
            created_at=started_at,
        )
        self._db.add(run)
        self._db.flush()
        self._db.refresh(run)
        return run

    def save_fetched_page(
        self,
        *,
        crawl_run_id: int,
        domain_id: int,
        web_entity_id: int,
        page_category: str,
        requested_url: str,
        final_url: str,
        http_status: int,
        content_type: str | None,
        raw_html: str,
        title: str | None,
        meta_description: str | None,
        text_content: str,
        extracted_links: list[dict[str, str]],
        fetch_duration_ms: int,
        fetched_at: datetime,
    ) -> FetchedPage:
        clean_html = _strip_nul(raw_html)
        clean_links = [
            {_strip_nul(str(k)): _strip_nul(str(v)) for k, v in item.items()}
            for item in extracted_links
        ]
        content_hash = hashlib.sha256(clean_html.encode("utf-8", errors="replace")).hexdigest()
        page = FetchedPage(
            crawl_run_id=crawl_run_id,
            domain_id=domain_id,
            web_entity_id=web_entity_id,
            page_category=_strip_nul(page_category),
            requested_url=_strip_nul(requested_url),
            final_url=_strip_nul(final_url),
            http_status=http_status,
            content_type=_strip_nul_opt(content_type),
            content_hash=content_hash,
            title=_strip_nul_opt(title),
            meta_description=_strip_nul_opt(meta_description),
            text_content=_strip_nul(text_content),
            html_snapshot=clean_html[:250_000],
            extracted_links=clean_links,
            fetch_duration_ms=fetch_duration_ms,
            fetched_at=fetched_at,
        )
        self._db.add(page)
        self._db.flush()
        return page

    def record_homepage_reachability(
        self,
        *,
        domain: Domain,
        web_entity: WebEntity,
        final_url: str,
        is_reachable: bool,
        seen_at: datetime,
    ) -> None:
        if not is_reachable:
            next_status = (
                "unreachable"
                if domain.lifecycle_status in ("discovered", "queued", "analyzing")
                else domain.lifecycle_status
            )
            self._db.execute(
                update(Domain)
                .where(Domain.id == domain.id)
                .values(
                    is_reachable=False,
                    lifecycle_status=next_status,
                    analysis_status="failed",
                )
            )
            return

        try:
            norm = normalize_url(final_url)
        except ValueError:
            norm = None

        domain_updates: dict[str, object] = {"is_reachable": True}
        if domain.lifecycle_status in ("discovered", "queued", "analyzing", "unreachable"):
            domain_updates["lifecycle_status"] = "active"
        if norm is not None:
            domain_updates["preferred_scheme"] = norm.preferred_scheme
            domain_updates["canonical_host"] = norm.canonical_host
            domain_updates["canonical_url"] = norm.canonical_url

        self._db.execute(
            update(Domain).where(Domain.id == domain.id).values(**domain_updates)
        )

        if norm is not None:
            self._db.execute(
                update(WebEntity)
                .where(WebEntity.id == web_entity.id)
                .values(
                    preferred_scheme=norm.preferred_scheme,
                    canonical_url=norm.canonical_url,
                )
            )
            # Partiellen Unique-Index uq_domain_urls_single_homepage beachten
            self._db.execute(
                update(DomainUrl)
                .where(
                    DomainUrl.domain_id == domain.id,
                    DomainUrl.is_homepage.is_(True),
                )
                .values(is_homepage=False)
            )
            stmt = (
                pg_insert(DomainUrl)
                .values(
                    domain_id=domain.id,
                    web_entity_id=web_entity.id,
                    url=final_url,
                    normalized_url=norm.normalized_url,
                    url_hash=norm.url_hash,
                    host=norm.host,
                    path=norm.path,
                    query_string=norm.query_string,
                    is_canonical=True,
                    is_homepage=True,
                    first_seen_at=seen_at,
                    last_seen_at=seen_at,
                )
                .on_conflict_do_update(
                    index_elements=[DomainUrl.url_hash],
                    set_={
                        "is_canonical": True,
                        "is_homepage": True,
                        "last_seen_at": seen_at,
                    },
                )
            )
            self._db.execute(stmt)

    def mark_robots_blocked(self, *, domain_id: int) -> None:
        self._db.execute(
            update(Domain)
            .where(Domain.id == domain_id)
            .values(analysis_status="failed")
        )

    def finalize_crawl_run(
        self,
        *,
        run: CrawlRun,
        status: str,
        final_url: str | None,
        robots_allowed: bool | None,
        pages_fetched: int,
        error_code: str | None,
        error_message: str | None,
        completed_at: datetime,
    ) -> CrawlRun:
        run.status = status
        run.final_url = final_url
        run.robots_allowed = robots_allowed
        run.pages_fetched = pages_fetched
        run.error_code = error_code
        run.error_message = error_message
        run.completed_at = completed_at
        self._db.flush()

        stmt = (
            select(CrawlRun)
            .options(selectinload(CrawlRun.pages))
            .where(CrawlRun.id == run.id)
        )
        return self._db.execute(stmt).scalar_one()