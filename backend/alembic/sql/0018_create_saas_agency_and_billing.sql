-- 0018_create_saas_agency_and_billing.sql
-- Phase 4: Agency API-Keys, Outbound-Webhooks & Stripe Customer Lookup under RLS

CREATE TABLE public.tenant_api_keys (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    created_by_user_id uuid REFERENCES public.users(id) ON DELETE SET NULL,
    name varchar(120) NOT NULL,
    key_prefix varchar(24) NOT NULL,
    key_hash varchar(64) NOT NULL,
    last_used_at timestamptz,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_tenant_api_keys_key_hash UNIQUE (key_hash)
);

CREATE INDEX ix_tenant_api_keys_tenant_active
    ON public.tenant_api_keys (tenant_id, revoked_at);

CREATE TABLE public.tenant_webhook_endpoints (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    target_url text NOT NULL,
    signing_secret_encrypted text NOT NULL,
    events jsonb NOT NULL DEFAULT '[]'::jsonb,
    is_active boolean NOT NULL DEFAULT true,
    last_triggered_at timestamptz,
    last_error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ix_tenant_webhook_endpoints_tenant_active
    ON public.tenant_webhook_endpoints (tenant_id, is_active);

-- RLS Policies
ALTER TABLE public.tenant_api_keys ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.tenant_webhook_endpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.tenant_webhook_endpoints FORCE ROW LEVEL SECURITY;

CREATE POLICY rls_tenant_api_keys_isolation ON public.tenant_api_keys
    FOR ALL
    USING (tenant_id = public.current_app_tenant_id())
    WITH CHECK (tenant_id = public.current_app_tenant_id());

CREATE POLICY rls_tenant_webhook_endpoints_isolation ON public.tenant_webhook_endpoints
    FOR ALL
    USING (tenant_id = public.current_app_tenant_id())
    WITH CHECK (tenant_id = public.current_app_tenant_id());

-- Eng gefasste SECURITY DEFINER Resolver für API-Key-Auth & signierte Stripe-Webhooks
CREATE OR REPLACE FUNCTION public.auth_resolve_tenant_by_api_key_hash(p_key_hash varchar)
RETURNS TABLE(
    api_key_id uuid,
    tenant_id uuid,
    created_by_user_id uuid,
    revoked_at timestamptz
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
    SELECT k.id, k.tenant_id, k.created_by_user_id, k.revoked_at
    FROM public.tenant_api_keys k
    WHERE k.key_hash = p_key_hash
    LIMIT 1;
$$;

CREATE OR REPLACE FUNCTION public.billing_resolve_tenant_by_stripe_customer(p_customer_id varchar)
RETURNS TABLE(tenant_id uuid)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
    SELECT t.id
    FROM public.tenants t
    WHERE t.stripe_customer_id = p_customer_id
    LIMIT 1;
$$;

GRANT SELECT, INSERT, UPDATE, DELETE ON
    public.tenant_api_keys,
    public.tenant_webhook_endpoints
TO fli_rls_user;

REVOKE ALL ON FUNCTION public.auth_resolve_tenant_by_api_key_hash(varchar) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.billing_resolve_tenant_by_stripe_customer(varchar) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION public.auth_resolve_tenant_by_api_key_hash(varchar) TO fli_rls_user;
GRANT EXECUTE ON FUNCTION public.billing_resolve_tenant_by_stripe_customer(varchar) TO fli_rls_user;
