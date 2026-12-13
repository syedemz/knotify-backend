-- Migration 0026: user_photos, photo_access_grants and photo-privacy columns
--
-- Story 16.F2.1 (phase 16, group A).
--
-- user_photos
--   One row per uploaded profile photo. `status` follows the async processing
--   pipeline of story F2.3: pending -> processing -> ready | failed. All four
--   values are allowed now so F2.3 needs no second migration. At most one photo
--   per user is the main photo (partial unique index), and a main photo must be
--   `ready` (CHECK). The S3 key layout is derived from user_id + photo_id in
--   application code, so no key column is stored.
--
-- photo_access_grants
--   One row = owner lets one named friend see their clear photos. Composite PK
--   (owner_id, viewer_id); the viewer_id index serves "who granted me".
--
-- users privacy columns (all stored positively, FALSE = private):
--   public_photos_visible   everyone sees clear photos
--   friends_photos_visible  all friends see clear photos
--   avatar_active           avatar replaces photos everywhere
-- chosen_profile_avatar (existing column) stores the avatar key
-- (male1..male17 / female1..female12). Pre-existing values that are not valid
-- keys are set to NULL here.
--
-- CHECK users_avatar_active_requires_avatar: an active avatar implies an avatar
-- is chosen and both visibility toggles are FALSE.
--
-- Account deletion: soft_delete_aurora nulls chosen_profile_avatar, so it must
-- set avatar_active = false in the same UPDATE (changed in the same story).
--
-- Grants follow 0019/0020: app_user gets exactly the rights it needs; the
-- Supabase PostgREST roles (anon, authenticated, service_role) get none.
-- RLS stays disabled on the new tables (grant-based, as in 0019).
--
-- photo_url and profile_image_keys stay in place and are dropped in a later
-- cleanup.

-- ---------------------------------------------------------------------------
-- user_photos
-- ---------------------------------------------------------------------------
CREATE TABLE user_photos (
    photo_id   UUID        PRIMARY KEY,
    user_id    UUID        NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    status     TEXT        NOT NULL DEFAULT 'pending',
    is_main    BOOLEAN     NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT user_photos_status_check
        CHECK (status IN ('pending', 'processing', 'ready', 'failed')),
    CONSTRAINT user_photos_main_must_be_ready
        CHECK (NOT is_main OR status = 'ready')
);

CREATE UNIQUE INDEX idx_user_photos_one_main_per_user
    ON user_photos (user_id) WHERE is_main;

CREATE INDEX idx_user_photos_user_id ON user_photos (user_id);

-- ---------------------------------------------------------------------------
-- photo_access_grants
-- ---------------------------------------------------------------------------
CREATE TABLE photo_access_grants (
    owner_id   UUID        NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    viewer_id  UUID        NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, viewer_id),
    CONSTRAINT photo_access_grants_owner_ne_viewer CHECK (owner_id <> viewer_id)
);

CREATE INDEX idx_photo_access_grants_viewer_id ON photo_access_grants (viewer_id);

-- ---------------------------------------------------------------------------
-- users: privacy columns
-- ---------------------------------------------------------------------------
-- Invalid avatar keys are cleared first so the CHECK below is trivially true
-- for every existing row (avatar_active defaults to false anyway).
UPDATE users
SET chosen_profile_avatar = NULL
WHERE chosen_profile_avatar IS NOT NULL
  AND chosen_profile_avatar !~ '^(male([1-9]|1[0-7])|female([1-9]|1[0-2]))$';

ALTER TABLE users
    ADD COLUMN public_photos_visible  BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN friends_photos_visible BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN avatar_active          BOOLEAN NOT NULL DEFAULT false;

ALTER TABLE users
    ADD CONSTRAINT users_avatar_active_requires_avatar
    CHECK (
        NOT avatar_active
        OR (    chosen_profile_avatar IS NOT NULL
            AND NOT public_photos_visible
            AND NOT friends_photos_visible)
    );

-- ---------------------------------------------------------------------------
-- Grants
-- ---------------------------------------------------------------------------
-- app_user: photos rows are created, updated (status/is_main) and deleted by
-- the profile Lambda; grants are created and revoked, never updated.
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE user_photos          TO app_user;
GRANT SELECT, INSERT, DELETE         ON TABLE photo_access_grants  TO app_user;

-- PostgREST roles get nothing. 0020 removed the default privileges, but the
-- explicit REVOKE keeps the new tables closed even if a platform trigger
-- re-grants. Wrapped in a role-existence check so Aurora (no such roles) works.
DO $$
DECLARE
  r TEXT;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format(
        'REVOKE ALL ON TABLE user_photos, photo_access_grants FROM %I', r
      );
    END IF;
  END LOOP;
END $$;
