-- ============================================================================
-- Migration 023 — single-use sign-in links (spec §6, D-003)
--
-- Deliberately a separate table from `password_resets` rather than a reuse of
-- it. They look alike and are not: a reset token authorises *changing a
-- credential* and a magic link authorises *becoming the user*, so one leaking
-- into the other's code path would be a privilege mistake nobody would see in
-- a diff. Separate tables make that impossible rather than unlikely.
--
--   token_hash   The token is stored **hashed**, unlike password_resets,
--                which stores its token in plain text. A magic link is a
--                bearer credential: anyone holding it is signed in as that
--                user. A database dump of plain tokens would be a dump of
--                live sessions for every link not yet expired.
--
--   used_at      Set when the link is exchanged. Single use is the point --
--                an email sits in an inbox, gets forwarded, gets indexed by
--                a corporate scanner -- and keeping the row rather than
--                deleting it lets a replay be answered with "that link has
--                already been used" instead of a bare "invalid", which is
--                both kinder and auditable.
--
--   requested_ip Which address asked for the link. Not used to restrict the
--                exchange (a link is legitimately opened on a different
--                device from the one that asked) but recorded so a burst of
--                requests for one account is visible afterwards.
--
-- Rows are not cleaned up here. An expired or used row is harmless and small,
-- and a DELETE on a schedule is a job nobody will notice has stopped.
-- ============================================================================

CREATE TABLE IF NOT EXISTS magic_link_tokens (
    id           VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id      VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    email        VARCHAR(255) NOT NULL,
    token_hash   VARCHAR(64)  NOT NULL,
    expires_at   TIMESTAMP    NOT NULL,
    used_at      TIMESTAMP,
    requested_ip VARCHAR(45),
    created_at   TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);

-- The exchange looks a token up by its hash and nothing else, so this index
-- is the whole read path. Unique because two live links sharing a hash would
-- mean the hash is not doing its job.
CREATE UNIQUE INDEX IF NOT EXISTS idx_magic_link_tokens_hash
    ON magic_link_tokens (token_hash);

-- "How many links has this account asked for lately" -- the rate-limit
-- question, and the one worth answering quickly.
CREATE INDEX IF NOT EXISTS idx_magic_link_tokens_user_created
    ON magic_link_tokens (user_id, created_at DESC);
