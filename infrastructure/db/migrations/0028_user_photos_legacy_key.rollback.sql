-- Rollback 0028: drop the legacy import marker
--
-- Data loss warning: the record of which legacy keys were imported is discarded.
-- A later PATCH with the same keys would find their originals deleted (400
-- key_not_uploaded) instead of being skipped.

DROP INDEX IF EXISTS idx_user_photos_legacy_key;

ALTER TABLE user_photos
    DROP COLUMN IF EXISTS legacy_key;
