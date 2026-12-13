-- Migration 0027: processing bookkeeping for user_photos
--
-- Story 16.F2.3 (phase 16, group A).
--
-- Photo processing runs in the background (async Lambda invoke), so the row has
-- to say when processing started and why it failed:
--   processing_started_at  set when status becomes `processing`. A photo still
--                          `processing` 60 s later is failed by the next status
--                          read with error `processing_timeout`.
--   error                  machine-readable reason when status = 'failed'
--                          (invalid_image, upload_missing, processing_timeout,
--                          processing_failed). NULL otherwise.
--
-- No new grants: app_user already has SELECT, INSERT, UPDATE, DELETE on the
-- table (0026) and column additions inherit table-level grants.

ALTER TABLE user_photos
    ADD COLUMN processing_started_at TIMESTAMPTZ,
    ADD COLUMN error                 TEXT;

ALTER TABLE user_photos
    ADD CONSTRAINT user_photos_error_only_when_failed
    CHECK (error IS NULL OR status = 'failed');
