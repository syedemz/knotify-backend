-- Rollback 0023: drop deck_filter_preferences + inbound_profession_filter columns
--
-- Undoes migration 0023 cleanly.  Drops both indexes first (automatically
-- dropped when their parent column is dropped via CASCADE, but explicit
-- drops make intent clear), then removes the three columns from users.
--
-- Data loss warning: existing deck_filter_preferences and
-- inbound_profession_filter_* data is permanently deleted on rollback.

DROP INDEX IF EXISTS idx_users_deck_filter_prefs_gin;
DROP INDEX IF EXISTS idx_users_inbound_profession_enabled;

ALTER TABLE users
    DROP COLUMN IF EXISTS deck_filter_preferences,
    DROP COLUMN IF EXISTS inbound_profession_filter_enabled,
    DROP COLUMN IF EXISTS inbound_profession_filter_values;
