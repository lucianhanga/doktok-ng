-- #649 (security audit F-37): case-insensitive email uniqueness per tenant.
--
-- Login resolves users with lower(email)=lower(%s), but UNIQUE(tenant_id, email) is
-- case-SENSITIVE: two concurrent create/invite calls with case-variant emails (A@x.com vs
-- a@x.com) both passed the case-insensitive pre-check and both inserted, leaving login to verify
-- against an arbitrary duplicate row. This expression index closes the race at the DB level.
--
-- Rollback: DROP INDEX IF EXISTS users_tenant_email_lower_uniq;

-- Pre-index dedup: the index covers ALL users (no status filter), so deactivating duplicates is
-- not enough. Keep the earliest created user per (tenant_id, lower(email)), re-point FK
-- references (api_tokens.user_id, invitations.user_id) to the survivor, then delete losers.
UPDATE api_tokens AS t
SET user_id = losers.survivor_id
FROM (
    SELECT id AS loser_id,
           first_value(id) OVER w AS survivor_id,
           row_number() OVER w AS rn
    FROM users
    WINDOW w AS (PARTITION BY tenant_id, lower(email) ORDER BY created_at ASC, id ASC)
) AS losers
WHERE t.user_id = losers.loser_id AND losers.rn > 1;

UPDATE invitations AS i
SET user_id = losers.survivor_id
FROM (
    SELECT id AS loser_id,
           first_value(id) OVER w AS survivor_id,
           row_number() OVER w AS rn
    FROM users
    WINDOW w AS (PARTITION BY tenant_id, lower(email) ORDER BY created_at ASC, id ASC)
) AS losers
WHERE i.user_id = losers.loser_id AND losers.rn > 1;

DELETE FROM users AS u
USING (
    SELECT id,
           row_number() OVER (
               PARTITION BY tenant_id, lower(email) ORDER BY created_at ASC, id ASC
           ) AS rn
    FROM users
) AS losers
WHERE u.id = losers.id AND losers.rn > 1;

CREATE UNIQUE INDEX IF NOT EXISTS users_tenant_email_lower_uniq ON users (tenant_id, lower(email));
