-- Migration 0023: deck_filter_preferences + inbound_profession_filter columns
--
-- Story 15.F1.2 — spec §4.1 F1.2.
--
-- Adds three new columns to the `users` table that back the deck-filter
-- preferences and the inbound-profession-filter gate:
--
--   deck_filter_preferences JSONB NOT NULL DEFAULT '{}'::jsonb
--     Stores the caller's saved deck filter set as a JSONB document.  The
--     expected shape (all keys optional):
--       {
--         "age_min": int,              -- default 23
--         "age_max": int,              -- default 65
--         "religions": [str, ...],
--         "sects":     [str, ...],
--         "countries": [str, ...],     -- ISO 3166-1 alpha-2
--         "districts": [str, ...],
--         "min_education_level": str,
--         "marital_statuses": [str, ...],
--         "professional_categories": [str, ...]  -- capped at 3
--       }
--     Empty dict {} means no active filters (pure shuffled deck).
--     Validation of field values lives in the Python
--     knotify_obs.reference_enums module — NOT in Postgres.
--
--   inbound_profession_filter_enabled BOOLEAN NOT NULL DEFAULT FALSE
--     When TRUE, incoming friend-requests from callers whose
--     professional_category is NOT in inbound_profession_filter_values
--     are rejected with 403 criteria_not_met.
--
--   inbound_profession_filter_values TEXT[] NOT NULL DEFAULT '{}'::text[]
--     Allowlist of professional_category values when the inbound filter is
--     enabled.  An empty array with enabled=TRUE means all professions are
--     blocked (the PATCH endpoint allows this edge case; frontend should
--     prevent it, but the backend tolerates it per AC).
--
-- Indexes:
--   idx_users_deck_filter_prefs_gin    — GIN on deck_filter_preferences.
--     Enables efficient key-existence (@?) and containment (@>) queries for
--     future filter-matching queries across the deck pool.
--   idx_users_inbound_profession_enabled — btree on inbound_profession_filter_enabled.
--     Powers the WHERE inbound_profession_filter_enabled = TRUE sub-query in
--     the GET /v1/users/:userId/can-request preflight check (F4.3).
--
-- NO new Postgres reference tables.  Users table stores the enum values as
-- plain TEXT; validation is done in Python by consuming
-- knotify_obs.reference_enums constants (Option B from the brainstorm).

ALTER TABLE users
    ADD COLUMN deck_filter_preferences         JSONB    NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN inbound_profession_filter_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN inbound_profession_filter_values  TEXT[]  NOT NULL DEFAULT '{}'::text[];

-- GIN index on JSONB column — needed for key-existence (@?) and containment (@>) operators
CREATE INDEX idx_users_deck_filter_prefs_gin
    ON users USING GIN (deck_filter_preferences);

-- btree index on boolean column — used for fast WHERE inbound_profession_filter_enabled = TRUE
CREATE INDEX idx_users_inbound_profession_enabled
    ON users (inbound_profession_filter_enabled);
