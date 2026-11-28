#!/usr/bin/env bash
# One-off: create tracking issues for every story in phase-15. Emits a
# story-id → issue-number mapping on stdout so the main agent can inject
# `tracking_issue:` fields back into the PRD.
set -euo pipefail

PRD_PATH="implementationplan/phase-15-core-features.md"

# Story list: id|title|short-description|acceptance-criteria-summary
# ACs are summarized to keep the GitHub issue scannable; the PRD is the
# authoritative source and is referenced in every issue body.
create_issue() {
  local id="$1"
  local title="$2"
  local desc="$3"
  local acs="$4"

  local body
  body="$(cat <<EOF
$desc

PRD: $PRD_PATH
Story id: $id

Acceptance criteria (summary — full list in PRD):
$acs
EOF
)"

  local url num
  url=$(gh issue create \
    --title "[phase-15] $id — $title" \
    --body "$body" \
    --label "phase-15,story")
  num=$(echo "$url" | grep -oE '[0-9]+$')
  echo "$id|$num|$url"
}

create_issue "15.F1.2" \
  "Filter schema migration + reference_enums Python layer module" \
  "Add three columns to the users table (deck_filter_preferences JSONB, inbound_profession_filter_enabled BOOLEAN, inbound_profession_filter_values TEXT[]), GIN + btree indexes, and a new Python module knotify_obs.reference_enums with seven ALLOWED_* frozensets + EDUCATION_LEVEL_ORDINALS dict, seeded from knotify-frontend config files." \
  "- Postgres migration (next after 0022) adds 3 columns + 2 indexes to users
- db-schema.json updated; UP and DOWN migrations both tested
- No new Postgres reference tables
- New module knotify_obs.reference_enums with ALLOWED_RELIGIONS, ALLOWED_SECTS, ALLOWED_DISTRICTS, ALLOWED_EDUCATION_LEVELS, ALLOWED_MARITAL_STATUSES, ALLOWED_PROFESSIONAL_CATEGORIES, ALLOWED_COUNTRIES (iso2 codes), EDUCATION_LEVEL_ORDINALS
- Seed data copied once from knotify-frontend/src/config/options/*.json + countries.ts
- Unit test verifies constants non-empty, frozensets, ordinal dict aligned"

create_issue "15.F1.3" \
  "Deck Lambda deterministic shuffle + hour-bucket cursor advance" \
  "Extend the match Lambda's GET /v1/match/deck SQL against deck_view with an ORDER BY md5(user_id, deck_view.user_id, hour_bucket) seed. Cursor serializes (hour_bucket, offset); advances to (hour_bucket+1, 0) on pool exhaustion so the deck feels endless." \
  "- ORDER BY md5(...) on (user_id, hour_bucket) seed in the match handler SQL
- Cursor serializes (hour_bucket, offset)
- Exhaustion of eligible pool for current hour_bucket advances to (hour_bucket+1, 0)
- No materialized-view change, no seen-tracker table
- Integration tests: full-pool traversal returns non-empty reshuffled next page; stable order within a single hour_bucket; genuinely empty pool returns []"

create_issue "15.F1.4" \
  "Two sex-partitioned S3 buckets + VPC Gateway endpoint (ex-12.1 + 12.2 reshaped)" \
  "Create two sex-partitioned S3 buckets (knotify-photos-male-\${env} and knotify-photos-female-\${env}) with public-access-block, AES256 SSE, versioning, lifecycle rules, and a VPC Gateway endpoint for S3 with endpoint policy restricted to both bucket ARNs." \
  "- Two aws_s3_bucket resources in infrastructure/modules/s3/main.tf
- Each bucket: public access block, AES256, versioning, lifecycle (orphan expiry 1d, IA transition 30d)
- VPC Gateway endpoint for S3 with policy restricted to both bucket ARNs
- Dev + prod root modules wire the module and expose both bucket outputs
- Integration test: _smoke Lambda (phase 0, VPC-inside) lists each bucket via the VPC endpoint
- terraform validate + plan clean in dev and prod"

create_issue "15.F1.5" \
  "knotify-uploads Lambda with per-sex presigned URLs + API routes (ex-12.3 + 12.4 reshaped)" \
  "New infrastructure/src/functions/uploads/ Lambda exposing POST /v1/profile/photos and POST /v1/profile/selfie. Lambda reads users.sex from the DB (JWT sub only) and selects the correct bucket — sex→bucket mapping hard-coded, no client parameter. Returns presigned URLs with 5-minute expiry, Content-Length-Range 0-10MB, AES256 required." \
  "- Two endpoints wired via aws_apigatewayv2_route with Cognito JWT authorizer
- Lambda hard-codes sex→bucket mapping (no bucket parameter in request)
- Object keys: <sha256(user_id)>/Selfie/<uuid>.jpg or /ProfileImages/<uuid>.jpg
- Presigned URL: expiresIn=300, Content-Length-Range 0..10MB, x-amz-sse: AES256 required
- Integration tests: happy-path male selfie, female profile image, 20MB rejection, cross-sex impossibility
- terraform plan clean"

create_issue "15.F1.6" \
  "Two CloudFront distributions + signed-URL helper (ex-12.5 reshaped)" \
  "Two CloudFront distributions (one per bucket) with Origin Access Control, public-key + key-group for signed URLs, private key in Secrets Manager. Helper Python function sign_photo_url(key, bucket_owner) returns a 1-hour signed URL from the correct distribution." \
  "- Two aws_cloudfront_distribution resources with OAC
- Public key + key group per distribution; private keys in Secrets Manager
- Helper: sign_photo_url(object_key, bucket_owner: Literal['male','female']) → str
- 1-hour expiry; post-expiry fetch returns 403
- Integration test: sign a known object, fetch bytes, verify expiry
- Does NOT extend profile PATCH (that belongs to F8.2)"

create_issue "15.F2.1" \
  "Verify friend-request mutations write to DynamoDB Notifications table (gap-fill only)" \
  "Audit the phase-6 friends Lambda to verify POST /v1/friend-requests and POST /v1/friend-requests/:id/accept write to the existing DynamoDB Notifications table with correct types/payloads. Gap-fill if missing. No synchronous Expo code — push_fanout is stream-driven and already works." \
  "- Verify friends Lambda writes friend_request_received row on send
- Verify friends Lambda writes friend_request_accepted row on accept
- Row type names must match what notifications_publisher already routes
- Integration tests assert the WRITES happen with correct payloads
- NOT in scope: Expo Push API calls, AppSync publish calls, new Postgres notification tables"

create_issue "15.F2.2" \
  "GET /v1/notifications + POST /v1/notifications/mark-all-read (DynamoDB-backed)" \
  "Two new REST endpoints reading/writing the existing DynamoDB Notifications table. GET returns the caller's newest rows (limit clamped 1..50); POST mark-all-read sets read_at on every unread row. No new Postgres table." \
  "- GET /v1/notifications?limit=10 — newest-first, limit clamped to [1,50]
- POST /v1/notifications/mark-all-read — bulk read_at update, returns {marked: n}
- Cognito JWT required; user_id from sub only
- Add read_at as non-key attribute if not present
- Integration tests cover empty list, pagination clamps, mark-all-read idempotency
- terraform plan clean"

create_issue "15.F3.2" \
  "Chat listMessages pagination contract-lock test" \
  "Integration test that seeds a chat room with 55 messages and walks limit + nextToken pagination through three calls (20, 30, 5 messages, newest-first). No implementation change expected — phase 8 already supports it." \
  "- Seed 55 messages with 1-sec timestamps
- Call 1: limit=20 returns messages 55..36, nextToken non-null
- Call 2: limit=30 + nextToken returns 35..6, nextToken non-null
- Call 3: limit=30 + nextToken returns 5..1, nextToken null/empty
- Fix any bug surfaced by the test"

create_issue "15.F4.1" \
  "Block cascade correctness — audit existing phase-6/phase-8 behavior, gap-fill only" \
  "Audit the existing blocks handler, deactivate_chat_rooms Lambda, and migrations 0016/0017 to understand what block-cascade behavior already exists. Then write contract-lock tests for existing behavior plus any missing pieces. Do NOT add a deactivated_at column unless the audit proves no deactivation mechanism exists." \
  "- AUDIT (mandatory first): document current blocks handler, deactivate_chat_rooms, migrations 0016/0017, chat_resolver deactivation handling
- GAP-FILL: friendships delete (both directions), friend_requests delete, chat room deactivation via existing mechanism
- listMyRooms excludes deactivated rooms
- AppSync subscription + sendMessage reject deactivated rooms
- Unblock does NOT reactivate anything
- NO new deactivated_at column unless audit proves it's absent — re-surface to main agent first"

create_issue "15.F4.2" \
  "POST /v1/friend-requests rejects when either user is blocked" \
  "Extend the phase-6 friends Lambda to check blocks in both directions before creating a request. Return 403 blocked for both the sender-blocked-by-recipient and sender-blocks-recipient cases. Error body opaque (no identity leak)." \
  "- Block check in both directions before request creation
- 403 { code: 'blocked', message: '' } on either match
- Non-blocked sender still gets 201
- Integration tests cover all three branches"

create_issue "15.F4.3" \
  "GET /v1/users/:userId/can-request preflight endpoint" \
  "New preflight endpoint that returns can_request true/false with an opaque reason code. Check ladder (first match wins): blocked, criteria_not_met, already_friends, request_pending, else can_request:true." \
  "- New GET route behind Cognito JWT
- Returns { can_request: true } OR { can_request: false, reason: '...' }
- Reason codes: blocked | criteria_not_met | already_friends | request_pending
- Check ladder order matters; integration test per reason + the true branch
- Opaque reason only — no details leaked"

create_issue "15.F5.1" \
  "Deck Lambda filter application + profession-first tiered sort" \
  "Extend the match Lambda to load the caller's deck_filter_preferences on each deck fetch and sort candidates by tier (profession match dominates; other filters contribute to secondary ordering). Education ordinals from EDUCATION_LEVEL_ORDINALS. Filters are SOFT (prioritize, not exclude)." \
  "- Load deck_filter_preferences JSONB per request
- tier = (0 if profession_match else N_other + 1) + (N_other - N_matched)
- Filter semantics: age range, religions ∈, sects ∈, countries ∈, districts ∈, min_education_level ≥ ordinal, marital_statuses ∈
- professional_categories capped at 3; 4+ returns 400 invalid_filter
- Within each tier, F1.3 shuffle orders candidates
- Integration tests: empty → shuffle only; doctors-only → doctors first; profession+district tier order; age/edu tiering; 4-profession rejection"

create_issue "15.F5.2" \
  "GET + PATCH /v1/profile/filters endpoints" \
  "Two new endpoints to read and replace the caller's filter preferences. PATCH validates age range, cap counts, and every enum value against knotify_obs.reference_enums constants (all seven domains). Idempotent on identical payloads." \
  "- GET returns {deck_filter_preferences, inbound_profession_filter_enabled, inbound_profession_filter_values}
- PATCH replaces (not merges) all three
- age_min >= 23, age_max <= 65, age_min <= age_max
- professional_categories.length <= 3; inbound_profession_filter_values.length <= 3
- Enum validation against ALLOWED_* constants (religions, sects, countries, districts, education, marital, profession)
- 400 invalid_filter or invalid_filter_value on violation
- Idempotent PATCH returns 200 with no-op write"

create_issue "15.F5.3" \
  "POST /v1/friend-requests defense-in-depth — inbound-profession filter" \
  "Insert an inbound-profession check between the blocks check (F4.2) and the normal create path. 403 criteria_not_met if recipient has inbound filter enabled and sender's profession is not in the allowlist." \
  "- Check ladder: blocked → criteria_not_met → already_friends/pending → create
- 403 { code: 'criteria_not_met' } when recipient has inbound filter on and sender's profession not in values
- Empty inbound_profession_filter_values with enabled=true blocks everyone (defensive)
- Integration tests cover all branches"

create_issue "15.F7.1" \
  "PATCH /v1/profile/me — immutable-field enforcement" \
  "Add IMMUTABLE_PROFILE_FIELDS constant to the phase-6 knotify-profile PATCH handler. Attempted change to an immutable field returns 400 immutable_field with the field name; echoed value (same as DB) is a silent no-op; editable fields update normally." \
  "- IMMUTABLE_PROFILE_FIELDS constant includes user_id, email, username, first_name/last_name, sex, birthday, religion, subsect, parents' names, educational history, and system timestamps
- For each PATCH key: if immutable and value differs → 400 { code: 'immutable_field', field }
- If immutable and value equals DB → silently accept (idempotent echo)
- Editable field → 200, value updates
- Integration tests cover each immutable field branch + editable field happy path"

create_issue "15.F8.1" \
  "Schema additions — users.selfie_key + users.profile_image_keys" \
  "Migration adding selfie_key TEXT NULL and profile_image_keys TEXT[] NOT NULL DEFAULT '{}' to users. Keys-not-URLs storage model so a future gallery phase signs URLs on read without needing data migration on CDN/bucket changes." \
  "- Migration adds selfie_key TEXT NULL
- Migration adds profile_image_keys TEXT[] NOT NULL DEFAULT '{}'
- db-schema.json updated
- UP and DOWN migrations tested on dev"

create_issue "15.F8.2" \
  "PATCH /v1/profile/me accepts selfie_key + profile_image_keys with ownership validation (absorbs ex-12.6)" \
  "Extend the profile PATCH handler to accept selfie_key and profile_image_keys. Validate each key: path prefix matches <sha256(user_id)>/Selfie/ or /ProfileImages/; headObject on the correct bucket (by user's sex) confirms the object exists. No CloudFront URL rewriting on write." \
  "- PATCH accepts selfie_key: str|None and profile_image_keys: list[str]
- Path prefix validation: 403 invalid_key_ownership on mismatch
- headObject per key; 400 key_not_uploaded if missing
- Stored values remain raw object keys (no URL signing on write)
- Integration tests: happy path, cross-user attack, missing key, multiple profile images"

create_issue "15.F8.6" \
  "End-to-end upload + read integration test (ex-12.7)" \
  "New e2e test under tests/integration/uploads_e2e_test.py walking sign-up → presign → PUT → PATCH profile → GET → verify selfie_key matches. Covers male + female happy paths, cross-user attack, file-size enforcement." \
  "- Sub-test 1: male happy path — sign up, presign selfie, PUT JPEG, PATCH, GET, verify key matches and object lives in male bucket
- Sub-test 2: female happy path (female bucket)
- Sub-test 3: cross-user attack (user 2 PATCHes with user 1's key) → 403
- Sub-test 4: 20 MB payload rejected by S3 Content-Length-Range
- Runs against live dev Supabase + AWS"
