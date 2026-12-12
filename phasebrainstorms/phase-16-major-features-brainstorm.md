# Phase 16 brainstorm — Major features (Google sign-in, real photos with blur/avatar privacy, ID documents, email sender, news, reels)

## 2026-12-13 00:36 brainstorm

Reviewed `implementationplan/phase-16-major-features.md` (22 stories) against the
repo on `development` at `4ad3e91`: CI workflow, Cognito module, provider lock,
upload handler, and the live frontend contract.

### Verified OK
- Pillow 13.0.0 publishes a `cp314 manylinux_2_28_aarch64` wheel, so F2.2 can use python3.14 arm64 as planned.
- AWS provider is 6.49.0 and supports `user_pool_tier` (F1.4).
- The user pool's given_name/family_name/gender/birthdate attributes are optional, so mapping only email (F1.2) cannot make Google sign-up fail on a required attribute.
- Owner stored `knotify/dev/google-oauth` and `knotify/dev/youtube-api-key` on 2026-12-13 (not readable by us yet; F1.2 and F6.1 confirm the names).

### Findings

**B1 — Nothing reaches dev until the whole phase merges (blocking).**
`deploy.yml` applies to dev only on a push to `development` (`apply-dev`, line 220). PRs only plan. With one phase branch and one PR, none of these criteria can be checked inside the phase:
F1.3 manual Google runs, F1.4 fresh-token check, F2.2 signed-URL 403 test, F2.7 latency measurement, F2.8 contract test against dev, F7.1 integration test, F7.2 end-to-end test. Frontend phase 18 also needs these endpoints live on dev and would wait for all 22 stories.
Options: (a) one PR per group (F1, F2, F3, F5, F6, F7), each merged and applied to dev before the next group starts — recommended; (b) one PR, and all live checks move to a single post-merge verification at the end; (c) applying to dev from the phase branch by hand — rejected, the next push to `development` would undo it and state drifts.

**B2 — Backend F2 breaks the app people are using now (blocking).**
The current app (frontend #209, backend #240) uploads with a presigned PUT to `POST /v1/profile/photos` and saves keys through `PATCH /v1/profile/me` `profile_image_keys`. As written, F2.3 changes that endpoint to presigned POST + complete, and F2.4 makes PATCH ignore `profile_image_keys`. From the moment F2 deploys until frontend phase 18 ships, registration with photos would silently lose the photos.
Fix: new photo endpoints get new paths (e.g. `/v1/profile/gallery/*`); the old presign and the PATCH fields keep working until frontend 18.F2.4 is released; a final story in F7 removes them. Responses that drop `photo_url` (F2.7) only make old builds show the default picture — acceptable, but state it.

**B3 — F4.1 cannot finish this phase.**
It has `depends_on: []`, so the dispatch order makes it eligible straight away, and it needs a domain nobody owns yet. Since the phase is done only when every story is done, it would block phase 16 forever. Fix: move F4.1 to a later phase (or a feature), leaving the findings in the context summary.

**M1 — F1.4 may break access tokens.**
`modules/cognito/main.tf:151` says advanced security AUDIT "is the minimum required by the V2 PreTokenGeneration trigger". F1.4 plans to switch to Essentials and turn advanced security off. AWS now allows V2 on Essentials, but this has to be tried on dev with a fresh token before advanced security is switched off, and rolled back if the `custom:*` claims disappear. Add that as an explicit step. F1.4 is also a cost change the requirements did not ask for; it can be dropped.

**M2 — Request timeout for synchronous processing.**
HTTP API integrations time out at 30 seconds. F2.3 processes the photo inside the request. The app already shrinks photos to 1600 px (a few hundred KB), so the real cost is small, but the criterion should say: processing time measured on a 10 MB worst case must stay under 10 s, or the upload limit is lowered.

**M3 — No written API contract for the frontend.**
Frontend phase 18 builds against `display_photo`, the photo/settings endpoints, `/v1/news` and `/v1/reels`. Add to F2.8, F3.2, F5.2 and F6.2: request/response examples and error codes written to `docs/architecture/` (the place frontend agents read).

**M4 — Owner inputs still missing at dispatch time.**
F6.1 needs the ticked list in `questions/reels-channels.md`; F6.3 needs a first set of Instagram reel links. Both are late in the order, so they only need to exist before F6 starts.

**M5 — Assumptions to confirm early in their story (not blocking).**
- Cognito domain prefix `knotify-dev` may be taken (F1.2): if so, the owner updates two URIs in Google Cloud.
- `UUSH…` Shorts playlist confirmed only through the public feed, not through `playlistItems.list` (F6.1 has a fallback).
- Tokenless Instagram oEmbed was only tested with a fake link (400). Test with a real public reel first thing in F6.3.

**Minor**
- Story order is fine. With ties broken by PRD order, dispatch runs F1 → F2 → F3 → F5 → F6 → F7.
- F7.1 absorbing account-deletion S2 is outside the requirements but needed, because the new data must be deletable. Keep it.
- No scope taken from frontend phase 18 or later phases.

### Owner decisions (2026-12-13) — applied to the PRDs, not yet pushed
- **B1:** two deployment groups, each its own PR into `development`, merged and applied before the next starts. Group A = photos, ID documents, news, reels, close-out (F2 → F3 → F5 → F6 → F7), first. Group B = Google sign-in (F1), after. Live dev checks run right after each group's merge; failures fixed in a `fix/*` PR. Frontend phase 18 reordered to match (F2 → F3 → F5 → F6 → F1 → F7).
- **B2:** recommended fix. New photo endpoints under `/v1/profile/gallery`; legacy presigned PUT and PATCH `profile_image_keys` keep working (legacy keys imported through the WebP pipeline). New deferred story F7.3 removes them after frontend phase 18 ships.
- **B3:** F4.1 marked `deferred: true` (LATER, no domain).
- **M2:** processing budget 50 s. The 30 s HTTP API limit makes this asynchronous: `complete` returns 202, processing runs in the background (Lambda timeout 60 s), the app polls `GET /v1/profile/gallery/{id}`.
- **M3:** endpoint docs in `docs/architecture/api-phase-16.md`, written by the story that builds each endpoint.
- **M4:** all 100 researched channels approved; all imported as active.
- **M1, M5:** added as criteria (F1.4 staged switch with rollback; F6.3 starts with a real-reel oEmbed check).
- Deferred stories (F4.1, F7.3) do not block phase completion.

## 2026-12-13 00:50 brainstorm

Re-run against the revised PRD (group A then group B, legacy compatibility, async processing, deferred F4.1/F7.3, email sign-up kept next to Google).

### Fixed directly (mechanical gaps from the revision)
- Legacy `profile_image_keys` import could process up to 6 photos inside one PATCH and hit the 30 s limit: now runs through the asynchronous processor (F2.4).
- F7.2 needs dev, but dev only updates on merge: F7.2 writes the test; the full dev run happens right after group A's merge, result recorded in `context.md`.

### Process notes for execution (no PRD change)
- Group A PR merges without the `phase-16-complete` tag (tag it `phase-16-group-a` instead); `phase-16-complete` goes on group B's merge.
- Deferred stories (F4.1, F7.3) stay `done: false, deferred: true`; phase completion is judged on the 21 non-deferred stories. Their tracking issues stay open, labelled `later`.
- Frontend phase 18's photo, document, news and reels groups can start once group A is merged and verified; still strictly serial with backend group B (never two agents at once).

### Still open
- None blocking. External checks (Cognito domain prefix, UUSH via API, real-reel oEmbed) are criteria inside their stories.
