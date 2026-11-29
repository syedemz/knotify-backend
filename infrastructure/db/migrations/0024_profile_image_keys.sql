-- Migration 0024: selfie_key + profile_image_keys columns
--
-- Story 15.F8.1 — spec §4.8 F8.1.
--
-- Adds two new columns to the `users` table that store S3 object keys for
-- user-uploaded photos.  Keys are stored raw (not as CloudFront signed URLs)
-- so that a future CDN/bucket change does not require a data migration.
-- Signing happens on read in the future gallery phase.
--
--   selfie_key TEXT NULL
--     S3 object key for the user's selfie upload.  Null until the user
--     completes onboarding and submits a selfie.  Set via PATCH /v1/profile/me
--     (story F8.2) after the presigned PUT to S3 succeeds.
--     Key layout: <sha256(user_id)>/Selfie/<uuid>.jpg
--
--   profile_image_keys TEXT[] NOT NULL DEFAULT '{}'::text[]
--     Ordered array of S3 object keys for profile-gallery images.  Empty
--     until the user uploads at least one profile image.  Set via PATCH
--     /v1/profile/me (story F8.2).
--     Key layout per entry: <sha256(user_id)>/ProfileImages/<uuid>.jpg
--
-- Design note: keys-not-URLs per spec §4.8.  The uploads Lambda (F1.5)
-- returns the object key in `objectKey`; the client passes that key back in
-- the PATCH body.  The profile Lambda (F8.2) validates key-ownership by
-- checking the sha256(user_id) prefix, then verifies object existence via
-- headObject before persisting.

ALTER TABLE users
    ADD COLUMN selfie_key          TEXT   NULL,
    ADD COLUMN profile_image_keys  TEXT[] NOT NULL DEFAULT '{}'::text[];
