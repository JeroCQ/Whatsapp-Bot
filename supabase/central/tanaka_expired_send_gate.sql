-- Central Tanaka repair, applied after the canonical CRM control RPC upgrade.
-- Preserve unknown delivery and idempotency. Only the control lock expires.
BEGIN;

CREATE OR REPLACE FUNCTION public.crm_send_blocks_control(
    business text, status text, settled_at timestamptz, provider_id text
) RETURNS boolean
LANGUAGE sql STABLE
SET search_path = pg_catalog
AS $$
    SELECT status = 'sending' OR (
        status = 'unknown' AND (
            business <> 'tanaka'
            OR NULLIF(provider_id, '') IS NOT NULL
            OR settled_at >= statement_timestamp() - interval '10 minutes'
        )
    )
$$;

REVOKE ALL ON FUNCTION public.crm_send_blocks_control(text,text,timestamptz,text)
    FROM PUBLIC, anon, authenticated;

DO $$
DECLARE
    control_view text := pg_get_functiondef('public.crm_control_view(text,text)'::regprocedure);
    dispatch text := pg_get_functiondef('public.crm_control_dispatch(text,text,text,text,text,bigint,jsonb)'::regprocedure);
    original_guard constant text := $old$status IN ('sending','unknown')$old$;
    new_guard constant text := 'public.crm_send_blocks_control(business_id,status,updated_at,provider_message_id)';
    original_status constant text := $old$IF FOUND THEN v_response := v_response || jsonb_build_object('status',attempt.status,'provider_message_id',attempt.provider_message_id); END IF;$old$;
    new_status constant text := $new$IF FOUND THEN
      v_response := v_response || jsonb_build_object('status',attempt.status,'provider_message_id',attempt.provider_message_id);
      IF attempt.status='unknown' AND NOT public.crm_send_blocks_control(
          attempt.business_id,attempt.status,attempt.updated_at,attempt.provider_message_id) THEN
        v_response := v_response || jsonb_build_object(
          'status','closed_unconfirmed','error','delivery_unconfirmed_no_resend');
      END IF;
    END IF;$new$;
BEGIN
    IF (length(control_view) - length(replace(control_view, original_guard, ''))) <> length(original_guard)
       OR (length(dispatch) - length(replace(dispatch, original_guard, ''))) <> 6 * length(original_guard)
       OR strpos(dispatch, original_status) = 0 THEN
        RAISE EXCEPTION 'Revise the installed CRM control functions before applying this patch';
    END IF;
    EXECUTE replace(control_view, original_guard, new_guard);
    EXECUTE replace(replace(dispatch, original_guard, new_guard), original_status, new_status);
END $$;

COMMIT;
