-- Migration 0028: remember which legacy upload a photo was imported from
--
-- Story 16.F2.4 (phase 16, group A).
--
-- The released app saves photos by sending `profile_image_keys` (flat JPEG keys
-- under <hash>/ProfileImages/) to PATCH /v1/profile/me. Until the legacy path is
-- removed (story 16.F7.3) every such key is imported into user_photos by the
-- background processor, and the JPEG original is deleted afterwards.
--
--   legacy_key   the S3 key the photo was imported from; NULL for photos made
--                through /v1/profile/gallery. The partial unique index makes
--                "repeating the same keys changes nothing" a database fact:
--                a key that already has a row is never imported twice, even
--                though its original no longer exists in S3.
--
-- No new grants: column additions inherit the table-level grants of 0026.

ALTER TABLE user_photos
    ADD COLUMN legacy_key TEXT;

CREATE UNIQUE INDEX idx_user_photos_legacy_key
    ON user_photos (user_id, legacy_key) WHERE legacy_key IS NOT NULL;
