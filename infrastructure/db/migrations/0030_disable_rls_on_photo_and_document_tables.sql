-- Migration 0030: disable RLS on the phase 16 grant-based tables
--
-- Same failure as 0019. Supabase's PostgREST-safety event trigger
-- auto-ENABLES row level security on every new public-schema table.
-- Migrations 0026 (user_photos, photo_access_grants) and 0029
-- (identity_documents) said "RLS stays disabled (grant-based, as in 0019)"
-- but never ran the DISABLE, so on Supabase each table ended up with RLS on
-- and zero policies: app_user is fail-closed on every write. First symptom
-- (2026-12-20, dev): POST to the photos Lambda failed with
--   new row violates row-level security policy for table "user_photos"
-- and the app showed "could not get an upload url".
--
-- On Aurora / local Postgres this is a no-op (RLS was never enabled).
-- `users` keeps its RLS + FORCE RLS and its policies; it is still the one
-- table that intentionally uses RLS.

ALTER TABLE user_photos         DISABLE ROW LEVEL SECURITY;
ALTER TABLE photo_access_grants DISABLE ROW LEVEL SECURITY;
ALTER TABLE identity_documents  DISABLE ROW LEVEL SECURITY;
