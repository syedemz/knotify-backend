-- Rollback 0024: drop selfie_key + profile_image_keys columns
--
-- Undoes migration 0024 cleanly.  Removes both columns from users.
--
-- Data loss warning: existing selfie_key and profile_image_keys data is
-- permanently deleted on rollback.

ALTER TABLE users
    DROP COLUMN IF EXISTS selfie_key,
    DROP COLUMN IF EXISTS profile_image_keys;
