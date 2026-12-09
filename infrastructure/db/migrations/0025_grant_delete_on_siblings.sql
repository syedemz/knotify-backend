-- Migration 0025: grant DELETE on siblings to app_user
--
-- PATCH /v1/profile/me accepts a `siblings` array with full-replace semantics:
-- inside the users-UPDATE transaction the profile Lambda issues
--
--     DELETE FROM siblings WHERE user_id = ...;
--     INSERT INTO siblings (...) VALUES (...);   -- once per sibling
--
-- Migration 0007 granted only SELECT, INSERT, UPDATE on siblings (removal was
-- assumed to flow through ON DELETE CASCADE from users), and 0016 explicitly
-- left DELETE off siblings. Without this grant the replace fails with
-- "permission denied for table siblings".
--
-- Scope: siblings only. RLS stays disabled on the table (migration 0019); the
-- Lambda scopes every statement by user_id from the JWT sub claim.

GRANT DELETE ON TABLE siblings TO app_user;
