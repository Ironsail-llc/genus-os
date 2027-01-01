-- 219: end the access of Telegram pairings revoked before revoking ended it.
--
-- The Telegram bot reads tenant_users, and revoking a pairing used to leave the
-- row its approval wrote active. Revoking does both now, but a pairing already
-- revoked cannot be revoked again.
--
-- Kept: somebody with a live pairing, a row since given to somebody else
-- (another user_id), and a row added after the revoke.
--
-- Under row-level security `migrate` runs bound to one tenant, and would leave
-- every other tenant's rows as they are. So the binding is lifted here, for this
-- transaction only.
--
-- Idempotent: a row it changed is no longer active.

BEGIN;

SELECT set_config('app.tenant_id', '', true);

UPDATE tenant_users tu
SET is_active = FALSE, updated_at = NOW()
FROM user_channel_identities r
WHERE r.channel = 'telegram'
  AND r.revoked_at IS NOT NULL
  AND r.tenant_id = tu.tenant_id
  AND r.native_id = tu.telegram_user_id
  AND r.user_id = tu.user_id
  AND tu.created_at <= r.revoked_at
  AND tu.is_active
  AND NOT EXISTS (
    SELECT 1
    FROM user_channel_identities l
    WHERE l.channel = 'telegram'
      AND l.tenant_id = tu.tenant_id
      AND l.native_id = tu.telegram_user_id
      AND l.revoked_at IS NULL
  );

COMMIT;
