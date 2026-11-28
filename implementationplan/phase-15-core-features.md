phase: 15
title: Core features — notifications, chat pagination, blocking inbound gate, filtering, deck shuffle, profile edit, S3 uploads
last_updated: 2026-11-28 (post-brainstorm rewrite — see `phasebrainstorms/phase-15-core-features-brainstorm.md`. Key changes: F1.7 deleted (push_tokens Lambda already shipped in phase 8); F2.1 rewritten as a verify-and-gap-fill against the existing DynamoDB Notifications stream (no synchronous Expo call); F2.2 rewritten to read from DynamoDB (not a new Postgres table); F1.3 pinned to ORDER BY on hour_bucket seed (no seen-tracker); F4.1 audit-first before any schema touch; stale "phase-16" references replaced with "phase-6"; deck route fixed to `/v1/match/deck`; Lambda path prefix fixed to `infrastructure/src/functions/`; F4.3 depends_on corrected; F8.6 F1.6 dep removed; F5.2 validation moved from Postgres reference tables to a new `knotify_obs.reference_enums` Python module seeded from `knotify-frontend/src/config/options/`. Original creation 2026-11-27 from `knotify-frontend/docs/superpowers/specs/2026-11-27-phase-17-core-features-design.md`; absorbs the entirety of former phase 12 "S3 photos and uploads" which is deleted from the index.)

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
    title: Filter schema migration + reference_enums Python layer module
    agent: backenddeveloper
    done: false
    depends_on: []
    tracking_issue: 207
    acceptance_criteria:
      - New Postgres migration under `infrastructure/db/migrations/` (next free numeric index after 0022) adds three columns to the `users` table:
          - `deck_filter_preferences JSONB NOT NULL DEFAULT '{}'::jsonb` — saved filter set shape per spec §4.1 F1.2.
          - `inbound_profession_filter_enabled BOOLEAN NOT NULL DEFAULT FALSE` — "only accept requests from these professions" opt-in.
          - `inbound_profession_filter_values TEXT[] NOT NULL DEFAULT '{}'::text[]` — allowlist for the opt-in gate.
      - Indexes: GIN on `deck_filter_preferences`; btree on `inbound_profession_filter_enabled`.
      - `db-schema.json` type guard updated to include the three new columns.
      - Migration applies cleanly on dev Supabase; schema matches `db-schema.json` after apply.
      - Rollback test — a `DOWN` migration cleanly drops the three columns and the two indexes.
      - **NO new Postgres reference tables.** The users table already stores religion/subsect/district/education_level/marital_status/professional_category/resident_country_code as plain TEXT (no CHECK). Validation for F5.2 lives in a backend Python module (next bullet), not in new tables.
      - New Python module `infrastructure/src/layers/obs/python/knotify_obs/reference_enums.py` (exact path confirmed by developer during dispatch — if `obs` layer path differs, use the correct existing layer that both profile and match Lambdas already import). Module exports `frozenset` constants seeded at build time from the frontend JSON files under `knotify-frontend/src/config/options/`:
          - `ALLOWED_RELIGIONS`              ← `options/religion.json`
          - `ALLOWED_SECTS`                  ← `options/islamicSubsect.json`
          - `ALLOWED_DISTRICTS`              ← `options/kashmirDistricts.json`
          - `ALLOWED_EDUCATION_LEVELS`       ← `options/educationLevel.json`
          - `ALLOWED_MARITAL_STATUSES`       ← `options/maritalStatus.json`
          - `ALLOWED_PROFESSIONAL_CATEGORIES`← `options/professionalCategory.json`
          - `ALLOWED_COUNTRIES`              ← `countries.ts` (TypeScript source — extract the `iso2` field from every entry in the exported `countries` array; one frozenset of ~193 ISO 3166-1 alpha-2 codes). The seed step for this one is a tiny Python script run once during the F1.2 PR: parse the `.ts` file and emit the frozenset literal into the Python module.
        Plus one ordinal dict: `EDUCATION_LEVEL_ORDINALS: dict[str, int]` where the value is `index + 1` of the entry in `educationLevel.json` (array order).
      - Seed data is copied **manually once** into the Python module as literal frozensets. Not read from the frontend JSON at runtime — the backend owns its own copy. When the frontend adds a new value, the backend gets an updated copy via a follow-up PR.
      - Unit test for the module: each constant is non-empty, each is a `frozenset`, `EDUCATION_LEVEL_ORDINALS` has the same keys as `ALLOWED_EDUCATION_LEVELS`, `ALLOWED_COUNTRIES` contains at least 190 codes.
    notes: "F1.2 of spec §4.1. Backend enum validation uses the Python module (Option B from the brainstorm resolution), not Postgres reference tables. Consumed by F5.1, F5.2, F5.3, and F4.3."

  - id: 15.F1.3
    title: Deck Lambda deterministic shuffle + hour-bucket cursor advance
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.2]
    tracking_issue: 208
    acceptance_criteria:
      - Extend the existing `match` Lambda (`infrastructure/src/functions/match/handler.py`) with server-side deterministic shuffle on the deck-fetch path (`GET /v1/match/deck`). The shuffle lives in the SQL `ORDER BY` against `deck_view`, NOT as a materialized-view change and NOT as a new seen-tracker table.
      - SQL shape: `ORDER BY md5(:user_id::text || deck_view.user_id::text || :hour_bucket::text)`. Both `:user_id` and `:hour_bucket` bound from the Lambda, where `hour_bucket = floor(extract(epoch from now()) / 3600)` computed in Python at request time.
      - Pagination uses the existing phase-7 cursor model. The cursor serializes `(hour_bucket, offset)`. When the next page's offset equals the known eligible-pool size for this viewer under the current `hour_bucket`, the Lambda advances the cursor to `(hour_bucket + 1, 0)` on the NEXT request — client-visible effect is an endless reshuffled pool. The endpoint returns `[]` only when the globally-eligible pool is literally zero (handled frontend-side by phase-17 story 17.F5.7).
      - Integration test: view 100% of a 50-candidate eligible pool via paginated `GET /v1/match/deck` calls; the next call after exhaustion returns a non-empty reshuffled page from the same pool.
      - Integration test: within a single `hour_bucket` window, pagination order for the same viewer is stable (no re-shuffle on each call within the hour).
      - Integration test: deliberately exhaust every candidate (block or unfriend everyone) → `GET /v1/match/deck` returns `[]`.
    notes: "F1.3 of spec §4.1. Brainstorm resolution: Option (b) — ORDER BY in match handler SQL. No materialized-view change, no new seen-tracker table."

  - id: 15.F1.4
    title: Two sex-partitioned S3 buckets + VPC Gateway endpoint (ex-12.1 + ex-12.2 reshaped)
    agent: backenddeveloper
    done: false
    depends_on: []
    tracking_issue: 209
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
      - Integration test: use the existing `_smoke` Lambda from phase 0 (already inside the private VPC subnet) to call `list_objects_v2` on each new bucket. The test asserts both calls succeed, and that the route taken is the VPC Gateway endpoint (no NAT or public route). If `_smoke` is unsuitable, fall back to `hello` and reconfigure it to VPC-attached temporarily; the choice and reasoning are documented in the PR description.
      - `terraform validate` + `terraform plan` clean in dev and prod.
    notes: "Absorbs ex-phase-12 story 12.1 + 12.2, reshaped to two buckets per spec §4.1 F1.4."

  - id: 15.F1.5
    title: knotify-uploads Lambda with per-sex presigned URLs + API routes (ex-12.3 + ex-12.4 reshaped)
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.4]
    tracking_issue: 210
    acceptance_criteria:
      - `infrastructure/src/functions/uploads/` Lambda implementing two endpoints:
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
    tracking_issue: 211
    acceptance_criteria:
      - Two `aws_cloudfront_distribution` resources (one per bucket), each with:
          - OAC (Origin Access Control); the bucket policy grants only this OAC.
          - `aws_cloudfront_public_key` + `aws_cloudfront_key_group` for signed-URL verification. Private key stored in Secrets Manager.
      - Helper module exposing a Python function `sign_photo_url(object_key: str, bucket_owner: Literal['male','female']) -> str` with a 1-hour expiry. The helper picks the correct distribution's keypair based on `bucket_owner`.
      - Integration test: a Lambda generates a signed URL for a known object; the test fetches it (receives the object bytes); the same URL after 1 hour returns 403.
      - **This story does NOT extend the profile PATCH handler** — that extension lives in F8.2 with the new key-not-URL storage model.
    notes: "Absorbs ex-phase-12 story 12.5 per spec §4.1 F1.6."

  # F1.7 DELETED 2026-11-28 — already shipped in phase 8.
  #
  # The `push_tokens` Lambda already exists at
  # `infrastructure/src/functions/push_tokens/handler.py` and already serves
  # `POST /v1/push-tokens`. Storage is DynamoDB with key (user_id PK,
  # device_id SK). Upsert semantics + JWT identity are in place. The
  # downstream fan-out (push_fanout Lambda) is ALSO already live, consuming
  # DynamoDB Streams from both the ChatMessages table AND the Notifications
  # table, and pushing to Expo using a Secrets-Manager-stored credential
  # (`knotify-prod-expo-push-credential`).
  #
  # What phase 15 actually needs from this area is covered by F2.1
  # (verify/gap-fill the write sites) and F2.2 (new read endpoints). No new
  # Postgres `push_devices` table, no new POST /v1/push-tokens endpoint.

  # ─── F2: EXPO NOTIFICATIONS END-TO-END ────────────────────────────────────

  - id: 15.F2.1
    title: Verify friend-request mutations write to DynamoDB Notifications table (gap-fill only)
    agent: backenddeveloper
    done: false
    depends_on: []
    tracking_issue: 212
    acceptance_criteria:
      - **No new Expo fan-out code.** The `push_fanout` Lambda already consumes DynamoDB Streams on both the ChatMessages table AND the Notifications table, and sends to Expo. The `notifications_publisher` Lambda already consumes the same Notifications stream and publishes AppSync subscription mutations (powers the bell dropdown's real-time ping). The chat `sendMessage` resolver already writes to ChatMessages (phase 8). Nothing to build on the fan-out side.
      - Audit phase: inspect the phase-6 `friends` Lambda (`infrastructure/src/functions/friends/handler.py`) and verify that:
          - `POST /v1/friend-requests` writes a row to the DynamoDB Notifications table with `type='friend_request_received'`, `user_id=<recipient>`, and a payload containing `{ from_user_id, from_first_name, request_id }`. (Type name must match what `notifications_publisher` handles — it already routes `friend_request_received` to `publishNotification`.)
          - `POST /v1/friend-requests/:id/accept` writes a row with `type='friend_request_accepted'`, `user_id=<original sender>`, and a payload containing `{ from_user_id, from_first_name, room_id }`. (`notifications_publisher` already routes this type to `_publishFriendRequestUpdated`.)
      - If either write is missing, ADD it in this story. Use the same DynamoDB Notifications table schema already consumed downstream. If a different type name is used upstream, either align the writers OR add the new type names to the downstream router — do not fork.
      - Integration tests: a friend-request send inserts the expected Notifications row with the right type + payload; an accept inserts its row the same way. (The downstream Expo and AppSync fan-out are already exercised by phase-8 tests; this story only asserts the WRITE happens.)
      - Explicit NOT in scope: Expo Push API calls, AppSync publish calls, duplicate Postgres tables for notifications or push_devices.
    notes: "F2.1 rewritten 2026-11-28. Original synchronous Expo fan-out approach was based on a stale design; phase 8 already shipped stream-driven fan-out. This story is now purely 'make sure the friends Lambda writes to the existing Notifications table'."

  - id: 15.F2.2
    title: GET /v1/notifications + POST /v1/notifications/mark-all-read (reading the existing DynamoDB Notifications table)
    agent: backenddeveloper
    done: false
    depends_on: []
    tracking_issue: 213
    acceptance_criteria:
      - **NO new Postgres table.** The Notifications data store is DynamoDB. Row writers already exist (phase-6 friends Lambda via F2.1; phase-8 chat via sendMessage). Row consumers already exist (notifications_publisher + push_fanout). This story adds only the two user-facing REST endpoints that do not currently exist.
      - New Lambda (or extend an existing one — developer picks the best fit; likely a new `infrastructure/src/functions/notifications/` Lambda or an extension of an existing read-path Lambda). Two HTTP API Gateway v2 routes:
          - `GET /v1/notifications?limit=10` — returns the caller's latest `limit` rows ordered by `created_at DESC`. `limit` clamped server-side to `[1, 50]`. Response shape: `[{ notification_id, type, payload, read_at, created_at }, ...]`. Implementation: DynamoDB Query on the Notifications table using `user_id` partition key with `ScanIndexForward=False` (newest first). If `read_at` is not currently a stored attribute, allow it to be absent in the response (null).
          - `POST /v1/notifications/mark-all-read` — sets `read_at = now()` on every unread row for the caller. Implementation: DynamoDB Query to fetch all items where `attribute_not_exists(read_at)`, then `BatchWriteItem` (or individual `UpdateItem` calls if the row count is small enough that a parallel approach is overkill). Returns `{ marked: <count> }`.
          - Both routes behind Cognito JWT authorizer. `user_id` from JWT `sub` claim only, never from body or query params.
      - If the existing Notifications DynamoDB table does NOT have a `read_at` attribute in its schema, the dev adds it as a non-key attribute (DynamoDB is schemaless at the non-key level — no migration needed; UpdateItem can add attributes to existing items). Document the choice in the Lambda's handler docstring.
      - Integration tests: empty list on a new user; `GET` returns newest 10 for a user with 15 notifications (seeded by direct DynamoDB writes in the test); `GET` with `limit=5` returns 5; `limit=0` clamps to 1; `limit=100` clamps to 50; `POST mark-all-read` flips `read_at` on all unread rows; second `POST` returns `{ marked: 0 }` (idempotent).
      - `terraform plan` clean after the new routes land.
    notes: "F2.2 rewritten 2026-11-28 to read from the existing DynamoDB Notifications table (shipped in phase 8) instead of creating a parallel Postgres one. Spec §4.2."

  # F2.3, F2.4, F2.5, F2.6 are frontend-only — see phase-17 PRD.

  # ─── F3: CHAT MESSAGE PAGINATION ──────────────────────────────────────────

  - id: 15.F3.2
    title: Chat listMessages pagination contract-lock test
    agent: backenddeveloper
    done: false
    depends_on: []
    tracking_issue: 214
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
    title: Block cascade correctness — audit existing phase-6/phase-8 behavior, gap-fill only
    agent: backenddeveloper
    done: false
    depends_on: []
    tracking_issue: 215
    acceptance_criteria:
      - **AUDIT STEP (mandatory, before any schema change).** Investigate the current state of the block cascade. Specifically:
          1. Read `infrastructure/src/functions/blocks/handler.py` and document exactly what `POST /v1/blocks/{userId}` does today. Does it delete friendships? Pending friend-requests? Touch chat rooms?
          2. Inspect `infrastructure/src/functions/deactivate_chat_rooms/handler.py` and `infrastructure/src/tests/integration/test_blocks_chat_integration.py` to understand the existing chat-room deactivation mechanism. What is the deactivation signal (column name, flag, or something else)?
          3. Inspect migrations 0016 (`grant_delete_for_block_and_unfriend`) and 0017 (`grant_delete_and_rls_policy_on_users`) to understand the permissions model around block cascades.
          4. Inspect the phase-8 chat_resolver handler for how it treats "deactivated" chat rooms.
        Document findings as a 15-line comment at the top of the F4.1 PR description. No code changes until the audit is written.
      - **GAP-FILL STEP (after audit).** For each of the following expected behaviors, either verify it already works (write a contract-lock integration test to lock it) OR implement the gap:
          1. `POST /v1/blocks/{userId}` → friendships rows between blocker and blocked are deleted (both directions).
          2. `POST /v1/blocks/{userId}` → pending `friend_requests` rows between the two are deleted (both directions).
          3. `POST /v1/blocks/{userId}` → the shared chat room is marked as deactivated via whatever mechanism the audit identified. **DO NOT add a new `deactivated_at` column** unless the audit proves no deactivation mechanism exists today — in which case, re-surface this to the main agent before touching schema.
      - `listMyRooms` (phase 8) excludes the deactivated room (verify or fix).
      - `onMessageInRoom` AppSync subscription and `sendMessage` mutation reject operations on deactivated rooms (verify or fix).
      - `DELETE /v1/blocks/{userId}` (unblock) does NOT reactivate the chat room, does NOT restore the friendship, does NOT recreate pending requests.
      - Integration tests (either new or verifying existing behavior):
          - A blocks B after a friendship + 20 messages → rooms-list is empty for both; friendship row gone; pending-request rows gone (if any); old DynamoDB chat messages still exist as audit trail; `listMessages(oldRoomId)` returns 404 or empty-with-deactivated-error; `sendMessage(oldRoomId, ...)` returns an AppSync error.
          - B unblocks A → remain unfriended, old room stays deactivated with its history preserved, they can `POST /v1/friend-requests { to: A }` successfully and create a fresh room.
    notes: "F4.1 rewritten 2026-11-28. Phase-6 and phase-8 likely already ship most of this (deactivate_chat_rooms Lambda, blocks handler, migrations 0016/0017 around block-related permissions). Audit first; fill gaps only; do not add a redundant `deactivated_at` column."

  - id: 15.F4.2
    title: POST /v1/friend-requests rejects when either user is blocked
    agent: backenddeveloper
    done: false
    depends_on: [15.F4.1]
    tracking_issue: 216
    acceptance_criteria:
      - Extend the phase-6 `POST /v1/friend-requests` handler to check blocks in BOTH directions before creating the request:
          - If `blocks(blocker=recipient, blocked=sender)` exists → return `403 { code: 'blocked', message: '' }`.
          - If `blocks(blocker=sender, blocked=recipient)` exists → return `403 { code: 'blocked', message: '' }`.
      - The error body is deliberately opaque — no identity leak. The frontend turns the code into user-friendly copy (per phase-17 story 17.F4.7).
      - Integration tests: blocked-by-recipient sender cannot send (403 code = 'blocked'); sender-who-blocked-recipient cannot send either (403); non-blocked sender can send (201).
    notes: "F4.2 of spec §4.4."

  - id: 15.F4.3
    title: GET /v1/users/:userId/can-request preflight endpoint
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.2, 15.F4.1, 15.F4.2]
    tracking_issue: 217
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
    notes: "F4.3 of spec §4.4. Reads inbound-profession columns from F1.2's migration. Independent of F5.3 (mutation-side defense-in-depth) — both land separately."

  # F4.4, F4.5, F4.6, F4.7 are frontend-only — see phase-17 PRD.

  # ─── F5: FILTERING ────────────────────────────────────────────────────────

  - id: 15.F5.1
    title: Deck Lambda filter application + profession-first tiered sort
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.2, 15.F1.3]
    tracking_issue: 218
    acceptance_criteria:
      - Extend the `match` Lambda (`infrastructure/src/functions/match/handler.py`) to load the caller's `users.deck_filter_preferences` JSONB on each deck fetch.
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
          - `min_education_level`: candidate's `education_level` ordinal `≥` caller's minimum. Ordinals come from `knotify_obs.reference_enums.EDUCATION_LEVEL_ORDINALS` (created in F1.2).
          - `marital_statuses`: `candidate.marital_status ∈ caller.marital_statuses`.
          - `professional_categories`: capped at 3 — Lambda rejects the request with `400 invalid_filter { field: 'professional_categories' }` if the JSONB has more.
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
    tracking_issue: 219
    acceptance_criteria:
      - Two new endpoints (both Cognito JWT required):
          - `GET /v1/profile/filters` — returns `{ deck_filter_preferences, inbound_profession_filter_enabled, inbound_profession_filter_values }` for the caller.
          - `PATCH /v1/profile/filters` — accepts the same shape as the request body, replaces (NOT merges) the caller's three stored columns.
      - Validation on PATCH:
          - `age_min >= 23`, `age_max <= 65`, `age_min <= age_max`. On violation: `400 invalid_filter { field: 'age_range' }`.
          - `deck_filter_preferences.professional_categories.length <= 3`. On violation: `400 invalid_filter { field: 'professional_categories' }`.
          - `inbound_profession_filter_values.length <= 3`. On violation: `400 invalid_filter { field: 'inbound_profession_filter_values' }`.
          - Enum validation against `knotify_obs.reference_enums` (created in F1.2):
              - `religions[i] ∈ ALLOWED_RELIGIONS`
              - `sects[i] ∈ ALLOWED_SECTS`
              - `districts[i] ∈ ALLOWED_DISTRICTS`
              - `min_education_level ∈ ALLOWED_EDUCATION_LEVELS`
              - `marital_statuses[i] ∈ ALLOWED_MARITAL_STATUSES`
              - `professional_categories[i] ∈ ALLOWED_PROFESSIONAL_CATEGORIES`
              - `inbound_profession_filter_values[i] ∈ ALLOWED_PROFESSIONAL_CATEGORIES`
              - `countries[i] ∈ ALLOWED_COUNTRIES` (ISO 3166-1 alpha-2 codes).
            On any mismatch: `400 invalid_filter_value { field: '<name>', value: '<offending>' }`.
      - Idempotent on identical payloads (PATCH + same body = 200, no-op write).
      - Integration tests: each validation branch + a happy-path round-trip + an idempotent-write test.
    notes: "F5.2 of spec §4.5."

  - id: 15.F5.3
    title: POST /v1/friend-requests defense-in-depth — inbound-profession filter
    agent: backenddeveloper
    done: false
    depends_on: [15.F1.2, 15.F4.2]
    tracking_issue: 220
    acceptance_criteria:
      - The frontend already runs F4.3's preflight before sending a friend request. But a malicious or buggy client can skip preflight and POST directly. This story adds the same inbound-profession check on the mutation.
      - `POST /v1/friend-requests` check ladder (inserted BETWEEN the blocks check from F4.2 and the normal create):
          1. `blocked` (from F4.2) → 403 `blocked`.
          2. `criteria_not_met` — recipient has `inbound_profession_filter_enabled = TRUE` AND sender's `professional_category` NOT IN recipient's `inbound_profession_filter_values` → 403 `criteria_not_met`.
          3. `already_friends` / `request_pending` branches (existing phase-6 behavior, likely 409 Conflict) unchanged.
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
    tracking_issue: 221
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
    tracking_issue: 222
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
    tracking_issue: 223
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
    depends_on: [15.F8.1, 15.F8.2, 15.F1.5]
    tracking_issue: 224
    acceptance_criteria:
      - New integration test `tests/integration/uploads_e2e_test.py` (or extend existing uploads e2e test location if one exists):
          - Sub-test 1 — male user happy path: sign up a user with `sex=male`, complete sign-in, request presigned URL via `POST /v1/profile/selfie`, PUT a JPEG, PATCH `/v1/profile/me` with the returned `selfie_key`, GET `/v1/profile/me`, verify `selfie_key` exactly matches what was PATCHed. Also verify the object exists at `<sha256(user_id)>/Selfie/<uuid>.jpg` in the male bucket.
          - Sub-test 2 — female user happy path: analogous, uses the female bucket.
          - Sub-test 3 — cross-user attack: user 2 (any sex) attempts to PATCH with user 1's `selfie_key` → 403.
          - Sub-test 4 — file-size enforcement: attempt to PUT a 20 MB payload via the presigned URL → S3 rejects with 400 (Content-Length-Range violation).
      - Test runs against the live dev Supabase + dev AWS stack (same pattern as existing phase-6/phase-8 e2e tests).
    notes: "Absorbs ex-phase-12 story 12.7 per spec §4.8 F8.6."
