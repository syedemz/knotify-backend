-- Rollback 0026: drop user_photos, photo_access_grants and the privacy columns
--
-- Data loss warning: all photo rows, access grants and the three privacy
-- toggles are permanently deleted. Invalid avatar keys nulled by the forward
-- migration are not restored.

ALTER TABLE users DROP CONSTRAINT IF EXISTS users_avatar_active_requires_avatar;

ALTER TABLE users
    DROP COLUMN IF EXISTS avatar_active,
    DROP COLUMN IF EXISTS friends_photos_visible,
    DROP COLUMN IF EXISTS public_photos_visible;

DROP TABLE IF EXISTS photo_access_grants;
DROP TABLE IF EXISTS user_photos;
