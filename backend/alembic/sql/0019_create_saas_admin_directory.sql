-- 0019_create_saas_admin_directory.sql
-- System-Admin Mandantenverzeichnis unter aktivem PostgreSQL RLS (SECURITY DEFINER mit DB-Admin-Check)

DROP FUNCTION IF EXISTS public.admin_list_tenants_summary();

CREATE OR REPLACE FUNCTION public.admin_list_tenants_summary()
RETURNS TABLE(
    tenant_id uuid,
    tenant_name text,
    plan_tier text,
    credit_balance integer,
    daily_live_search_limit integer,
    is_system_admin boolean,
    owner_email text,
    users_count bigint,
    unlocked_shops_count bigint,
    created_at timestamptz
)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM public.tenants t_admin
        WHERE t_admin.id = public.current_app_tenant_id()
          AND t_admin.is_system_admin = true
    ) THEN
        RAISE EXCEPTION 'System-Administratorrechte erforderlich.'
            USING ERRCODE = '42501';
    END IF;

    RETURN QUERY
    SELECT
        t.id,
        t.name::text,
        t.plan_tier::text,
        t.credit_balance,
        t.daily_live_search_limit,
        t.is_system_admin,
        (
            SELECT u.email::text
            FROM public.users u
            WHERE u.tenant_id = t.id AND u.role = 'owner'
            ORDER BY u.created_at ASC
            LIMIT 1
        ),
        (SELECT count(*) FROM public.users u WHERE u.tenant_id = t.id),
        (
            SELECT count(*)
            FROM public.tenant_shop_profiles p
            WHERE p.tenant_id = t.id AND p.is_unlocked = true
        ),
        t.created_at
    FROM public.tenants t
    ORDER BY t.is_system_admin DESC, t.created_at DESC;
END;
$$;

REVOKE ALL ON FUNCTION public.admin_list_tenants_summary() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.admin_list_tenants_summary() TO fli_rls_user;
