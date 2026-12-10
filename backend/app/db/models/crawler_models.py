from datetime import datetime
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

crawl_status_enum = ENUM(
    "running",
    "completed",
    "partial",
    "blocked_robots",
    "failed",
    name="crawl_status",
    schema="crawler",
    create_type=False,
)

page_category_enum = ENUM(
    "homepage",
    "imprint",
    "contact",
    "shipping",
    "returns",
    "careers",
    "shop_catalog",
    "privacy",
    "other",
    name="page_category",
    schema="crawler",
    create_type=False,
)


class CrawlRun(Base):
    __tablename__ = "crawl_runs"
    __table_args__ = {"schema": "crawler"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    domain_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.domains.id", ondelete="CASCADE"),
        nullable=False,
    )
    web_entity_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.web_entities.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(crawl_status_enum, nullable=False, default="running")
    target_url: Mapped[str] = mapped_column(Text, nullable=False)
    final_url: Mapped[str | None] = mapped_column(Text)
    robots_allowed: Mapped[bool | None] = mapped_column(Boolean)
    pages_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    pages: Mapped[list["FetchedPage"]] = relationship(
        back_populates="crawl_run",
        order_by="FetchedPage.id",
    )


class FetchedPage(Base):
    __tablename__ = "fetched_pages"
    __table_args__ = {"schema": "crawler"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        server_default=text("gen_random_uuid()"),
    )
    crawl_run_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("crawler.crawl_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    domain_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.domains.id", ondelete="CASCADE"),
        nullable=False,
    )
    web_entity_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("registry.web_entities.id", ondelete="CASCADE"),
        nullable=False,
    )
    page_category: Mapped[str] = mapped_column(page_category_enum, nullable=False)
    requested_url: Mapped[str] = mapped_column(Text, nullable=False)
    final_url: Mapped[str] = mapped_column(Text, nullable=False)
    http_status: Mapped[int] = mapped_column(Integer, nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(120))
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    meta_description: Mapped[str | None] = mapped_column(Text)
    text_content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    html_snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="")
    extracted_links: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    fetch_duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    crawl_run: Mapped["CrawlRun"] = relationship(back_populates="pages")