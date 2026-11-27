phase: 15
title: Core features — notifications, chat pagination, blocking inbound gate, filtering, deck shuffle, profile edit, S3 uploads
last_updated: 2026-11-27 (phase created from `knotify-frontend/docs/superpowers/specs/2026-11-27-phase-17-core-features-design.md`; absorbs the entirety of former phase 12 "S3 photos and uploads" which is deleted from the index)

context_summary: |
  Phase 15 is the backend counterpart to `knotify-frontend` phase 17. It
  consolidates the backend-owned work for seven feature slices from
  `QA/nextsteps.txt`:

    1. Expo notifications end-to-end — push device registration + fan-out +
       notifications-history endpoint for the in-app bell dropdown.
    2. Chat message pagination — contract-lock test only; backend already
       supports limit+nextToken via phase 8.
    3. Blocking inbound-request block — cascade-correctness for
       friendship/chat on `POST /v1/blocks`, mutation-side enforcement of
       both blocked and criteria-not-met on `POST /v1/friend-requests`, new
       preflight `GET /v1/users/:userId/can-request`.
    4. Sophisticated filtering — new `users.deck_filter_preferences` JSONB
       + inbound-profession fields, new `PATCH /v1/profile/filters` endpoint,
       deck Lambda filter application with profession-first tiered sort.
    5. Deck shuffle + endless loop — server-side deterministic shuffle +
       seen-tracker auto-reset on exhaustion (so the frontend never sees an
       empty response under normal filter settings).
    6. Profile edit — PATCH `/v1/profile/me` immutable-field enforcement.
    7. S3 image upload during registration — **two sex-partitioned buckets**
       (one male, one female), presigned-URL Lambda with per-user-sex bucket
       routing, CloudFront distributions with signed URLs, PATCH
       `/v1/profile/me` accepts upload object keys with ownership validation,
       end-to-end integration test.

  **Absorbs former phase 12 "S3 photos and uploads" (2026-11-27).** Former
  phase 12 (not started) is deleted from the backend index. Its 7 stories are
  preserved almost verbatim as F1.4 (ex-12.1 + ex-12.2 — buckets + VPC
  endpoint, **reshaped from one bucket to two**), F1.5 (ex-12.3 + ex-12.4 —
  uploads Lambda + API routes, now with per-user-sex bucket selection), F1.6
  (ex-12.5 + ex-12.6 — CloudFront + signed URLs + profile PATCH URL
  rewriting; the PATCH extension itself moves to F8.2 with the new
  key-not-URL storage model), and F8.6 (ex-12.7 — e2e test).

  **Phase renumbering.** Phase 13 (Premium subscriptions) PRD file remains
  unindexed as a pre-existing inconsistency, out of scope here. Phase 14
  (Supabase alternative) is untouched. The new phase 15 slots after phase 14
  in the index.

  **Sequencing (foundations first, then vertical slices).** Eight story
  groups F1–F8, mirroring the frontend phase 17 structure. F1 is shared
  foundations — all seven backend stories (filter schema, deck shuffle,
  S3 buckets, uploads Lambda, CloudFront, push device table) land before F2
  starts. F2–F8 are feature-sliced on top. Group execution is strictly serial
  per the workspace non-parallelism rule.

  **Design spec of record.**
  `knotify-frontend/docs/superpowers/specs/2026-11-27-phase-17-core-features-design.md`
  is the authoritative design document. Spec sections 4.1–4.8 map directly to
  this phase's F1–F8 groups. When a story underspecifies something, defer to
  the spec.

  **Frontend counterpart.** All frontend-owned stories live in
  `knotify-frontend/implementationplan/phase-17-core-features.md`. Backend
  stories that expose endpoints or schema that the frontend depends on are
  blocking for the corresponding frontend story (noted in the frontend PRD's
  `depends_on: [backend:F<n>]` entries).

  **Scope non-goals.**
    - Photo gallery read endpoints (listing user's uploaded images for
      post-registration display): deferred. We store keys-not-URLs so the
      future gallery phase can re-derive signed URLs without a migration.
    - Backfill of `professional_category` for existing users: deferred.
    - Full notifications-history endpoint beyond `GET /v1/notifications?limit=10`:
      deferred.
    - Notification-preference storage (`PATCH /v1/users/me/notification-prefs`
      and its backing column): remains with the frontend's phase-18 Settings
      counterpart; not in scope here.

stories:

  # ─── F1: SHARED FOUNDATIONS ───────────────────────────────────────────────

  - id: 15.F1.2
    title: Filter schema migration — deck_filter_preferences JSONB + inbound-profession fields
    agent: backenddeveloper
    done: false
    depends_on: []
    acceptance_criteria:
      - New Postgres migration under `db/migrations/` (next free numeric index) adds three columns to the `users` table:
          - `deck_filter_preferences JSONB NOT NULL DEFAULT '{}'::jsonb` — saved filter set shape per spec §4.1 F1.2.
          - `inbound_profession_filter_enabled BOOLEAN NOT NULL DEFAULT FALSE` — "only accept requests from these professions" opt-in.
          - `inbound_profession_filter_values TEXT[] NOT NULL DEFAULT '{}'::text[]` — allowlist for the opt-in gate.
      - Indexes: GIN on `deck_filter_preferences`; btree on `inbound_profession_filter_enabled`.
      - `db-schema.json` type guard updated to include the three new columns.
      - Migration applies cleanly on dev Supabase; schema matches `db-schema.json` after apply.
      - Rollback test — a `DOWN` migration cleanly drops the three columns and the two indexes.
    notes: "F1.2 of spec §4.1. All three fields consumed by F5.1, F5.2, F5.3, and F4.3."

  - id: 15.F1.3
    title: Deck Lambda deterministic shuffle + seen-tracker auto-reset
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.2]
    acceptance_criteria:
      - Extend the existing `knotify-match` / `knotify-deck` Lambda from phase 7 with server-side deterministic shuffle. Implementation note (either-or): `ORDER BY md5(user_id::text || candidate_id::text || :hour_bucket)` OR `ORDER BY random()` with a pg-level seed derived from `(user_id, hour_bucket)`. `hour_bucket = floor(extract(epoch from now()) / 3600)`.
      - On seen-tracker exhaustion (DynamoDB or whichever existing phase-7 table tracks seen candidates per viewer), the Lambda auto-resets the tracker server-side and reshuffles with a new `hour_bucket + 1`. The endpoint never returns an empty response unless the globally-eligible pool is literally zero (handled frontend-side by phase-17 story 17.F5.7).
      - Integration test: view 100% of a 50-candidate eligible pool, call `/v1/deck` again → the next response is non-empty and contains reshuffled candidates from the same pool.
      - Integration test: within a single hour-bucket window, pagination order for the same viewer is stable (no re-shuffle on each call within the hour).
      - Integration test: deliberately exhaust every candidate (block or match everyone) → `/v1/deck` returns `[]`. (This is the "pool is literally zero" path, expected rare, covered by frontend F5.7 copy.)
    notes: "F1.3 of spec §4.1."

  - id: 15.F1.4
    title: Two sex-partitioned S3 buckets + VPC Gateway endpoint (ex-12.1 + ex-12.2 reshaped)
    agent: backenddeveloper
    done: false
    depends_on: []
    acceptance_criteria:
      - `infrastructure/modules/s3/main.tf` creates **two** `aws_s3_bucket` resources:
          - `knotify-photos-male-${var.environment}-${random_id.suffix.hex}`
          - `knotify-photos-female-${var.environment}-${random_id.suffix.hex}`
      - Each bucket:
          - `aws_s3_bucket_public_access_block` all-true.
          - `aws_s3_bucket_server_side_encryption_configuration` AES256.
          - `aws_s3_bucket_versioning` enabled.
          - `aws_s3_bucket_lifecycle_configuration`: `delete-orphans` rule expiring objects under `uploads/staging/` after 1 day; `intelligent-tiering` rule transitioning objects under user-hash prefixes to STANDARD_IA after 30 days.
      - `aws_vpc_endpoint` for S3 (Gateway type) associated with the private subnet route tables from phase 1. Endpoint policy restricts to **both bucket ARNs** plus the Terraform state bucket if same account.
      - Module outputs: `male_bucket_name`, `male_bucket_arn`, `female_bucket_name`, `female_bucket_arn`.
      - Dev and prod root modules wire `module "s3"` and reference both bucket outputs.
      - Integration test: a Lambda inside the private VPC subnet can list each bucket. No NAT or public route used.
      - `terraform validate` + `terraform plan` clean in dev and prod.
    notes: "Absorbs ex-phase-12 story 12.1 + 12.2, reshaped to two buckets per spec §4.1 F1.4."

  - id: 15.F1.5
    title: knotify-uploads Lambda with per-sex presigned URLs + API routes (ex-12.3 + ex-12.4 reshaped)
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.4]
    acceptance_criteria:
      - `src/functions/uploads/` Lambda implementing two endpoints:
          - `POST /v1/profile/photos` — presigned URL for a profile-image upload.
          - `POST /v1/profile/selfie` — presigned URL for a selfie upload.
      - Each accepts `{ contentType: str, fileName: str }` and returns `{ uploadUrl: str, objectKey: str, expiresAt: str }`.
      - Lambda reads `users.sex` from the DB (user_id from JWT `sub` claim, never from input body) to pick which of the two buckets to presign against. Cross-sex access is **architecturally impossible** — the sex→bucket mapping is hard-coded in the Lambda, there is no bucket parameter in the request.
      - Object key layout:
          - Selfie: `<sha256(user_id)>/Selfie/<uuid>.jpg`
          - Profile image: `<sha256(user_id)>/ProfileImages/<uuid>.jpg`
      - Presigned URL parameters: `expiresIn=300` seconds, `Content-Length-Range` 0..10 MB, `x-amz-server-side-encryption: AES256` header required.
      - HTTP API routes registered via `aws_apigatewayv2_route` with Cognito JWT authorizer and integration pointing at `knotify-uploads` Lambda.
      - Integration tests:
          - Male user presigns a selfie, PUTs a small JPEG via the returned URL, confirms object appears in the male bucket at `<sha256(user_id)>/Selfie/<uuid>.jpg`.
          - Female user presigns a profile image, confirms object appears in the female bucket at the expected `ProfileImages/` path.
          - 20 MB file is rejected by S3's `Content-Length-Range` enforcement.
          - Male user cannot presign into the female bucket (Lambda hard-codes sex→bucket, so the test can only assert that the returned `uploadUrl` host matches the male bucket's domain).
      - `terraform plan` in dev shows both routes added.
    notes: "Absorbs ex-phase-12 story 12.3 + 12.4, reshaped per spec §4.1 F1.5."

  - id: 15.F1.6
    title: Two CloudFront distributions + signed-URL helper (ex-12.5 reshaped)
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.4]
    acceptance_criteria:
      - Two `aws_cloudfront_distribution` resources (one per bucket), each with:
          - OAC (Origin Access Control); the bucket policy grants only this OAC.
          - `aws_cloudfront_public_key` + `aws_cloudfront_key_group` for signed-URL verification. Private key stored in Secrets Manager.
      - Helper module exposing a Python function `sign_photo_url(object_key: str, bucket_owner: Literal['male','female']) -> str` with a 1-hour expiry. The helper picks the correct distribution's keypair based on `bucket_owner`.
      - Integration test: a Lambda generates a signed URL for a known object; the test fetches it (receives the object bytes); the same URL after 1 hour returns 403.
      - **This story does NOT extend the profile PATCH handler** — that extension lives in F8.2 with the new key-not-URL storage model.
    notes: "Absorbs ex-phase-12 story 12.5 per spec §4.1 F1.6."

  - id: 15.F1.7
    title: Push-device registration table + POST /v1/push-tokens endpoint
    agent: backenddeveloper
    done: false
    depends_on: []
    acceptance_criteria:
      - New migration creating the `push_devices` table:
          ```sql
          CREATE TABLE push_devices (
            expo_push_token TEXT PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            platform TEXT NOT NULL CHECK (platform IN ('ios','android')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now()
          );
          CREATE INDEX idx_push_devices_user ON push_devices(user_id);
          ```
      - `POST /v1/push-tokens` endpoint:
          - Request body: `{ token: str, platform: 'ios' | 'android' }`.
          - Upsert on `expo_push_token` as PK; a repeat POST bumps `last_seen_at` to `now()`.
          - Cognito JWT required; `user_id` from JWT `sub` claim, never from request body.
      - `db-schema.json` type guard updated.
      - Integration tests: first POST creates a row; repeat POST same token same user updates `last_seen_at` only; same token different user updates `user_id` (device-reassignment path — this is what happens when a signed-out device is signed into by a new account).
      - Fan-out logic (looking up `push_devices` + dispatching to Expo) lives in F2.1, NOT here.
    notes: "F1.7 of spec §4.1."

  # ─── F2: EXPO NOTIFICATIONS END-TO-END ────────────────────────────────────

  - id: 15.F2.1
    title: Expo push fan-out hook on existing phase-16 mutations + phase-8 chat publish
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.7, 15.F2.2]
    acceptance_criteria:
      - Extend the following already-shipped handlers to additionally fan out to Expo's push API AFTER their primary side-effects complete (fan-out failures are non-blocking — log + CloudWatch metric only, never 500 the parent mutation):
          - `POST /v1/friend-requests` (phase 16): fan-out `{ type: 'friend_request', from_user_id, request_id, body: "<sender_first_name> sent you a request" }` to recipient's `push_devices`.
          - `POST /v1/friend-requests/:id/accept` (phase 16): fan-out `{ type: 'friend_request_accepted', from_user_id, room_id, body: "<accepter_first_name> accepted your request" }` to original sender.
          - Chat `sendMessage` AppSync resolver (phase 8): after DynamoDB publish, fan-out `{ type: 'chat_message', room_id, sender_id, preview: <first 60 chars of body> }` to recipient's `push_devices`. The sender's own devices are NOT fanned out to.
      - Each fan-out ALSO writes a row to the `notifications` table (F2.2) for the recipient. If the recipient has multiple `push_devices` rows, only one `notifications` row is written (the notification belongs to the user, not the device).
      - Fan-out uses Expo Push API's bulk `POST /--/api/v2/push/send` endpoint (up to 100 tokens per request). For a single-recipient fan-out, that reduces to a single request with 1..N tokens.
      - Integration tests: each of the three mutation paths produces an Expo call (jest-mocked Expo client, assert payloads) + a `notifications` table row; Expo API returning an error does NOT cause the primary mutation to 500; recipient with zero `push_devices` rows is a no-op that still writes the notifications row.
    notes: "F2.1 of spec §4.2."

  - id: 15.F2.2
    title: notifications table + GET /v1/notifications + POST /v1/notifications/mark-all-read
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.7]
    acceptance_criteria:
      - New migration creating the `notifications` table:
          ```sql
          CREATE TABLE notifications (
            notification_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            type TEXT NOT NULL CHECK (type IN ('friend_request','friend_request_accepted','chat_message')),
            payload JSONB NOT NULL,
            read_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
          );
          CREATE INDEX idx_notifications_user_created ON notifications(user_id, created_at DESC);
          ```
      - Endpoints (both Cognito JWT required):
          - `GET /v1/notifications?limit=10` — returns the caller's latest `limit` rows ordered by `created_at DESC`. `limit` clamped server-side to `[1, 50]`. Response shape: `[{ notification_id, type, payload, read_at, created_at }, ...]`.
          - `POST /v1/notifications/mark-all-read` — bulk-sets `read_at = now()` WHERE `user_id = <caller>` AND `read_at IS NULL`. Returns `{ marked: <count> }`.
      - `db-schema.json` type guard updated.
      - Integration tests: empty list on new user; `GET` returns newest 10; `GET` with `limit=5` returns 5; `limit=0` clamps to 1; `limit=100` clamps to 50; `POST mark-all-read` flips `read_at` on all unread rows; second `POST` returns `{ marked: 0 }`.
    notes: "F2.2 of spec §4.2. F2.1 writes to this table."

  # F2.3, F2.4, F2.5, F2.6 are frontend-only — see phase-17 PRD.

  # ─── F3: CHAT MESSAGE PAGINATION ──────────────────────────────────────────

  - id: 15.F3.2
    title: Chat listMessages pagination contract-lock test
    agent: backenddeveloper
    done: false
    depends_on: []
    acceptance_criteria:
      - New integration test in the chat test suite (likely `tests/integration/test_chat_pagination.py` or wherever phase-8 locates chat tests).
      - Seed scenario: create a chat room with 55 messages (deterministic timestamps 1 sec apart).
      - Test call sequence:
          1. `listMessages(roomId, limit=20)` — assert 20 messages returned, newest first; assert `nextToken` is non-null; assert the returned 20 are messages 55..36 (newest batch).
          2. `listMessages(roomId, limit=30, nextToken=<prev nextToken>)` — assert 30 messages returned; assert `nextToken` non-null; assert returned are messages 35..6.
          3. `listMessages(roomId, limit=30, nextToken=<prev nextToken>)` — assert 5 messages returned; assert `nextToken` is null/empty; assert returned are messages 5..1.
      - No implementation change expected from this story — phase 8 already supports `limit` + `nextToken`. If the test fails, that is a bug caught by this story (fix it as part of this story).
    notes: "F3.2 of spec §4.3. Contract-lock test only."

  # ─── F4: BLOCKING INBOUND GATE ────────────────────────────────────────────

  - id: 15.F4.1
    title: Block cascade correctness — friendship + chat room deactivation on POST /v1/blocks
    agent: backenddeveloper
    done: false
    depends_on: []
    acceptance_criteria:
      - Review the existing phase-16 `POST /v1/blocks/{userId}` handler and verify (or add) the following cascading side effects:
          1. Delete any `friendships` rows between blocker and blocked (both directions).
          2. Delete any pending `friend_requests` rows between the two (both directions).
          3. Mark the shared chat room deactivated. If `chat_rooms.deactivated_at` column does not already exist (per phase-8 schema review), ADD it in a new migration in this story: `ALTER TABLE chat_rooms ADD COLUMN deactivated_at TIMESTAMPTZ NULL;`. Then update `POST /v1/blocks` to set `deactivated_at = now()` on the shared room.
      - `listMyRooms` (phase 8 query) excludes rooms where `deactivated_at IS NOT NULL` for BOTH members.
      - `onMessageInRoom` AppSync subscription (phase 8) and `sendMessage` mutation reject operations on deactivated rooms (`sendMessage` returns an AppSync error; subscription publishes are filtered out at the resolver level).
      - `DELETE /v1/blocks/{userId}` (unblock) does NOT reactivate the chat room, does NOT restore the friendship, does NOT recreate pending requests. The two users are back to being strangers who can send a new request and create a new room.
      - Integration tests:
          - A blocks B after a friendship + 20 messages → rooms-list is empty for both; friendship row gone; pending-request rows gone (if any); old `messages` rows still exist in DynamoDB (audit); `listMessages(oldRoomId)` returns 404 (room deactivated); `sendMessage(oldRoomId, ...)` returns an AppSync error.
          - B unblocks A → remain unfriended, old room stays deactivated with its history preserved, they can `POST /v1/friend-requests { to: A }` successfully and create a fresh room.
    notes: "F4.1 of spec §4.4."

  - id: 15.F4.2
    title: POST /v1/friend-requests rejects when either user is blocked
    agent: backenddeveloper
    done: false
    depends_on: [15.F4.1]
    acceptance_criteria:
      - Extend the phase-16 `POST /v1/friend-requests` handler to check blocks in BOTH directions before creating the request:
          - If `blocks(blocker=recipient, blocked=sender)` exists → return `403 { code: 'blocked', message: '' }`.
          - If `blocks(blocker=sender, blocked=recipient)` exists → return `403 { code: 'blocked', message: '' }`.
      - The error body is deliberately opaque — no identity leak. The frontend turns the code into user-friendly copy (per phase-17 story 17.F4.7).
      - Integration tests: blocked-by-recipient sender cannot send (403 code = 'blocked'); sender-who-blocked-recipient cannot send either (403); non-blocked sender can send (201).
    notes: "F4.2 of spec §4.4."

  - id: 15.F4.3
    title: GET /v1/users/:userId/can-request preflight endpoint
    agent: backenddeveloper
    done: false
    depends_on: [15.F4.1, 15.F4.2, 15.F5.3]
    acceptance_criteria:
      - New endpoint `GET /v1/users/{userId}/can-request`. Cognito JWT required; `caller = jwt.sub`; `recipient = <userId>` path param.
      - Response: `{ can_request: true } | { can_request: false, reason: 'blocked' | 'criteria_not_met' | 'already_friends' | 'request_pending' }`.
      - Check ladder (first match wins; later checks skipped):
          1. `blocked` — either direction (same logic as F4.2).
          2. `criteria_not_met` — recipient has `inbound_profession_filter_enabled = TRUE` AND caller's `professional_category` NOT IN recipient's `inbound_profession_filter_values`.
          3. `already_friends` — friendship row exists.
          4. `request_pending` — pending `friend_requests` row in EITHER direction (not just caller→recipient — a pending request from the recipient blocks a new send the other way too).
          5. `can_request: true` otherwise.
      - No details about which filter blocked / which profession mismatched are returned — only the opaque reason code.
      - Integration tests: one test per reason code (all four false branches + the true branch); ensure the ladder-ordering is correct (e.g. a user who is blocked AND fails criteria sees `blocked`, not `criteria_not_met`, because blocked is checked first).
    notes: "F4.3 of spec §4.4. Depends on F5.3 to have landed the inbound-profession check in place."

  # F4.4, F4.5, F4.6, F4.7 are frontend-only — see phase-17 PRD.

  # ─── F5: FILTERING ────────────────────────────────────────────────────────

  - id: 15.F5.1
    title: Deck Lambda filter application + profession-first tiered sort
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.2, 15.F1.3]
    acceptance_criteria:
      - Extend the `knotify-match` / `knotify-deck` Lambda to load caller's `users.deck_filter_preferences` JSONB on each deck fetch.
      - Candidates sorted by **tier number ascending**, where tier is computed as:
          - Define `profession_match = (candidate.professional_category ∈ caller.professional_categories)` when the caller has set that filter; otherwise `profession_match = True` by default.
          - Let `N_other` = number of non-profession filters the caller has set (age, religions/sects, countries, districts, min-education, marital-statuses).
          - Let `N_matched` = number of those non-profession filters the candidate matches.
          - `tier = (0 if profession_match else N_other + 1) + (N_other - N_matched)`.
          - Lower tier = better rank.
      - Filter semantics:
          - Age: `candidate.age ∈ [caller.age_min, caller.age_max]` (inclusive).
          - `religions`: `candidate.religion ∈ caller.religions`.
          - `sects`: `candidate.subsect ∈ caller.sects` (applied only if the caller has a non-empty `sects` list — independent filter from religion).
          - `countries`: `candidate.resident_country_code ∈ caller.countries` (country codes, not full names).
          - `districts`: `candidate.district ∈ caller.districts`.
          - `min_education_level`: candidate's `education_level` ordinal `≥` caller's minimum (ordinals from the backend reference table — see next AC).
          - `marital_statuses`: `candidate.marital_status ∈ caller.marital_statuses`.
          - `professional_categories`: capped at 3 — Lambda rejects the request with `400 invalid_filter { field: 'professional_categories' }` if the JSONB has more.
      - New reference table `education_levels(level TEXT PRIMARY KEY, ordinal INT NOT NULL)` created in F1.2 OR here (whichever lands first — if F1.2 does not create it, this story does). Seeded from the existing education-level JSON config.
      - Within each tier, the F1.3 deterministic shuffle orders the candidates.
      - Integration tests:
          - All filters empty → pure shuffled pool, no tiering visible.
          - `professional_categories = ["Medicine — Doctor (MBBS / MD / MS / DM)"]` only → doctors appear first in the response.
          - Profession + district set → doctors in those districts first, then doctors elsewhere, then non-doctors in those districts, then everyone else.
          - Age filter alone excludes candidates outside the range (via the tiering — they drop to the bottom tier, not outright excluded).
          - Min education filter alone ranks candidates meeting it ahead of those who don't.
          - `professional_categories` with 4 entries → 400 `invalid_filter`.
    notes: "F5.1 of spec §4.5. Note: filters are SOFT (prioritize, not exclude) per Q3-B and Q5-C of the design spec."

  - id: 15.F5.2
    title: GET /v1/profile/filters + PATCH /v1/profile/filters endpoints
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.2]
    acceptance_criteria:
      - Two new endpoints (both Cognito JWT required):
          - `GET /v1/profile/filters` — returns `{ deck_filter_preferences, inbound_profession_filter_enabled, inbound_profession_filter_values }` for the caller.
          - `PATCH /v1/profile/filters` — accepts the same shape as the request body, replaces (NOT merges) the caller's three stored columns.
      - Validation on PATCH:
          - `age_min >= 23`, `age_max <= 65`, `age_min <= age_max`. On violation: `400 invalid_filter { field: 'age_range' }`.
          - `deck_filter_preferences.professional_categories.length <= 3`. On violation: `400 invalid_filter { field: 'professional_categories' }`.
          - `inbound_profession_filter_values.length <= 3`. On violation: `400 invalid_filter { field: 'inbound_profession_filter_values' }`.
          - Every enum value (religions, sects, countries, districts, education levels, marital statuses, professional categories) validates against the backend reference tables. On any mismatch: `400 invalid_filter_value { field: '<name>', value: '<offending>' }`.
      - Idempotent on identical payloads (PATCH + same body = 200, no-op write).
      - Integration tests: each validation branch + a happy-path round-trip + an idempotent-write test.
    notes: "F5.2 of spec §4.5."

  - id: 15.F5.3
    title: POST /v1/friend-requests defense-in-depth — inbound-profession filter
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.2, 15.F4.2]
    acceptance_criteria:
      - The frontend already runs F4.3's preflight before sending a friend request. But a malicious or buggy client can skip preflight and POST directly. This story adds the same inbound-profession check on the mutation.
      - `POST /v1/friend-requests` check ladder (inserted BETWEEN the blocks check from F4.2 and the normal create):
          1. `blocked` (from F4.2) → 403 `blocked`.
          2. `criteria_not_met` — recipient has `inbound_profession_filter_enabled = TRUE` AND sender's `professional_category` NOT IN recipient's `inbound_profession_filter_values` → 403 `criteria_not_met`.
          3. `already_friends` / `request_pending` branches (existing phase-16 behavior, likely 409 Conflict) unchanged.
          4. Otherwise create the request.
      - Integration tests:
          - Sender's profession in recipient's inbound list → 201 (normal create).
          - Sender's profession NOT in recipient's inbound list → 403 `criteria_not_met`.
          - Recipient has `inbound_profession_filter_enabled = FALSE` → any profession passes.
          - Recipient has enabled but empty `inbound_profession_filter_values` (edge case — all professions blocked) → 403 for any sender. (Defensive — the PATCH endpoint allows `enabled=true` with empty values; this is where that configuration lands. The frontend should prevent it, but the backend tolerates it.)
    notes: "F5.3 of spec §4.5. Defense-in-depth for the preflight in F4.3."

  # F5.4, F5.5, F5.6, F5.7 are frontend-only — see phase-17 PRD.

  # ─── F6: DECK SHUFFLE + ENDLESS LOOP ──────────────────────────────────────

  # F6.1 and F6.2 are frontend-only — the shuffle + exhaustion-loop logic is
  # covered by F1.3 above.

  # ─── F7: PROFILE EDIT ─────────────────────────────────────────────────────

  - id: 15.F7.1
    title: PATCH /v1/profile/me — immutable-field enforcement
    agent: backenddeveloper
    done: false
    depends_on: []
    acceptance_criteria:
      - In the phase-6 `knotify-profile` PATCH handler, add a canonical constant:
          ```python
          IMMUTABLE_PROFILE_FIELDS = {
              "user_id","email","username","first_name","last_name","sex","birthday",
              "religion","subsect","fathers_name","mothers_name",
              "college_name","higher_secondary","high_school",
              "higher_secondary_passing_year","high_school_passing_year",
              "profile_complete_verified","created_at","updated_at","deleted_at",
              "age",
          }
          ```
      - For every key in the PATCH body:
          - Key ∈ `IMMUTABLE_PROFILE_FIELDS` AND value ≠ current DB value → return `400 { code: 'immutable_field', field: '<name>' }`.
          - Key ∈ `IMMUTABLE_PROFILE_FIELDS` AND value == current DB value → silently accept (idempotent PATCH echo).
      - Integration tests: each immutable field — attempted change → 400 with the correct `field`; echoed value → 200 no-op; editable field (e.g. `job_title`) → 200 and the value updates.
    notes: "F7.1 of spec §4.7."

  # F7.2–F7.6 are frontend-only — see phase-17 PRD.

  # ─── F8: S3 UPLOAD DURING REGISTRATION ────────────────────────────────────

  - id: 15.F8.1
    title: Schema additions — users.selfie_key + users.profile_image_keys
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.4]
    acceptance_criteria:
      - New migration adding to `users`:
          - `selfie_key TEXT NULL` — S3 object key (NOT a URL). Null until onboarding completes.
          - `profile_image_keys TEXT[] NOT NULL DEFAULT '{}'::text[]` — ordered array of S3 object keys.
      - Keys-not-URLs is the intentional storage model per spec §4.8 — signing happens on read (in a future gallery phase), not on write, so a future CDN/bucket change doesn't require data migration.
      - `db-schema.json` type guard updated.
      - Migration test applies cleanly on dev; rollback cleanly drops both columns.
    notes: "F8.1 of spec §4.8."

  - id: 15.F8.2
    title: PATCH /v1/profile/me accepts selfie_key + profile_image_keys with ownership validation (absorbs ex-12.6)
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.5, 15.F8.1]
    acceptance_criteria:
      - Extend the phase-6 profile PATCH handler to accept `selfie_key: str | None` and `profile_image_keys: list[str]` in the request body.
      - Validation per key:
          1. Key path prefix must be exactly `<sha256(user_id)>/Selfie/` for `selfie_key`, or `<sha256(user_id)>/ProfileImages/` for each entry in `profile_image_keys[]`. Reject with `403 { code: 'invalid_key_ownership' }` otherwise. User can only persist their own uploaded keys.
          2. `headObject` call to the correct bucket (determined by the user's `sex`) verifies the object actually exists. Reject with `400 { code: 'key_not_uploaded' }` if it doesn't. (Guards against clients saving keys from failed uploads.)
      - **No CloudFront URL rewriting on write** — stored keys stay as object keys. The gallery read endpoint (future phase) will do the signing.
      - Integration tests:
          - User uploads a selfie via F1.5, PATCHes with returned key, GET `/profile/me` returns the same `selfie_key` ✓.
          - User 2 tries to PATCH with user 1's `selfie_key` → 403 `invalid_key_ownership` ✓.
          - User PATCHes with a well-formed key that was never uploaded (no S3 object) → 400 `key_not_uploaded` ✓.
          - User PATCHes with 3 valid `profile_image_keys` → GET returns all 3 in order.
    notes: "F8.2 of spec §4.8. Absorbs ex-phase-12 story 12.6 with the new key-not-URL storage model."

  # F8.3, F8.4, F8.5 are frontend-only — see phase-17 PRD.

  - id: 15.F8.6
    title: End-to-end upload + read integration test (ex-12.7)
    agent: backenddeveloper
    done: false
    depends_on: [15.F8.1, 15.F8.2, 15.F1.5, 15.F1.6]
    acceptance_criteria:
      - New integration test `tests/integration/uploads_e2e_test.py` (or extend existing uploads e2e test location if one exists):
          - Sub-test 1 — male user happy path: sign up a user with `sex=male`, complete sign-in, request presigned URL via `POST /v1/profile/selfie`, PUT a JPEG, PATCH `/v1/profile/me` with the returned `selfie_key`, GET `/v1/profile/me`, verify `selfie_key` exactly matches what was PATCHed. Also verify the object exists at `<sha256(user_id)>/Selfie/<uuid>.jpg` in the male bucket.
          - Sub-test 2 — female user happy path: analogous, uses the female bucket.
          - Sub-test 3 — cross-user attack: user 2 (any sex) attempts to PATCH with user 1's `selfie_key` → 403.
          - Sub-test 4 — file-size enforcement: attempt to PUT a 20 MB payload via the presigned URL → S3 rejects with 400 (Content-Length-Range violation).
      - Test runs against the live dev Supabase + dev AWS stack (same pattern as existing phase-6/phase-8 e2e tests).
    notes: "Absorbs ex-phase-12 story 12.7 per spec §4.8 F8.6."
