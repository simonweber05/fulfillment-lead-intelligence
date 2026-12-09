"""create crawler schema and page snapshots

Revision ID: 0003_crawler_snapshots
Revises: 0002_web_entities
Create Date: 2026-12-09
"""
from alembic import op

revision = "0003_crawler_snapshots"
down_revision = "0002_web_entities"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE SCHEMA IF NOT EXISTS crawler;

        CREATE TYPE crawler.crawl_status AS ENUM (
            'running',
            'completed',
            'partial',
            'blocked_robots',
            'failed'
        );

        CREATE TYPE crawler.page_category AS ENUM (
            'homepage',
            'imprint',
            'contact',
            'shipping',
            'shop_catalog',
            'privacy',
            'other'
        );

        CREATE TABLE crawler.crawl_runs (
            id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id           uuid NOT NULL DEFAULT gen_random_uuid(),
            domain_id           bigint NOT NULL
                                    REFERENCES registry.domains(id) ON DELETE CASCADE,
            web_entity_id       bigint NOT NULL
                                    REFERENCES registry.web_entities(id) ON DELETE CASCADE,
            status              crawler.crawl_status NOT NULL DEFAULT 'running',
            target_url          text NOT NULL,
            final_url           text,
            robots_allowed      boolean,
            pages_fetched       integer NOT NULL DEFAULT 0,
            error_code          varchar(64),
            error_message       text,
            started_at          timestamptz NOT NULL DEFAULT now(),
            completed_at        timestamptz,
            created_at          timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_crawl_runs_public_id UNIQUE (public_id),
            CONSTRAINT chk_crawl_runs_pages_non_negative CHECK (pages_fetched >= 0)
        );

        CREATE INDEX idx_crawl_runs_web_entity
            ON crawler.crawl_runs (web_entity_id, created_at DESC);

        CREATE INDEX idx_crawl_runs_domain
            ON crawler.crawl_runs (domain_id, created_at DESC);

        CREATE TABLE crawler.fetched_pages (
            id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            public_id           uuid NOT NULL DEFAULT gen_random_uuid(),
            crawl_run_id        bigint NOT NULL
                                    REFERENCES crawler.crawl_runs(id) ON DELETE CASCADE,
            domain_id           bigint NOT NULL
                                    REFERENCES registry.domains(id) ON DELETE CASCADE,
            web_entity_id       bigint NOT NULL
                                    REFERENCES registry.web_entities(id) ON DELETE CASCADE,
            page_category       crawler.page_category NOT NULL,
            requested_url       text NOT NULL,
            final_url           text NOT NULL,
            http_status         integer NOT NULL,
            content_type        varchar(120),
            content_hash        varchar(64) NOT NULL,
            title               text,
            meta_description    text,
            text_content        text NOT NULL DEFAULT '',
            html_snapshot       text NOT NULL DEFAULT '',
            extracted_links     jsonb NOT NULL DEFAULT '[]'::jsonb,
            fetch_duration_ms   integer NOT NULL DEFAULT 0,
            fetched_at          timestamptz NOT NULL DEFAULT now(),

            CONSTRAINT uq_fetched_pages_public_id UNIQUE (public_id),
            CONSTRAINT chk_fetched_pages_status CHECK (http_status >= 100 AND http_status <= 599),
            CONSTRAINT chk_fetched_pages_duration CHECK (fetch_duration_ms >= 0)
        );

        CREATE INDEX idx_fetched_pages_run
            ON crawler.fetched_pages (crawl_run_id);

        CREATE INDEX idx_fetched_pages_web_entity_category
            ON crawler.fetched_pages (web_entity_id, page_category, fetched_at DESC);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS crawler.fetched_pages;
        DROP TABLE IF EXISTS crawler.crawl_runs;
        DROP TYPE IF EXISTS crawler.page_category;
        DROP TYPE IF EXISTS crawler.crawl_status;
        DROP SCHEMA IF EXISTS crawler;
        """
    )