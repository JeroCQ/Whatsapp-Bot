-- Central installations only. Requires CRM migration 0008_commercial_events.
-- Only the bot service role may read this Tanaka-scoped aggregate.
BEGIN;

CREATE OR REPLACE FUNCTION public.chatty_tanaka_confirmed_purchase_count(
    p_phone text,
    p_cutoff timestamptz
) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog
AS $$
    SELECT CASE WHEN count(*) = 0 THEN NULL
                ELSE count(*) FILTER (WHERE NOT reversed)
           END
    FROM (
        SELECT order_id, bool_or(kind IN ('cancelled', 'refunded')) AS reversed
        FROM chatty_crm.crm_commercial_events
        WHERE business_id = 'tanaka'
          AND phone_number = p_phone
          AND occurred_at <= p_cutoff
          AND order_id IS NOT NULL
          AND kind IN ('confirmed', 'paid', 'completed', 'cancelled', 'refunded')
        GROUP BY order_id
        HAVING bool_or(kind IN ('confirmed', 'paid', 'completed'))
    ) AS evidence;
$$;

REVOKE ALL ON FUNCTION public.chatty_tanaka_confirmed_purchase_count(text, timestamptz)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.chatty_tanaka_confirmed_purchase_count(text, timestamptz)
    TO service_role;

COMMIT;
