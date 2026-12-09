-- 0001_create_domain_registry.sql
-- Fulfillment Lead Intelligence
-- First migration for the PostgreSQL Domain Registry
-- Target: PostgreSQL 15+
-- Note: Transaction boundaries (BEGIN/COMMIT) are managed by Alembic.

-- -----------------------------------------------------------------------------
-- Extensions and schema
-- -----------------------------------------------------------------------------

CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE SCHEMA IF NOT EXISTS registry;

SET search_path TO registry, public;

-- -----------------------------------------------------------------------------
-- Enum types
-- -----------------------------------------------------------------------------

CREATE TYPE registry.domain_lifecycle_status AS ENUM (
    'discovered',
    'queued',
    'analyzing',
    'active',
    'inactive',
    'unreachable',
    'parked',
    'redirected',
    'excluded',
    'blocked',
    'error'
);

CREATE TYPE registry.domain_analysis_status AS ENUM (
    'not_analyzed',
    'queued',
    'running',
    'completed',
    'partial',
    'failed'
);

CREATE TYPE registry.discovery_provider_type AS ENUM (
    'serp_api',
    'directory',
    'dataset',
    'manual',
    'csv_import',
    'website_link',
    'event_directory',
    'other'
);

CREATE TYPE registry.discovery_run_status AS ENUM (
    'created',
    'running',
    'completed',
    'partial',
    'failed',
    'cancelled'
);

CREATE TYPE registry.analysis_run_status AS ENUM (
    'queued',
    'running',
    'completed',
    'partial',
    'failed',
    'cancelled'
);

CREATE TYPE registry.exclusion_scope AS ENUM (
    'analysis',
    'monitoring',
    'sales',
    'all'
);

-- -----------------------------------------------------------------------------
-- Generic updated_at trigger
-- -----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION registry.set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END;
$$;

-- -----------------------------------------------------------------------------
-- Discovery providers
-- -----------------------------------------------------------------------------

CREATE TABLE registry.discovery_providers (
    id              smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    public_id       uuid NOT NULL DEFAULT gen_random_uuid(),
    code            citext NOT NULL,
    display_name    text NOT NULL,
    provider_type   registry.discovery_provider_type NOT NULL,
    is_active       boolean NOT NULL DEFAULT true,
    configuration   jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT uq_discovery_providers_public_id UNIQUE (public_id),
    CONSTRAINT uq_discovery_providers_code UNIQUE (code),
    CONSTRAINT chk_discovery_providers_code_not_blank
        CHECK (btrim(code::text) <> ''),
    CONSTRAINT chk_discovery_providers_name_not_blank
        CHECK (btrim(display_name) <> ''),
    CONSTRAINT chk_discovery_providers_configuration_object
        CHECK (jsonb_typeof(configuration) = 'object')
);

CREATE TRIGGER trg_discovery_providers_updated_at
BEFORE UPDATE ON registry.discovery_providers
FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();

-- -----------------------------------------------------------------------------
-- Discovery queries
-- -----------------------------------------------------------------------------

CREATE TABLE registry.discovery_queries (
    id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    public_id               uuid NOT NULL DEFAULT gen_random_uuid(),
    provider_id             smallint NOT NULL
                                REFERENCES registry.discovery_providers(id),
    query_text              text NOT NULL,
    query_hash              char(64) NOT NULL,
    category                text,
    region                  text,
    country_code            char(2),
    language_code           varchar(10),
    location_parameter      text,
    search_engine           varchar(50),
    is_active               boolean NOT NULL DEFAULT true,
    priority                smallint NOT NULL DEFAULT 50,
    run_interval            interval,
    last_run_at             timestamptz,
    next_run_at             timestamptz,
    total_runs              integer NOT NULL DEFAULT 0,
    total_results           bigint NOT NULL DEFAULT 0,
    total_domains           bigint NOT NULL DEFAULT 0,
    total_new_domains       bigint NOT NULL DEFAULT 0,
    total_shops             bigint NOT NULL DEFAULT 0,
    total_qualified_leads   bigint NOT NULL DEFAULT 0,
    total_cost              numeric(14,6) NOT NULL DEFAULT 0,
    cost_currency           char(3) NOT NULL DEFAULT 'EUR',
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT uq_discovery_queries_public_id UNIQUE (public_id),
    CONSTRAINT uq_discovery_queries_provider_hash UNIQUE (provider_id, query_hash),
    CONSTRAINT chk_discovery_queries_text_not_blank CHECK (btrim(query_text) <> ''),
    CONSTRAINT chk_discovery_queries_hash CHECK (query_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT chk_discovery_queries_priority CHECK (priority BETWEEN 0 AND 100),
    CONSTRAINT chk_discovery_queries_country
        CHECK (country_code IS NULL OR country_code ~ '^[A-Z]{2}$'),
    CONSTRAINT chk_discovery_queries_currency CHECK (cost_currency ~ '^[A-Z]{3}$'),
    CONSTRAINT chk_discovery_queries_interval
        CHECK (run_interval IS NULL OR run_interval > interval '0 seconds'),
    CONSTRAINT chk_discovery_queries_counts CHECK (
        total_runs >= 0 AND total_results >= 0 AND total_domains >= 0
        AND total_new_domains >= 0 AND total_shops >= 0
        AND total_qualified_leads >= 0 AND total_cost >= 0
    )
);

CREATE INDEX idx_discovery_queries_due
    ON registry.discovery_queries (priority DESC, next_run_at)
    WHERE is_active = true;

CREATE INDEX idx_discovery_queries_category_region
    ON registry.discovery_queries (category, region);

CREATE TRIGGER trg_discovery_queries_updated_at
BEFORE UPDATE ON registry.discovery_queries
FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();

-- -----------------------------------------------------------------------------
-- Domains: one row per registrable domain (eTLD+1)
-- -----------------------------------------------------------------------------

CREATE TABLE registry.domains (
    id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    public_id               uuid NOT NULL DEFAULT gen_random_uuid(),
    registrable_domain      citext NOT NULL,
    ascii_domain            text NOT NULL,
    unicode_domain          text,
    top_level_domain        citext NOT NULL,
    country_code            char(2),
    preferred_scheme        varchar(5),
    canonical_host          citext,
    canonical_url           text,
    lifecycle_status        registry.domain_lifecycle_status
                                NOT NULL DEFAULT 'discovered',
    analysis_status         registry.domain_analysis_status
                                NOT NULL DEFAULT 'not_analyzed',
    is_reachable            boolean,
    is_shop                 boolean,
    is_german_relevant      boolean,
    first_seen_at           timestamptz NOT NULL DEFAULT now(),
    last_seen_at            timestamptz NOT NULL DEFAULT now(),
    first_analyzed_at       timestamptz,
    last_analyzed_at        timestamptz,
    next_analysis_at        timestamptz,
    last_http_status        smallint,
    consecutive_failures    integer NOT NULL DEFAULT 0,
    discovery_count         integer NOT NULL DEFAULT 1,
    analysis_count          integer NOT NULL DEFAULT 0,
    priority                smallint NOT NULL DEFAULT 50,
    excluded_at             timestamptz,
    exclusion_reason        text,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT uq_domains_public_id UNIQUE (public_id),
    CONSTRAINT uq_domains_registrable_domain UNIQUE (registrable_domain),
    CONSTRAINT uq_domains_ascii_domain UNIQUE (ascii_domain),
    CONSTRAINT chk_domains_registrable_not_blank
        CHECK (btrim(registrable_domain::text) <> ''),
    CONSTRAINT chk_domains_ascii_not_blank CHECK (btrim(ascii_domain) <> ''),
    CONSTRAINT chk_domains_tld_not_blank CHECK (btrim(top_level_domain::text) <> ''),
    CONSTRAINT chk_domains_ascii_lowercase CHECK (ascii_domain = lower(ascii_domain)),
    CONSTRAINT chk_domains_ascii_format CHECK (
        ascii_domain !~ '^[a-z][a-z0-9+.-]*://'
        AND ascii_domain !~ '[/\?#]'
        AND ascii_domain ~ '^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$'
    ),
    CONSTRAINT chk_domains_country_code
        CHECK (country_code IS NULL OR country_code ~ '^[A-Z]{2}$'),
    CONSTRAINT chk_domains_preferred_scheme
        CHECK (preferred_scheme IS NULL OR preferred_scheme IN ('http', 'https')),
    CONSTRAINT chk_domains_http_status
        CHECK (last_http_status IS NULL OR last_http_status BETWEEN 100 AND 599),
    CONSTRAINT chk_domains_priority CHECK (priority BETWEEN 0 AND 100),
    CONSTRAINT chk_domains_counts CHECK (
        discovery_count >= 0 AND analysis_count >= 0 AND consecutive_failures >= 0
    ),
    CONSTRAINT chk_domains_seen_order CHECK (last_seen_at >= first_seen_at),
    CONSTRAINT chk_domains_analysis_order CHECK (
        last_analyzed_at IS NULL OR first_analyzed_at IS NULL
        OR last_analyzed_at >= first_analyzed_at
    ),
    CONSTRAINT chk_domains_exclusion_fields CHECK (
        lifecycle_status <> 'excluded'
        OR (excluded_at IS NOT NULL AND exclusion_reason IS NOT NULL)
    )
);

CREATE INDEX idx_domains_lifecycle_status
    ON registry.domains (lifecycle_status);

CREATE INDEX idx_domains_analysis_status
    ON registry.domains (analysis_status);

CREATE INDEX idx_domains_next_analysis
    ON registry.domains (next_analysis_at, priority DESC)
    WHERE lifecycle_status = 'active';

CREATE INDEX idx_domains_unanalyzed
    ON registry.domains (priority DESC, first_seen_at ASC)
    WHERE analysis_status IN ('not_analyzed', 'queued');

CREATE INDEX idx_domains_last_seen
    ON registry.domains (last_seen_at DESC);

CREATE INDEX idx_domains_shop_candidates
    ON registry.domains (is_shop, is_german_relevant, priority DESC)
    WHERE is_reachable = true;

CREATE INDEX idx_domains_failed
    ON registry.domains (consecutive_failures DESC, last_analyzed_at)
    WHERE consecutive_failures > 0;

CREATE TRIGGER trg_domains_updated_at
BEFORE UPDATE ON registry.domains
FOR EACH ROW EXECUTE FUNCTION registry.set_updated_at();

-- -----------------------------------------------------------------------------
-- Discovery runs: one row per provider request/import execution
-- -----------------------------------------------------------------------------

CREATE TABLE registry.discovery_runs (
    id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    public_id               uuid NOT NULL DEFAULT gen_random_uuid(),
    provider_id             smallint NOT NULL
                                REFERENCES registry.discovery_providers(id),
    query_id                bigint
                                REFERENCES registry.discovery_queries(id),
    status                  registry.discovery_run_status
                                NOT NULL DEFAULT 'created',
    external_task_id        text,
    started_at              timestamptz,
    completed_at            timestamptz,
    results_received        integer NOT NULL DEFAULT 0,
    urls_received           integer NOT NULL DEFAULT 0,
    unique_domains_found    integer NOT NULL DEFAULT 0,
    new_domains_created     integer NOT NULL DEFAULT 0,
    request_cost            numeric(12,6) NOT NULL DEFAULT 0,
    cost_currency           char(3) NOT NULL DEFAULT 'EUR',
    request_parameters      jsonb NOT NULL DEFAULT '{}'::jsonb,
    error_details           jsonb,
    created_at              timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT uq_discovery_runs_public_id UNIQUE (public_id),
    CONSTRAINT uq_discovery_runs_external_task UNIQUE (provider_id, external_task_id),
    CONSTRAINT chk_discovery_runs_currency CHECK (cost_currency ~ '^[A-Z]{3}$'),
    CONSTRAINT chk_discovery_runs_cost CHECK (request_cost >= 0),
    CONSTRAINT chk_discovery_runs_counts CHECK (
        results_received >= 0 AND urls_received >= 0
        AND unique_domains_found >= 0 AND new_domains_created >= 0
        AND unique_domains_found <= urls_received
        AND new_domains_created <= unique_domains_found
    ),
    CONSTRAINT chk_discovery_runs_time CHECK (
        completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at
    ),
    CONSTRAINT chk_discovery_runs_request_object
        CHECK (jsonb_typeof(request_parameters) = 'object'),
    CONSTRAINT chk_discovery_runs_error_object
        CHECK (error_details IS NULL OR jsonb_typeof(error_details) = 'object')
);

CREATE INDEX idx_discovery_runs_provider_created
    ON registry.discovery_runs (provider_id, created_at DESC);

CREATE INDEX idx_discovery_runs_query_created
    ON registry.discovery_runs (query_id, created_at DESC);

CREATE INDEX idx_discovery_runs_status
    ON registry.discovery_runs (status, created_at);

-- -----------------------------------------------------------------------------
-- URLs obtained during discovery or selected as entry/canonical URLs
-- -----------------------------------------------------------------------------

CREATE TABLE registry.domain_urls (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    domain_id           bigint NOT NULL
                            REFERENCES registry.domains(id) ON DELETE CASCADE,
    url                 text NOT NULL,
    normalized_url      text NOT NULL,
    url_hash            char(64) NOT NULL,
    host                citext NOT NULL,
    path                text,
    query_string        text,
    is_canonical        boolean NOT NULL DEFAULT false,
    is_homepage         boolean NOT NULL DEFAULT false,
    first_seen_at       timestamptz NOT NULL DEFAULT now(),
    last_seen_at        timestamptz NOT NULL DEFAULT now(),
    created_at          timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT uq_domain_urls_hash UNIQUE (url_hash),
    CONSTRAINT chk_domain_urls_url_not_blank CHECK (btrim(url) <> ''),
    CONSTRAINT chk_domain_urls_normalized_not_blank CHECK (btrim(normalized_url) <> ''),
    CONSTRAINT chk_domain_urls_hash CHECK (url_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT chk_domain_urls_host_not_blank CHECK (btrim(host::text) <> ''),
    CONSTRAINT chk_domain_urls_seen_order CHECK (last_seen_at >= first_seen_at)
);

CREATE INDEX idx_domain_urls_domain
    ON registry.domain_urls (domain_id);

CREATE INDEX idx_domain_urls_host
    ON registry.domain_urls (host);

CREATE INDEX idx_domain_urls_homepage
    ON registry.domain_urls (domain_id)
    WHERE is_homepage = true;

CREATE UNIQUE INDEX uq_domain_urls_single_canonical
    ON registry.domain_urls (domain_id)
    WHERE is_canonical = true;

CREATE UNIQUE INDEX uq_domain_urls_single_homepage
    ON registry.domain_urls (domain_id)
    WHERE is_homepage = true;

-- -----------------------------------------------------------------------------
-- Discovery facts/events
-- -----------------------------------------------------------------------------

CREATE TABLE registry.domain_discoveries (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    domain_id           bigint NOT NULL
                            REFERENCES registry.domains(id) ON DELETE CASCADE,
    domain_url_id       bigint
                            REFERENCES registry.domain_urls(id) ON DELETE SET NULL,
    discovery_run_id    bigint
                            REFERENCES registry.discovery_runs(id) ON DELETE SET NULL,
    provider_id         smallint NOT NULL
                            REFERENCES registry.discovery_providers(id),
    query_id            bigint
                            REFERENCES registry.discovery_queries(id),
    result_position     integer,
    result_page         integer,
    result_title        text,
    result_snippet      text,
    source_reference    text,
    source_metadata     jsonb NOT NULL DEFAULT '{}'::jsonb,
    discovered_at       timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT chk_domain_discoveries_position
        CHECK (result_position IS NULL OR result_position > 0),
    CONSTRAINT chk_domain_discoveries_page
        CHECK (result_page IS NULL OR result_page > 0),
    CONSTRAINT chk_domain_discoveries_metadata_object
        CHECK (jsonb_typeof(source_metadata) = 'object')
);

CREATE INDEX idx_domain_discoveries_domain
    ON registry.domain_discoveries (domain_id, discovered_at DESC);

CREATE INDEX idx_domain_discoveries_run
    ON registry.domain_discoveries (discovery_run_id);

CREATE INDEX idx_domain_discoveries_query
    ON registry.domain_discoveries (query_id, discovered_at DESC);

CREATE INDEX idx_domain_discoveries_provider
    ON registry.domain_discoveries (provider_id, discovered_at DESC);

-- Avoid duplicate insertion of the same ranked result in one discovery run.
CREATE UNIQUE INDEX uq_domain_discoveries_run_position
    ON registry.domain_discoveries (discovery_run_id, result_page, result_position)
    WHERE discovery_run_id IS NOT NULL
      AND result_page IS NOT NULL
      AND result_position IS NOT NULL;

-- -----------------------------------------------------------------------------
-- Aliases, subdomains and redirects
-- -----------------------------------------------------------------------------

CREATE TABLE registry.domain_aliases (
    id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    domain_id               bigint NOT NULL
                                REFERENCES registry.domains(id) ON DELETE CASCADE,
    alias_host              citext NOT NULL,
    alias_type              varchar(30) NOT NULL,
    redirects_to_domain_id  bigint
                                REFERENCES registry.domains(id) ON DELETE SET NULL,
    http_status             smallint,
    first_seen_at           timestamptz NOT NULL DEFAULT now(),
    last_verified_at        timestamptz,
    created_at              timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT uq_domain_alias_host UNIQUE (alias_host),
    CONSTRAINT chk_domain_alias_host_not_blank CHECK (btrim(alias_host::text) <> ''),
    CONSTRAINT chk_domain_alias_type CHECK (
        alias_type IN (
            'www', 'subdomain', 'redirect', 'international',
            'former_domain', 'alternate'
        )
    ),
    CONSTRAINT chk_domain_alias_http_status
        CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
    CONSTRAINT chk_domain_alias_no_self_redirect
        CHECK (redirects_to_domain_id IS NULL OR redirects_to_domain_id <> domain_id)
);

CREATE INDEX idx_domain_aliases_domain
    ON registry.domain_aliases (domain_id);

CREATE INDEX idx_domain_aliases_redirect_target
    ON registry.domain_aliases (redirects_to_domain_id)
    WHERE redirects_to_domain_id IS NOT NULL;

-- -----------------------------------------------------------------------------
-- Domain status history
-- -----------------------------------------------------------------------------

CREATE TABLE registry.domain_status_history (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    domain_id           bigint NOT NULL
                            REFERENCES registry.domains(id) ON DELETE CASCADE,
    previous_status     registry.domain_lifecycle_status,
    new_status          registry.domain_lifecycle_status NOT NULL,
    reason_code         varchar(50),
    reason_text         text,
    changed_by          text NOT NULL DEFAULT 'system',
    changed_at          timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT chk_domain_status_history_actor CHECK (btrim(changed_by) <> '')
);

CREATE INDEX idx_domain_status_history_domain
    ON registry.domain_status_history (domain_id, changed_at DESC);

CREATE OR REPLACE FUNCTION registry.log_domain_status_change()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.lifecycle_status IS DISTINCT FROM NEW.lifecycle_status THEN
        INSERT INTO registry.domain_status_history (
            domain_id,
            previous_status,
            new_status,
            reason_code,
            reason_text,
            changed_by
        )
        VALUES (
            NEW.id,
            OLD.lifecycle_status,
            NEW.lifecycle_status,
            'status_changed',
            NULL,
            'system'
        );
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_domains_status_history
AFTER UPDATE OF lifecycle_status ON registry.domains
FOR EACH ROW EXECUTE FUNCTION registry.log_domain_status_change();

-- -----------------------------------------------------------------------------
-- Technical analysis runs
-- -----------------------------------------------------------------------------

CREATE TABLE registry.domain_analysis_runs (
    id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    public_id               uuid NOT NULL DEFAULT gen_random_uuid(),
    domain_id               bigint NOT NULL
                                REFERENCES registry.domains(id) ON DELETE CASCADE,
    status                  registry.analysis_run_status NOT NULL DEFAULT 'queued',
    analysis_version        varchar(50) NOT NULL,
    requested_at            timestamptz NOT NULL DEFAULT now(),
    started_at              timestamptz,
    completed_at            timestamptz,
    resolved_ip_addresses   inet[],
    final_url               text,
    http_status             smallint,
    response_time_ms        integer,
    content_type            text,
    content_length_bytes    bigint,
    redirects_count         smallint NOT NULL DEFAULT 0,
    robots_allowed          boolean,
    tls_valid               boolean,
    is_reachable            boolean,
    error_type              varchar(100),
    error_message           text,
    technical_result        jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at              timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT uq_domain_analysis_runs_public_id UNIQUE (public_id),
    CONSTRAINT chk_domain_analysis_version CHECK (btrim(analysis_version) <> ''),
    CONSTRAINT chk_domain_analysis_http_status
        CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
    CONSTRAINT chk_domain_analysis_response_time
        CHECK (response_time_ms IS NULL OR response_time_ms >= 0),
    CONSTRAINT chk_domain_analysis_content_length
        CHECK (content_length_bytes IS NULL OR content_length_bytes >= 0),
    CONSTRAINT chk_domain_analysis_redirects CHECK (redirects_count >= 0),
    CONSTRAINT chk_domain_analysis_runtime CHECK (
        completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at
    ),
    CONSTRAINT chk_domain_analysis_start_order CHECK (
        started_at IS NULL OR started_at >= requested_at
    ),
    CONSTRAINT chk_domain_analysis_result_object
        CHECK (jsonb_typeof(technical_result) = 'object')
);

CREATE INDEX idx_domain_analysis_runs_domain
    ON registry.domain_analysis_runs (domain_id, requested_at DESC);

CREATE INDEX idx_domain_analysis_runs_status
    ON registry.domain_analysis_runs (status, requested_at);

CREATE INDEX idx_domain_analysis_runs_failed
    ON registry.domain_analysis_runs (domain_id, completed_at DESC)
    WHERE status = 'failed';

-- -----------------------------------------------------------------------------
-- Exclusions / block lists
-- -----------------------------------------------------------------------------

CREATE TABLE registry.domain_exclusions (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    domain_id           bigint NOT NULL
                            REFERENCES registry.domains(id) ON DELETE CASCADE,
    scope               registry.exclusion_scope NOT NULL DEFAULT 'all',
    reason_code         varchar(50) NOT NULL,
    reason_text         text,
    expires_at          timestamptz,
    created_by          text NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    revoked_by          text,
    revoked_at          timestamptz,

    CONSTRAINT chk_domain_exclusions_reason CHECK (btrim(reason_code) <> ''),
    CONSTRAINT chk_domain_exclusions_creator CHECK (btrim(created_by) <> ''),
    CONSTRAINT chk_domain_exclusions_expiry CHECK (
        expires_at IS NULL OR expires_at > created_at
    ),
    CONSTRAINT chk_domain_exclusions_revoke_fields CHECK (
        (revoked_at IS NULL AND revoked_by IS NULL)
        OR (revoked_at IS NOT NULL AND revoked_by IS NOT NULL)
    ),
    CONSTRAINT chk_domain_exclusions_revoke_order CHECK (
        revoked_at IS NULL OR revoked_at >= created_at
    )
);

CREATE UNIQUE INDEX uq_domain_exclusions_active_scope
    ON registry.domain_exclusions (domain_id, scope)
    WHERE revoked_at IS NULL;

CREATE INDEX idx_domain_exclusions_active
    ON registry.domain_exclusions (domain_id, scope, expires_at)
    WHERE revoked_at IS NULL;

-- -----------------------------------------------------------------------------
-- Utility functions
-- -----------------------------------------------------------------------------

-- Atomically insert a new registrable domain or mark an existing one as seen.
-- Normalization (Public Suffix List, IDNA, URL canonicalization) must happen in
-- the application before this function is called.
CREATE OR REPLACE FUNCTION registry.upsert_domain(
    p_registrable_domain citext,
    p_ascii_domain text,
    p_unicode_domain text DEFAULT NULL,
    p_top_level_domain citext DEFAULT NULL,
    p_country_code char(2) DEFAULT NULL,
    p_seen_at timestamptz DEFAULT now()
)
RETURNS registry.domains
LANGUAGE plpgsql
AS $$
DECLARE
    v_domain registry.domains;
BEGIN
    INSERT INTO registry.domains (
        registrable_domain,
        ascii_domain,
        unicode_domain,
        top_level_domain,
        country_code,
        first_seen_at,
        last_seen_at
    )
    VALUES (
        lower(p_registrable_domain::text)::citext,
        lower(p_ascii_domain),
        p_unicode_domain,
        COALESCE(p_top_level_domain, split_part(lower(p_ascii_domain), '.', -1)::citext),
        p_country_code,
        p_seen_at,
        p_seen_at
    )
    ON CONFLICT (registrable_domain)
    DO UPDATE SET
        last_seen_at = GREATEST(registry.domains.last_seen_at, EXCLUDED.last_seen_at),
        discovery_count = registry.domains.discovery_count + 1
    RETURNING * INTO v_domain;

    RETURN v_domain;
END;
$$;

-- Claim a batch for parallel workers without processing the same domain twice.
CREATE OR REPLACE FUNCTION registry.claim_domains_for_analysis(
    p_batch_size integer DEFAULT 100
)
RETURNS SETOF registry.domains
LANGUAGE plpgsql
AS $$
BEGIN
    IF p_batch_size < 1 OR p_batch_size > 10000 THEN
        RAISE EXCEPTION 'p_batch_size must be between 1 and 10000';
    END IF;

    RETURN QUERY
    WITH candidates AS (
        SELECT d.id
        FROM registry.domains AS d
        WHERE d.analysis_status IN ('not_analyzed', 'queued')
          AND d.lifecycle_status NOT IN ('excluded', 'blocked', 'inactive')
          AND (d.next_analysis_at IS NULL OR d.next_analysis_at <= now())
          AND NOT EXISTS (
              SELECT 1
              FROM registry.domain_exclusions AS e
              WHERE e.domain_id = d.id
                AND e.revoked_at IS NULL
                AND (e.expires_at IS NULL OR e.expires_at > now())
                AND e.scope IN ('analysis', 'all')
          )
        ORDER BY d.priority DESC, d.first_seen_at ASC
        FOR UPDATE SKIP LOCKED
        LIMIT p_batch_size
    )
    UPDATE registry.domains AS d
    SET analysis_status = 'running',
        lifecycle_status = 'analyzing'
    FROM candidates AS c
    WHERE d.id = c.id
    RETURNING d.*;
END;
$$;

-- -----------------------------------------------------------------------------
-- Seed providers
-- -----------------------------------------------------------------------------

INSERT INTO registry.discovery_providers (
    code,
    display_name,
    provider_type,
    configuration
)
VALUES
    ('dataforseo', 'DataForSEO SERP API', 'serp_api',
     '{"default_location":"Germany","default_language":"de"}'::jsonb),
    ('manual', 'Manual entry', 'manual', '{}'::jsonb),
    ('csv-import', 'CSV import', 'csv_import', '{}'::jsonb),
    ('event-directory', 'Trade fair and exhibitor directory', 'event_directory', '{}'::jsonb)
ON CONFLICT (code) DO NOTHING;

-- -----------------------------------------------------------------------------
-- Table and column comments
-- -----------------------------------------------------------------------------

COMMENT ON SCHEMA registry IS
    'Domain discovery, deduplication, lifecycle, monitoring and technical analysis registry.';

COMMENT ON TABLE registry.domains IS
    'One row per registrable domain (eTLD+1); the central deduplicated domain registry.';
COMMENT ON COLUMN registry.domains.registrable_domain IS
    'Human-facing eTLD+1, normalized without scheme, path, query or fragment.';
COMMENT ON COLUMN registry.domains.ascii_domain IS
    'Lower-case IDNA ASCII representation used for DNS and uniqueness.';
COMMENT ON COLUMN registry.domains.discovery_count IS
    'Number of times the domain was observed by discovery ingestion.';

COMMENT ON TABLE registry.discovery_providers IS
    'Configured domain sources such as SERP APIs, imports and directories; no secrets are stored here.';
COMMENT ON TABLE registry.discovery_queries IS
    'Persisted, scheduled and economically measurable discovery searches.';
COMMENT ON TABLE registry.discovery_runs IS
    'Individual provider requests or imports, including cost and result counters.';
COMMENT ON TABLE registry.domain_urls IS
    'Concrete URLs observed during discovery or selected as homepage/canonical entry URLs.';
COMMENT ON TABLE registry.domain_discoveries IS
    'Immutable discovery evidence explaining when, where and why a domain was found.';
COMMENT ON TABLE registry.domain_analysis_runs IS
    'Versioned technical reachability and HTTP/TLS analysis runs; commerce facts belong elsewhere.';
COMMENT ON TABLE registry.domain_exclusions IS
    'Scoped exclusions for analysis, monitoring, sales or all processing.';
