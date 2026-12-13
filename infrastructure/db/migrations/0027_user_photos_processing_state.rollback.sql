-- Rollback 0027: drop the photo processing bookkeeping columns
--
-- Data loss warning: processing timestamps and failure reasons are discarded.

ALTER TABLE user_photos DROP CONSTRAINT IF EXISTS user_photos_error_only_when_failed;

ALTER TABLE user_photos
    DROP COLUMN IF EXISTS error,
    DROP COLUMN IF EXISTS processing_started_at;
