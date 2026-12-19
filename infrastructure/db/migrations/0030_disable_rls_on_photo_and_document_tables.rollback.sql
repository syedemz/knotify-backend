-- Rollback 0030: re-enable RLS on the phase 16 grant-based tables.
--
-- With no policies on these tables this fail-closes every photos, photo
-- privacy and identity-document write for app_user. Safe only when paired
-- with a schema teardown; do NOT roll 0030 back in isolation on a live
-- environment.

ALTER TABLE user_photos         ENABLE ROW LEVEL SECURITY;
ALTER TABLE photo_access_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE identity_documents  ENABLE ROW LEVEL SECURITY;
