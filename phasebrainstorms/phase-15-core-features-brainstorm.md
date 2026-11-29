# Phase 15 brainstorm — Core features

## 2026-11-28 09:33 brainstorm

Scope of this brainstorm: review `implementationplan/phase-15-core-features.md` (19 stories, all `backenddeveloper`) against the current repo state before dispatch. The PRD is well-structured and scoped; findings below are ordered by severity so the biggest reshape items surface first.

### CRITICAL drift — F1.7 / F2.1 / F2.2 may describe work that is already shipped (or is shipping to the wrong store)

The PRD treats push notifications and the notifications table as net-new backend work. The repo says otherwise. Three Lambdas from the phase-8 chat shipout already handle most of this:

- `infrastructure/src/functions/push_tokens/handler.py` — docstring: "knotify-push-tokens Lambda handler. POST /v1/push-tokens — register or refresh a device push notification token. Acts as an upsert: DynamoDB PutItem on (user_id PK, device_id SK)." Already live. Routes already registered.
- `infrastructure/src/functions/notifications_publisher/handler.py` — "Consumes a DynamoDB Stream on the Notifications table and publishes AppSync mutations when new notification rows are inserted." Already live. Writes rows in a DynamoDB Notifications table and publishes `publishNotification` / `_publishFriendRequestUpdated` AppSync mutations.
- `infrastructure/src/functions/push_fanout/handler.py` — "Consumes DynamoDB Stream events from TWO sources: ChatMessages (recipient) + Notifications (user_id)". Already live. Reads Expo token from Secrets Manager (`knotify-prod-expo-push-credential`) in bearer mode.

Implications for the three affected stories:

- **F1.7 (push_devices table + POST /v1/push-tokens)** — the endpoint already exists, routed and tested. The storage is DynamoDB (`(user_id PK, device_id SK)`), not the Postgres `push_devices` table the PRD prescribes. Two options: (a) drop F1.7 as already-shipped and align F2.1 on the existing DynamoDB device table; (b) accept a net-new Postgres mirror, which duplicates state and will drift. Strongly recommend (a).
- **F2.1 (Expo push fan-out hook)** — the fan-out is already stream-driven, not synchronously bolted onto each handler. ChatMessage writes already trigger `push_fanout` via DynamoDB Streams; Notifications writes already trigger `push_fanout` + `notifications_publisher` via streams. What remains under phase 15 is specifically: ensure `POST /v1/friend-requests` and `POST /v1/friend-requests/:id/accept` write to the DynamoDB Notifications table (they probably already do, since `notifications_publisher` handles `friend_request_received` and `friend_request_accepted` types in its switch). Verify before coding; if writes are already present, F2.1 may collapse to "contract-lock integration test" like F3.2.
- **F2.2 (notifications table + GET + mark-all-read)** — the Notifications store exists but in DynamoDB. The two endpoints (`GET /v1/notifications?limit=10` + `POST /v1/notifications/mark-all-read`) have no matches in the repo and are genuinely new. The AC should be rewritten to read from the existing DynamoDB table, not a brand-new Postgres one.

This is the biggest reshape item in the phase. Do not dispatch F1.7 / F2.1 / F2.2 until the PRD is rewritten against the shipped architecture. The frontend spec of record (`knotify-frontend/.../2026-11-27-phase-17-core-features-design.md`) may have been written without knowledge of phase 8's architecture — worth cross-checking.

### MAJOR drift — F1.3 deck shuffle assumes a seen-tracker that the repo doesn't have

F1.3 says "On seen-tracker exhaustion (DynamoDB or whichever existing phase-7 table tracks seen candidates per viewer)". A `seen_` / `viewed_` grep returns nothing matching the shape the story assumes. The actual phase-7 deck mechanism is a materialized view `deck_view` (migrations `0009_deck_view.sql`, `0011_deck_view_extended.sql`, `0020_deck_view_add_marital_status_and_marriage_time.sql`) refreshed by a `refresh_deck_view` Lambda. Match handler reads from `deck_view` with a `WHERE app.requesting_user_sex` RLS GUC.

Before dispatch the PRD needs to pin whether the shuffle lives in (a) the materialized view definition, (b) the match Lambda's `ORDER BY` clause, or (c) a new per-viewer seen tracker. Each choice has very different acceptance criteria. The spec sentence "DynamoDB or whichever existing phase-7 table tracks seen candidates per viewer" is a question, not a specification.

### MAJOR drift — F4.1 "add deactivated_at column" is likely already landed

F4.1 says: "If `chat_rooms.deactivated_at` column does not already exist (per phase-8 schema review), ADD it in a new migration in this story." A grep against `infrastructure/db/migrations/` finds no `deactivated_at` reference, BUT a Lambda named `infrastructure/src/functions/deactivate_chat_rooms/handler.py` exists, as does an integration test `test_blocks_chat_integration.py`. Either the column is named differently, or lives in a migration that doesn't spell it out verbatim, or the Lambda uses a different deactivation signal. Verify before coding — do not blindly add a duplicate column.

The broader F4.1 scope ("cascade correctness for `POST /v1/blocks`") should start with an audit of what phase-6-domain-lambdas already implemented. There's a strong chance some of the cascade behavior already exists and the story collapses to contract-lock integration tests + the delta.

### Naming / path drift

- **"phase 16" is not a real phase.** F4.1 says "Review the existing phase-16 `POST /v1/blocks/{userId}` handler". F4.2 says "Extend the phase-16 `POST /v1/friend-requests` handler". F5.3 same. The actual phase that shipped `blocks` / `friends` / `friend-requests` is **phase 6** (`implementationplan/phase-6-domain-lambdas.md`), with handlers at `infrastructure/src/functions/blocks/handler.py` and `infrastructure/src/functions/friends/handler.py`. Replace "phase-16" with "phase-6" everywhere in the PRD to prevent developer confusion.
- **Deck route is `/v1/match/deck`, not `/v1/deck`.** F1.3's AC says "call `/v1/deck` again" — the match handler registers `GET /v1/match/deck`. Update the AC strings.
- **Lambda path prefix is `infrastructure/src/functions/<name>/`, not `src/functions/<name>/`.** F1.5 says `src/functions/uploads/`. Minor but worth normalizing so the dispatched developer uses the right path.

### Dependency corrections

- **F4.3 is missing `depends_on: 15.F1.2`.** F4.3's `criteria_not_met` branch reads `recipient.inbound_profession_filter_enabled` and `recipient.inbound_profession_filter_values`, both created in F1.2's migration. Current `depends_on: [15.F4.1, 15.F4.2, 15.F5.3]` is incomplete. Add F1.2.
- **F4.3's dep on 15.F5.3 is probably unnecessary.** F4.3 is the frontend preflight; F5.3 is the mutation-side defense-in-depth. Each reads the same columns independently. The PRD note says "Depends on F5.3 to have landed the inbound-profession check in place" — but F4.3 does not call `POST /v1/friend-requests`; it checks the same conditions independently. Removing this dep lets F4.3 land in parallel with F5.3.
- **F2.1's `depends_on: [15.F1.7, 15.F2.2]` has a redundant F1.7.** F2.2 already depends on F1.7, so the chain is transitive. Cosmetic; keep if you prefer explicit.
- **F8.6's dep on 15.F1.6 is likely unnecessary.** The e2e test (`tests/integration/uploads_e2e_test.py`) exercises presign → PUT → PATCH → GET on `profile_image_keys`. It does NOT exercise CloudFront signed-URL reads (F1.6's deliverable). Drop F1.6 from F8.6's `depends_on` unless the test grows a signed-read sub-case.

### `education_levels` reference table — who owns it?

F5.1 AC says: "New reference table `education_levels(level TEXT PRIMARY KEY, ordinal INT NOT NULL)` created in F1.2 OR here (whichever lands first — if F1.2 does not create it, this story does)." F1.2's AC does NOT currently mention `education_levels`. In dispatch order (F1.2 → F5.1), F1.2 lands first and will own the table. Pin that explicitly in F1.2's AC and remove the "or here" escape hatch from F5.1 — keep ownership singular.

Also pin the seed source: F5.1 says "Seeded from the existing education-level JSON config" but doesn't name the file. Developer will waste a round trip hunting it.

### F5.1 reference tables unverified

F5.1 and F5.2 assume backend reference tables for: religions, sects, countries, districts, education levels, marital statuses, professional categories. F5.2 PATCH validation requires enum values match "the backend reference tables". These may exist from phase 2/6, or may live in frontend-only JSON. Before dispatch, verify every reference set has a backend source of truth; if any is frontend-only, F1.2 or F5.2 will need to add a migration to create it. Deck-view migration `0020_deck_view_add_marital_status_and_marriage_time.sql` suggests marital statuses are at least known to the DB layer.

### F1.4 integration test ownership

F1.4 AC: "Integration test: a Lambda inside the private VPC subnet can list each bucket. No NAT or public route used." Which Lambda? Candidate options: (a) reuse `_smoke` Lambda from phase 0; (b) reuse `hello` Lambda; (c) spin up a dedicated test Lambda. Pin the choice, otherwise the developer picks one and we discover later it was wrong.

### F2.1 Expo access token surface — already solved, but worth cross-referencing

If F2.1 ends up requiring any new Expo credential wiring, note that `push_fanout` already reads `knotify-prod-expo-push-credential` from Secrets Manager under `EXPO_AUTH_MODE=bearer`. New code should reuse this rather than introduce a second secret or IAM path.

### Non-issues / things the PRD got right

- All 19 stories are `backenddeveloper`, acceptance criteria non-empty, no `depends_on` cycles.
- F8 split (F8.1 schema → F8.2 PATCH → F8.6 e2e) is clean. Keys-not-URLs storage model is well-justified in spec §4.8.
- F1.4's two-bucket reshape (vs. the originally-planned single bucket) is well-motivated and the sex→bucket mapping being hard-coded in the Lambda is the right call for architectural impossibility of cross-sex writes.
- F7.1's `IMMUTABLE_PROFILE_FIELDS` enumeration is complete and the "echo value → 200 no-op, change value → 400" split is testable.
- F3.2 as a contract-lock-only story is a good hygiene check — phase 8 already supports limit+nextToken, this just locks the behavior so it doesn't regress.

### Summary — recommended path forward

Blocker-level items (fix PRD before dispatch):
1. F1.7 / F2.1 / F2.2 reshape against existing DynamoDB push notification architecture.
2. F1.3 pin the actual deck-shuffle / seen-reset mechanism against `deck_view`.
3. F4.1 audit `chat_rooms` current schema before writing an `ADD COLUMN` migration.

Correctness-level items (fix, but less risky):
4. Replace "phase-16" with "phase-6" everywhere.
5. Normalize deck route to `/v1/match/deck`.
6. Normalize Lambda path prefix to `infrastructure/src/functions/<name>/`.
7. Add missing dep F1.2 on F4.3; drop unnecessary dep F5.3 on F4.3 and F1.6 on F8.6.
8. Pin `education_levels` ownership in F1.2; name the seed source file.
9. Verify reference-table sources of truth for F5.1 / F5.2.
10. Pin test Lambda for F1.4's VPC endpoint test.

Everything else (F1.5, F1.6, F5.1 tiering, F5.2, F7.1, F8.1, F8.2, F8.6) looks implementable as written once the drift items above are resolved.

## 2026-11-28 10:15 brainstorm (re-run after PRD rewrite)

User answered all 11 concerns in `questions/questions.txt`. PRD edited to apply the answers. Re-running the drift check against the updated PRD:

- **Concern 1 (push notifications)** — RESOLVED. F1.7 deleted; F2.1 rewritten as a verify-and-gap-fill against the existing DynamoDB Notifications stream (no synchronous Expo call, no Postgres duplication); F2.2 rewritten to read from the existing DynamoDB Notifications table. The two new REST endpoints (`GET /v1/notifications`, `POST /v1/notifications/mark-all-read`) are the only genuinely-new piece and target DynamoDB.
- **Concern 2 (deck shuffle)** — RESOLVED. F1.3 pinned to Option (b): `ORDER BY md5(...)` on `(user_id, hour_bucket)` seed in the match Lambda's SQL against `deck_view`. Pagination uses the existing cursor model; cursor serializes `(hour_bucket, offset)`; advances to `(hour_bucket+1, 0)` on exhaustion. No seen-tracker table, no materialized-view change.
- **Concern 3 (block cascade audit)** — RESOLVED. F4.1 now has an explicit two-step structure: AUDIT (document what blocks/deactivate_chat_rooms Lambdas + migrations 0016/0017 already do) then GAP-FILL (contract-lock tests for existing behavior + any missing pieces). The `deactivated_at` column is NOT added unless the audit proves no deactivation mechanism exists — in which case the main agent is re-surfaced before any schema change.
- **Concern 4 (phase-16 → phase-6)** — RESOLVED by global replacement.
- **Concern 5 (`/v1/deck` → `/v1/match/deck`)** — RESOLVED in F1.3's AC.
- **Concern 6 (Lambda path prefix)** — RESOLVED. F1.5 now says `infrastructure/src/functions/uploads/`.
- **Concern 7 (F4.3 missing F1.2 dep)** — RESOLVED. F4.3's `depends_on` is now `[15.F1.2, 15.F4.1, 15.F4.2]`.
- **Concern 8 (unnecessary deps)** — RESOLVED. F4.3 dropped its F5.3 dep; F8.6 dropped its F1.6 dep.
- **Concern 9 (education_levels ownership)** — RESOLVED by concern 10's answer (Option B). F1.2 owns `EDUCATION_LEVEL_ORDINALS` as part of the `knotify_obs.reference_enums` Python module. F5.1 reads from it.
- **Concern 10 (reference tables)** — RESOLVED. User picked Option B (backend Python constants, no Postgres reference tables). F1.2 scope expanded to include the new Python module with seven frozenset constants + one ordinal dict, seeded from `knotify-frontend/src/config/options/{religion,islamicSubsect,kashmirDistricts,educationLevel,maritalStatus,professionalCategory}.json`. For countries, user pointed at `knotify-frontend/src/config/countries.ts` which exports an array of `{name, dialCode, iso2}`; `ALLOWED_COUNTRIES` is a frozenset of every `iso2` value (~193 entries). F5.2's validation now references all seven ALLOWED_* constants, including countries.
- **Concern 11 (F1.4 test Lambda)** — RESOLVED. F1.4's AC now pins the `_smoke` Lambda from phase 0 as the VPC-inside test caller.

### New topological order (post-rewrite)

Phase 15 now has **17 stories** (was 19; F1.7 deleted; two renumbered conceptually but ID values preserved):

- L0 (no deps): 15.F1.2, 15.F1.4, 15.F2.1, 15.F2.2, 15.F3.2, 15.F4.1, 15.F7.1
- L1: 15.F1.3 (F1.2), 15.F1.5 (F1.4), 15.F1.6 (F1.4), 15.F4.2 (F4.1), 15.F5.2 (F1.2), 15.F8.1 (F1.4)
- L2: 15.F5.1 (F1.2, F1.3), 15.F5.3 (F1.2, F4.2)
- L3: 15.F4.3 (F1.2, F4.1, F4.2), 15.F8.2 (F1.5, F8.1)
- L4: 15.F8.6 (F8.1, F8.2, F1.5)

All drift resolved. PRD is ready for Step 1 — tracking issue creation + dispatch.

