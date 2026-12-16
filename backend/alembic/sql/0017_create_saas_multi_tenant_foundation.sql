-- 0017_create_saas_multi_tenant_foundation.sql
-- Fulfillment Lead Intelligence - Multi-Tenant Cloud-SaaS 3-Tier Foundation
-- Target: PostgreSQL 15+ (tested on PostgreSQL 17)
-- Transaction boundaries (BEGIN/COMMIT) are managed by Alembic.

CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS citext;

-- -----------------------------------------------------------------------------
-- 1. Enum types
-- -----------------------------------------------------------------------------

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_type t
        JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE t.typname = 'saas_plan_tier' AND n.nspname = 'public'
    ) THEN
        CREATE TYPE public.saas_plan_tier AS ENUM ('free', 'pro', 'agency');
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_type t
        JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE t.typname = 'saas_user_role' AND n.nspname = 'public'
    ) THEN
        CREATE TYPE public.saas_user_role AS ENUM ('owner', 'member');
    END IF;
END
$$;

-- -----------------------------------------------------------------------------
-- 2. Layer 1: Global Shared Cache (mandantenübergreifend, kein Tenant-RLS)
-- -----------------------------------------------------------------------------

CREATE TABLE public.global_shops (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    domain citext NOT NULL,
    canonical_url text,
    company_name text,
    legal_form varchar(64),
    vat_id varchar(32),
    country_code varchar(2),
    postal_code varchar(16),
    city text,
    shop_system varchar(64),
    is_ecommerce_shop boolean NOT NULL DEFAULT false,
    tech_stack jsonb NOT NULL DEFAULT '{}'::jsonb,
    fulfillment_signals jsonb NOT NULL DEFAULT '{}'::jsonb,
    traffic_estimate integer,
    traffic_fetched_at timestamptz,
    raw_dataforseo_payload jsonb,
    dataforseo_fetched_at timestamptz,
    crawler_fetched_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_global_shops_domain UNIQUE (domain)
);

CREATE INDEX ix_global_shops_country_shop_system
    ON public.global_shops (country_code, shop_system);
CREATE INDEX ix_global_shops_dataforseo_fetched_at
    ON public.global_shops (dataforseo_fetched_at);
CREATE INDEX ix_global_shops_crawler_fetched_at
    ON public.global_shops (crawler_fetched_at);
CREATE INDEX ix_global_shops_traffic_estimate
    ON public.global_shops (traffic_estimate DESC NULLS LAST);
CREATE INDEX ix_global_shops_tech_stack_gin
    ON public.global_shops USING gin (tech_stack);

CREATE TABLE public.global_contacts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    shop_id uuid NOT NULL REFERENCES public.global_shops(id) ON DELETE CASCADE,
    dedup_key varchar(64) NOT NULL,
    full_name text,
    role text,
    email citext,
    phone varchar(64),
    linkedin_url text,
    is_opted_out boolean NOT NULL DEFAULT false,
    opted_out_at timestamptz,
    verified_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_global_contacts_shop_dedup UNIQUE (shop_id, dedup_key),
    CONSTRAINT ck_global_contacts_has_identity CHECK (
        full_name IS NOT NULL OR email IS NOT NULL
    )
);

CREATE INDEX ix_global_contacts_active_shop
    ON public.global_contacts (shop_id)
    WHERE is_opted_out = false;
CREATE INDEX ix_global_contacts_email
    ON public.global_contacts (email)
    WHERE email IS NOT NULL;

-- DSGVO-Schutz-View: blendet widersprochene Kontakte global auf DB-Ebene aus
CREATE OR REPLACE VIEW public.v_active_global_contacts AS
SELECT
    id,
    shop_id,
    dedup_key,
    full_name,
    role,
    email,
    phone,
    linkedin_url,
    verified_at,
    created_at,
    updated_at
FROM public.global_contacts
WHERE is_opted_out = false;

CREATE TABLE public.global_search_cache (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    query_hash varchar(64) NOT NULL,
    query_text text NOT NULL,
    country_code varchar(2) NOT NULL DEFAULT 'DE',
    language_code varchar(10) NOT NULL DEFAULT 'de',
    depth integer NOT NULL DEFAULT 10,
    result_shop_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
    results_count integer NOT NULL DEFAULT 0,
    dataforseo_task_id text,
    request_cost_usd numeric(12, 6) NOT NULL DEFAULT 0,
    fetched_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_global_search_cache_query_hash UNIQUE (query_hash)
);

CREATE INDEX ix_global_search_cache_expires_at
    ON public.global_search_cache (expires_at);

-- -----------------------------------------------------------------------------
-- 3. Layer 2: Tenants, Users, Sessions & Stripe-ready Credit Ledger
-- -----------------------------------------------------------------------------

CREATE TABLE public.tenants (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    slug citext,
    plan_tier public.saas_plan_tier NOT NULL DEFAULT 'free',
    credit_balance integer NOT NULL DEFAULT 0,
    daily_live_search_limit integer NOT NULL DEFAULT 3,
    icp_weights jsonb NOT NULL DEFAULT '{}'::jsonb,
    hubspot_token_encrypted text,
    stripe_customer_id varchar(128),
    stripe_subscription_id varchar(128),
    is_system_admin boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_tenants_slug UNIQUE (slug),
    CONSTRAINT uq_tenants_stripe_customer_id UNIQUE (stripe_customer_id),
    CONSTRAINT uq_tenants_stripe_subscription_id UNIQUE (stripe_subscription_id),
    CONSTRAINT ck_tenants_non_negative_credit_balance CHECK (credit_balance >= 0),
    CONSTRAINT ck_tenants_non_negative_live_search_limit CHECK (daily_live_search_limit >= 0)
);

CREATE TABLE public.users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    email citext NOT NULL,
    full_name varchar(160),
    password_hash text NOT NULL,
    role public.saas_user_role NOT NULL DEFAULT 'member',
    is_active boolean NOT NULL DEFAULT true,
    failed_login_attempts integer NOT NULL DEFAULT 0,
    locked_until timestamptz,
    last_login_at timestamptz,
    password_changed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_users_email UNIQUE (email)
);

CREATE INDEX ix_users_tenant_id ON public.users (tenant_id);

CREATE TABLE public.tenant_user_sessions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    token_hash varchar(64) NOT NULL,
    ip_address varchar(64),
    user_agent varchar(255),
    last_used_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_tenant_user_sessions_token_hash UNIQUE (token_hash)
);

CREATE INDEX ix_tenant_user_sessions_tenant_user
    ON public.tenant_user_sessions (tenant_id, user_id);

CREATE TABLE public.tenant_password_reset_tokens (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    token_hash varchar(64) NOT NULL,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_tenant_password_reset_tokens_token_hash UNIQUE (token_hash)
);

CREATE INDEX ix_tenant_password_reset_tokens_tenant_user
    ON public.tenant_password_reset_tokens (tenant_id, user_id);

CREATE TABLE public.credit_ledger (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    amount integer NOT NULL,
    reason varchar(64) NOT NULL,
    reference_shop_id uuid REFERENCES public.global_shops(id) ON DELETE SET NULL,
    external_payment_id varchar(255),
    note text,
    created_by_user_id uuid REFERENCES public.users(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_credit_ledger_non_zero_amount CHECK (amount <> 0),
    CONSTRAINT ck_credit_ledger_valid_reason CHECK (
        reason IN (
            'manual_grant',
            'monthly_allowance',
            'stripe_topup',
            'stripe_subscription',
            'stripe_refund',
            'unlock_shop',
            'admin_adjustment'
        )
    ),
    CONSTRAINT ck_credit_ledger_unlock_requires_negative_and_shop CHECK (
        (reason = 'unlock_shop' AND amount < 0 AND reference_shop_id IS NOT NULL)
        OR (reason <> 'unlock_shop')
    )
);

CREATE INDEX ix_credit_ledger_tenant_created
    ON public.credit_ledger (tenant_id, created_at DESC);

-- Verhindert auf Datenbankebene doppelte Credit-Abbuchungen für denselben Shop
CREATE UNIQUE INDEX uq_credit_ledger_shop_unlock_once
    ON public.credit_ledger (tenant_id, reference_shop_id)
    WHERE reason = 'unlock_shop' AND amount < 0;

-- Garantiert Stripe-Webhook-Idempotenz (jede Payment-/Invoice-ID max. 1x verbucht)
CREATE UNIQUE INDEX uq_credit_ledger_external_payment
    ON public.credit_ledger (external_payment_id)
    WHERE external_payment_id IS NOT NULL;

CREATE TABLE public.tenant_live_search_logs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    user_id uuid REFERENCES public.users(id) ON DELETE SET NULL,
    query_hash varchar(64) NOT NULL,
    query_text text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ix_tenant_live_search_logs_window
    ON public.tenant_live_search_logs (tenant_id, created_at DESC);

-- -----------------------------------------------------------------------------
-- 4. Layer 3: Tenant Overlay (Profiles, Lists & List Items)
-- -----------------------------------------------------------------------------

CREATE TABLE public.tenant_shop_profiles (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    shop_id uuid NOT NULL REFERENCES public.global_shops(id) ON DELETE CASCADE,
    icp_score numeric(5, 2),
    icp_breakdown jsonb NOT NULL DEFAULT '{}'::jsonb,
    is_unlocked boolean NOT NULL DEFAULT false,
    unlocked_at timestamptz,
    is_blacklisted boolean NOT NULL DEFAULT false,
    notes text,
    hubspot_company_id text,
    hubspot_sync_status varchar(32),
    hubspot_synced_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_tenant_shop_profiles_tenant_shop UNIQUE (tenant_id, shop_id),
    CONSTRAINT ck_tenant_shop_profiles_icp_score_bounds CHECK (
        icp_score IS NULL OR (icp_score >= 0 AND icp_score <= 100)
    ),
    CONSTRAINT ck_tenant_shop_profiles_valid_hubspot_sync_status CHECK (
        hubspot_sync_status IS NULL OR hubspot_sync_status IN ('pending', 'synced', 'failed')
    )
);

CREATE INDEX ix_tenant_shop_profiles_tenant_unlocked
    ON public.tenant_shop_profiles (tenant_id, is_unlocked);
CREATE INDEX ix_tenant_shop_profiles_tenant_score
    ON public.tenant_shop_profiles (tenant_id, icp_score DESC NULLS LAST);

CREATE TABLE public.tenant_lists (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    name varchar(160) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_tenant_lists_tenant_name UNIQUE (tenant_id, name)
);

CREATE INDEX ix_tenant_lists_tenant_id
    ON public.tenant_lists (tenant_id);

CREATE TABLE public.tenant_list_items (
    list_id uuid NOT NULL REFERENCES public.tenant_lists(id) ON DELETE CASCADE,
    profile_id uuid NOT NULL REFERENCES public.tenant_shop_profiles(id) ON DELETE CASCADE,
    added_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_tenant_list_items PRIMARY KEY (list_id, profile_id)
);

CREATE INDEX ix_tenant_list_items_profile_id
    ON public.tenant_list_items (profile_id);

-- -----------------------------------------------------------------------------
-- 5. Ledger Triggers: Append-only Immutability & Atomic Balance Synchronization
-- -----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.fn_prevent_credit_ledger_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'credit_ledger is append-only; UPDATE is prohibited (entry_id=%)', OLD.id
            USING ERRCODE = '55000';
    END IF;

    IF TG_OP = 'DELETE' THEN
        -- Erlaubt nur kaskadierendes Löschen, wenn der gesamte Mandant bereits gelöscht wurde
        IF EXISTS (SELECT 1 FROM public.tenants t WHERE t.id = OLD.tenant_id) THEN
            RAISE EXCEPTION 'credit_ledger is append-only; DELETE is prohibited (entry_id=%)', OLD.id
                USING ERRCODE = '55000';
        END IF;
        RETURN OLD;
    END IF;

    RETURN NULL;
END;
$$;

CREATE TRIGGER trg_credit_ledger_immutable
    BEFORE UPDATE OR DELETE ON public.credit_ledger
    FOR EACH ROW
    EXECUTE FUNCTION public.fn_prevent_credit_ledger_mutation();

CREATE OR REPLACE FUNCTION public.fn_sync_tenant_credit_balance()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    UPDATE public.tenants
    SET credit_balance = credit_balance + NEW.amount,
        updated_at = now()
    WHERE id = NEW.tenant_id;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_credit_ledger_sync_balance
    AFTER INSERT ON public.credit_ledger
    FOR EACH ROW
    EXECUTE FUNCTION public.fn_sync_tenant_credit_balance();

-- -----------------------------------------------------------------------------
-- 6. Row-Level Security (RLS) Context, Policies & Auth-Bootstrap Functions
-- -----------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION public.current_app_tenant_id()
RETURNS uuid
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    raw_val text;
BEGIN
    raw_val := NULLIF(btrim(current_setting('app.current_tenant_id', true)), '');
    IF raw_val IS NULL THEN
        RETURN NULL;
    END IF;
    RETURN raw_val::uuid;
EXCEPTION
    WHEN invalid_text_representation THEN
        RETURN NULL;
END;
$$;

-- RLS auf allen Ebene-2- und Ebene-3-Tabellen aktivieren (Fail-Closed ohne Tenant-Kontext)
ALTER TABLE public.tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenant_user_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenant_password_reset_tokens ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.credit_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.credit_ledger FORCE ROW LEVEL SECURITY;

ALTER TABLE public.tenant_live_search_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenant_live_search_logs FORCE ROW LEVEL SECURITY;

ALTER TABLE public.tenant_shop_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenant_shop_profiles FORCE ROW LEVEL SECURITY;

ALTER TABLE public.tenant_lists ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenant_lists FORCE ROW LEVEL SECURITY;

ALTER TABLE public.tenant_list_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenant_list_items FORCE ROW LEVEL SECURITY;

CREATE POLICY rls_tenants_isolation ON public.tenants
    FOR ALL
    USING (id = public.current_app_tenant_id())
    WITH CHECK (id = public.current_app_tenant_id());

CREATE POLICY rls_users_isolation ON public.users
    FOR ALL
    USING (tenant_id = public.current_app_tenant_id())
    WITH CHECK (tenant_id = public.current_app_tenant_id());

CREATE POLICY rls_tenant_user_sessions_isolation ON public.tenant_user_sessions
    FOR ALL
    USING (tenant_id = public.current_app_tenant_id())
    WITH CHECK (tenant_id = public.current_app_tenant_id());

CREATE POLICY rls_tenant_password_reset_tokens_isolation ON public.tenant_password_reset_tokens
    FOR ALL
    USING (tenant_id = public.current_app_tenant_id())
    WITH CHECK (tenant_id = public.current_app_tenant_id());

CREATE POLICY rls_credit_ledger_isolation ON public.credit_ledger
    FOR ALL
    USING (tenant_id = public.current_app_tenant_id())
    WITH CHECK (tenant_id = public.current_app_tenant_id());

CREATE POLICY rls_tenant_live_search_logs_isolation ON public.tenant_live_search_logs
    FOR ALL
    USING (tenant_id = public.current_app_tenant_id())
    WITH CHECK (tenant_id = public.current_app_tenant_id());

CREATE POLICY rls_tenant_shop_profiles_isolation ON public.tenant_shop_profiles
    FOR ALL
    USING (tenant_id = public.current_app_tenant_id())
    WITH CHECK (tenant_id = public.current_app_tenant_id());

CREATE POLICY rls_tenant_lists_isolation ON public.tenant_lists
    FOR ALL
    USING (tenant_id = public.current_app_tenant_id())
    WITH CHECK (tenant_id = public.current_app_tenant_id());

-- Cross-Tenant-Schutz für M:N-Zuordnung: Sowohl Liste als auch Shop-Profil müssen dem aktiven Tenant gehören
CREATE POLICY rls_tenant_list_items_isolation ON public.tenant_list_items
    FOR ALL
    USING (
        EXISTS (
            SELECT 1 FROM public.tenant_lists tl
            WHERE tl.id = tenant_list_items.list_id
              AND tl.tenant_id = public.current_app_tenant_id()
        )
    )
    WITH CHECK (
        EXISTS (
            SELECT 1 FROM public.tenant_lists tl
            WHERE tl.id = tenant_list_items.list_id
              AND tl.tenant_id = public.current_app_tenant_id()
        )
        AND EXISTS (
            SELECT 1 FROM public.tenant_shop_profiles tsp
            WHERE tsp.id = tenant_list_items.profile_id
              AND tsp.tenant_id = public.current_app_tenant_id()
        )
    );

-- Eng gefasste Auth-Bootstrap-Funktionen (lösen vor dem Setzen von app.current_tenant_id
-- ausschließlich anhand exakter E-Mail oder exaktem SHA-256-Token-Hash den Tenant auf)
CREATE OR REPLACE FUNCTION public.auth_resolve_tenant_by_email(p_email citext)
RETURNS TABLE(user_id uuid, tenant_id uuid, is_active boolean)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
    SELECT u.id, u.tenant_id, u.is_active
    FROM public.users u
    WHERE u.email = p_email
    LIMIT 1;
$$;

CREATE OR REPLACE FUNCTION public.auth_resolve_tenant_by_session_hash(p_token_hash varchar)
RETURNS TABLE(session_id uuid, user_id uuid, tenant_id uuid, expires_at timestamptz)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
    SELECT s.id, s.user_id, s.tenant_id, s.expires_at
    FROM public.tenant_user_sessions s
    WHERE s.token_hash = p_token_hash
    LIMIT 1;
$$;

CREATE OR REPLACE FUNCTION public.auth_resolve_tenant_by_reset_hash(p_token_hash varchar)
RETURNS TABLE(reset_id uuid, user_id uuid, tenant_id uuid, expires_at timestamptz, used_at timestamptz)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
    SELECT r.id, r.user_id, r.tenant_id, r.expires_at, r.used_at
    FROM public.tenant_password_reset_tokens r
    WHERE r.token_hash = p_token_hash
    LIMIT 1;
$$;

-- -----------------------------------------------------------------------------
-- 7. Unprivileged Runtime RLS Role (NOSUPERUSER, NOBYPASSRLS)
-- -----------------------------------------------------------------------------

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fli_rls_user') THEN
        CREATE ROLE fli_rls_user NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    ELSE
        ALTER ROLE fli_rls_user NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    EXECUTE format('GRANT fli_rls_user TO %I', current_user);
END
$$;

GRANT USAGE ON SCHEMA public TO fli_rls_user;

GRANT SELECT, INSERT, UPDATE, DELETE ON
    public.global_shops,
    public.global_contacts,
    public.global_search_cache,
    public.tenants,
    public.users,
    public.tenant_user_sessions,
    public.tenant_password_reset_tokens,
    public.credit_ledger,
    public.tenant_live_search_logs,
    public.tenant_shop_profiles,
    public.tenant_lists,
    public.tenant_list_items
TO fli_rls_user;

GRANT SELECT ON public.v_active_global_contacts TO fli_rls_user;

REVOKE ALL ON FUNCTION public.auth_resolve_tenant_by_email(citext) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.auth_resolve_tenant_by_session_hash(varchar) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.auth_resolve_tenant_by_reset_hash(varchar) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_prevent_credit_ledger_mutation() FROM PUBLIC;

GRANT EXECUTE ON FUNCTION public.current_app_tenant_id() TO fli_rls_user;
GRANT EXECUTE ON FUNCTION public.auth_resolve_tenant_by_email(citext) TO fli_rls_user;
GRANT EXECUTE ON FUNCTION public.auth_resolve_tenant_by_session_hash(varchar) TO fli_rls_user;
GRANT EXECUTE ON FUNCTION public.auth_resolve_tenant_by_reset_hash(varchar) TO fli_rls_user;
GRANT EXECUTE ON FUNCTION public.fn_sync_tenant_credit_balance() TO fli_rls_user;
