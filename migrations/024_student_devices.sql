-- ============================================================================
-- Migration 024 — the phones a student has signed in on (N1, D-054)
--
-- Where a push notification goes. Nothing sends one yet; that is N5. The
-- table exists now so the native app can register itself from its first
-- build, and so the isolation rules are in place before there is anything
-- to isolate.
--
--   push_token    The Expo push token (or an APNs/FCM token, should the app
--                 ever talk to those directly). Unique across ALL accounts,
--                 not per account: one phone is one destination. If it were
--                 per account, signing out of A and into B on the same phone
--                 would leave A's row behind, and A's "your deck is ready"
--                 would keep arriving on B's phone. See the function below.
--
--   platform      ios | android. The send path needs it, and it says which
--                 store a "please update" should point at.
--
--   app_version   What the phone last reported. Lets us see who is still on
--                 a build that APP_MIN_VERSION is about to refuse.
--
--   last_seen_at  Refreshed on every registration. A token not seen for
--                 months is a phone that was wiped or sold.
--
-- Same isolation as every other student table (017): RLS, one owner policy,
-- DML granted to student_api and nothing else.
-- ============================================================================

CREATE TABLE IF NOT EXISTS student_devices (
    id           VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id      VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    platform     VARCHAR(20)  NOT NULL CHECK (platform IN ('ios', 'android')),
    push_token   VARCHAR(512) NOT NULL,
    app_version  VARCHAR(32),
    created_at   TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT student_devices_push_token_key UNIQUE (push_token)
);
CREATE INDEX IF NOT EXISTS idx_student_devices_user ON student_devices (user_id);

GRANT SELECT, INSERT, UPDATE, DELETE ON student_devices TO student_api;
ALTER TABLE student_devices ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS student_devices_owner ON student_devices;
CREATE POLICY student_devices_owner ON student_devices
    FOR ALL
    TO student_api
    USING      (user_id = current_setting('app.user_id', true))
    WITH CHECK (user_id = current_setting('app.user_id', true));

-- ---------------------------------------------------------------------------
-- Handing a phone from one account to another
--
-- The one thing RLS rightly forbids and this table needs: when B registers a
-- token that A's row already holds, A's row must go, and B cannot see it to
-- delete it. Left in place, the unique constraint refuses B's registration —
-- or, without the constraint, A's notifications go to B's phone.
--
-- So one narrow function, run with the owner's rights, deletes *other*
-- accounts' rows for exactly the token the caller presents. Presenting the
-- token is the proof: it is issued to the app on that phone and nowhere
-- else. It cannot read anything, cannot touch the caller's own rows, and
-- does nothing without app.user_id set (IS DISTINCT FROM a NULL setting
-- would match every row, so that case is refused explicitly).
--
-- search_path is pinned, as for any SECURITY DEFINER function, so a caller
-- cannot shadow student_devices with a table of their own.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION student_claim_push_token(p_token text)
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    caller text := current_setting('app.user_id', true);
    removed integer;
BEGIN
    IF caller IS NULL OR caller = '' THEN
        RAISE EXCEPTION 'student_claim_push_token needs app.user_id';
    END IF;
    DELETE FROM student_devices WHERE push_token = p_token AND user_id <> caller;
    GET DIAGNOSTICS removed = ROW_COUNT;
    RETURN removed;
END
$$;

REVOKE ALL ON FUNCTION student_claim_push_token(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION student_claim_push_token(text) TO student_api;
