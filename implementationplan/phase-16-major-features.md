phase: 16
title: Major features — Google sign-in, real photos with blur/avatar privacy, ID documents, email sender, news, reels
last_updated: 2026-12-13 (16.F1.4 Plus -> Essentials DEFERRED (LATER) by owner until there are enough users; 16.F1.3 pre-sign-up trigger: Lambda cognito_pre_sign_up wired in lambda_config (in-place pool update), Google email_verified check, link to CONFIRMED native user, delete UNCONFIRMED, EMAIL_USES_GOOGLE, fail closed on the Google path and open on native sign-up, post-confirmation db_insert_failed alarm + federated guard, Google unlink on account deletion, group B; 16.F1.2 Google identity provider + Cognito domain + OAuth app client in modules/cognito behind enable_google_idp (dev true, prod false), mapping email/email_verified/username=sub only, secret knotify/<env>/google-oauth, docs/GOOGLE_SIGN_IN.md, 5 new tftests, group B; 16.F1.1 Cognito username resolved from the sub in every admin call: knotify_obs.resolve_cognito_username (ListUsers, sub validated as UUID), used by profile, cognito_user_state disable/delete and the gender backfill script, ListUsers IAM on the user pool ARN for aurora_writer and cognito_user_state, group B started on feat/phase-16-major-features-b; 16.F7.2 end-to-end privacy test written: gated live test test_photo_privacy_live.py (5 users, every toggle state x deck/profile/friends/bell/username surfaces against the F2.6 table, downloads every URL with a measured blur bound and a 403 check, repeats after unfriend/block/avatar activation, ends with the real account deletion), helpers + the live test's own walking code unit tested in CI, deleted-user finding: the photos and uploads Lambdas already refuse soft-deleted users, regression tests added, live run pending group A merge; 16.F7.1 account deletion covers every new file and row, delete_user_files Lambda removes every S3 version under <h>/ and Incoming/<h>/ in both photo buckets and the document bucket (both state-machine branches, retried, no DB and no Cognito needed), soft delete also removes user_photos and identity_documents rows and clears selfie_key, profile_image_keys and the privacy columns, daily orphan_photo_sweep (dry run by default, safety limit, alarms), S3 endpoint policy now allows the document bucket, shared s3_versions helper; 16.F6.3 hand-picked Instagram reels: scripts/add_reel.py (tokenless oEmbed check, add/remove/--file, no ttl), daily recheck also covers Instagram, oEmbed returns no title/author so they are owner-supplied, docs/REELS.md; 16.F6.2 GET /v1/reels in new reels_reader Lambda: seeded age-group order, channel spread, snapshot cursor, 5-minute cache, ttl + enabled-sources filtering (Terraform reels_enabled_sources), JWT route in dev + prod, shared seeded_feed module also used by news_reader, docs; 16.F6.1 YouTube Shorts ingestion: tables Reels + ReelChannels, reels_ingest Lambda (ingest every 3 h, daily recheck, daily discovery of candidates), scripts/manage_channels.py + run_reels_ingest.py, shared safe_fetch in src/shared, quota/errors/no-videos/channels-failing alarms, docs/REELS.md, wired in dev + prod; 16.F5.2 GET /v1/news in new news_reader Lambda: seeded age-group order, source spread, snapshot cursor, 5-minute cache, JWT route in dev + prod, docs; 16.F5.1 news table NewsArticles + hourly news_ingest Lambda with reviewed news_feeds.json, per-feed 24-hour alarms, SSRF-safe fetch, wired in dev + prod; 16.F3.2 identity-document endpoints on the uploads Lambda (presigned POST, complete with size + first-bytes check, status, every-version delete on replace) and the selfie gate behind require_identity_document (default false), routes wired in dev + prod, docs; 16.F3.1 document bucket + KMS key + uploads-writer-only access, identity_documents table (migration 0029), wired in dev and prod; 16.F2.8 display_photo on friends (FRIEND), profile by id (full FRIEND + gallery, request/deck PUBLIC) and profile/me (SELF + photo settings), photo_url/chosen_profile_avatar removed, one-off migrate_legacy_photos.py (dry-run default, --apply; run after group A merge), contract test over 7 endpoints x 32 toggle states, docs updated; 16.F2.7 display_photo on deck, search, bookmarks, blocks, username lookup, notifications (actor_display_photo, tier per actor in one batch), deck always joins live users, CloudFront signing env + secret read on match/bookmarks/blocks/notifications/friends/profile, resolver overhead 26 ms p95 for a 20-card deck with real RSA signing (mocked DB), live p95 check pending group A merge; 16.F2.6 single visibility resolver `knotify_obs/photo_visibility.py` + cached CloudFront signer shipped, 99 resolver tests incl. hand-written exhaustive table; 16.F2.5 per-friend photo access shipped: PUT/DELETE /v1/friends/{userId}/photo-access, photos_shared_by_me on GET /v1/friends, grants removed with the friendship on unfriend, block and account deletion; 16.F2.4 photo-settings endpoint + legacy profile_image_keys import via the async processor shipped (migration 0028); 16.F2.3 photo gallery endpoints + async processing shipped, live checks gated until group A merge; 16.F2.2 image layer, photo_variants and bucket hardening shipped; 16.F2.1 schema migration 0026 shipped; created 2026-12-11; 2026-12-12 Instagram + WebP rules; 2026-12-13 brainstorm decisions: deployment groups A then B, legacy compatibility, async processing 50 s, endpoint docs, channels approved, F4.1 deferred; not started)

context_summary: |
  Phase 16 is the backend counterpart to `knotify-frontend` phase 18. Source of
  requirements: `C:\Users\syede\Claude-Master\questions\Final-Large-Phase.txt`.
  Group numbers match across both PRDs (F1 here = F1 there):

    F1. Google sign-up and login (requirement 1)
    F2. Real photos: processing, blur, avatars, visibility rules (requirement 2)
    F3. Identity document upload (requirement 3)
    F4. Own email sender through SES (requirement 4) — BLOCKED on buying a domain
    F5. News: Kashmir + International (requirement 5)
    F6. Reels: YouTube Shorts + hand-picked Instagram reels; automatic Instagram later (requirement 5)
    F7. Account deletion coverage and end-to-end verification

  Absorbs `questions/image-upload-pipeline-prd.md` (all of it) and story S2 of
  `questions/account-deletion-data-wipe-prd.md`. The rest of that second PRD
  (allowlist wipe of old profile columns) stays a separate piece of work.

  **Execution order and deployment groups (owner decision 2026-12-13).** Two
  deployment groups, strictly serial. Each group is its own PR into
  `development` and is merged and applied to dev before the next group starts:
    - Group A — photos, ID documents, news, reels, close-out: F2 → F3 → F5 → F6 → F7.
    - Group B — Google sign-in: F1. F1.1 depends on F7.2, so it starts only
      after group A is merged.
  Criteria that need dev (manual runs, latency, signed-URL 403 checks,
  integration tests) are run right after the group's merge. A failure there is
  fixed in a `fix/*` PR before the next group starts.
  `deferred: true` stories (F4.1 email sender, F7.3 legacy photo endpoint
  removal) are LATER: they do not block phase completion.

  **Compatibility with the app in use today.** The released app uploads with a
  presigned PUT to `POST /v1/profile/photos` and saves keys through
  `PATCH /v1/profile/me` `profile_image_keys`. Both keep working until frontend
  phase 18 is released: the new photo endpoints live under
  `/v1/profile/gallery`, and legacy keys sent through PATCH are imported into
  `user_photos` by the same WebP pipeline. Old builds that read `photo_url` show
  the default picture once F2.7 lands; accepted. F7.3 removes the legacy paths.

  **Endpoint docs for the frontend.** Every new or changed endpoint is written up
  in `docs/architecture/api-phase-16.md` (request, response, error codes,
  examples) in the story that builds it. Frontend phase 18 builds against it.

  **Facts verified on 2026-12-11 (dev account, repo, live feeds, official docs).**
    - Dev DB is Supabase (`use_supabase = true`). Lambdas are python3.14 arm64,
      not VPC-attached. Next free migration number: 0026.
    - Cognito pool `knotify-dev-user-pool`: no identity provider, no domain,
      default email sender, feature plan PLUS (advanced security in AUDIT).
    - SES: sandbox, zero identities. Route 53: zero hosted zones.
    - Photo buckets hold 7 objects (2 test users). Versioning is ON, so a plain
      delete leaves the old version readable to anyone with bucket access.
    - `sign_photo_url` reads the signing key from Secrets Manager on EVERY call.

  **Three existing behaviours that would break this phase if ignored.**
    1. Cognito admin calls use `Username=user_id` (the sub):
       `profile/handler.py:797`, `cognito_user_state/handler.py:110,142`. For a
       Google user the Cognito username is `Google_<id>`, so these calls fail.
       Effect: `custom:profile_complete` is never written and the user is sent
       back to onboarding forever; account deletion also fails. Fixed in F1.1.
    2. `cognito_post_confirmation` copies given_name/family_name into
       `users.first_name/last_name`, which are write-once. A Google display name
       would therefore lock the user out of entering their real name on Page 6
       (400 immutable_field). Fixed in F1.2 (names are never mapped).
    3. `deck_view` refreshes every 15 minutes. Photo privacy read from it would
       show clear photos for up to 15 minutes after a user hides them. F2
       therefore reads every privacy field live from `users`.

  **Naming of the three toggles** (the requirement asked for proper names; all
  are stored positively so `false` is always the private state):

    | Requirement | Column                        | Default | Meaning when TRUE |
    |-------------|-------------------------------|---------|-------------------|
    | toggle 1    | users.public_photos_visible   | FALSE   | everyone sees clear photos |
    | toggle 2    | users.friends_photos_visible  | FALSE   | all friends see clear photos |
    | toggle 3    | users.avatar_active           | FALSE   | avatar replaces photos everywhere |
    | chat toggle | row in photo_access_grants    | no row  | one named friend sees clear photos |

  **Visibility rules (single source of truth, implemented once in F2.6).**
  Each surface has a fixed tier. The tier never depends on what the client sends.

    | Surface | Tier |
    |---------|------|
    | Deck, search, username lookup, bookmarks, blocked list | PUBLIC, even if the viewer is a friend |
    | Friend requests, either direction, and the profile opened from one | PUBLIC, never a gallery |
    | Friends list, message list, chat room header, friend profile | FRIEND |
    | Bell notifications | FRIEND if currently friends, otherwise PUBLIC |
    | Own profile | SELF: own clear photos always |

  Resolution for PUBLIC and FRIEND, first match wins:
    1. avatar_active AND chosen_profile_avatar set → `avatar`
    2. no ready photo                              → `default` (client shows Male1 / Female3)
    3. tier PUBLIC: clear if public_photos_visible, else blurred
    4. tier FRIEND: clear if public_photos_visible OR friends_photos_visible
                    OR a grant owner→viewer exists, else blurred
  `gallery` is returned only when tier = FRIEND and the result is a CLEAR photo.
  In every other case the key is absent from the response, not empty.

  **Why blurring is safe.** The blurred file is a separate image, made by
  shrinking the photo to 24 px before enlarging it, so the detail no longer
  exists in it. A non-entitled viewer only ever receives a signed URL for the
  blurred file. A CloudFront signature covers one exact path, so it cannot be
  edited into a URL for the clear file.

  **Known limit, to be stated honestly in the UI copy.** Hiding photos stops new
  access. A signed URL already issued stays valid for up to 1 hour, and nothing
  can recall a picture someone has already seen or captured.

  **Avatar vs photos (resolves a contradiction in the requirements).** The
  registration text says the two are exclusive; the gallery text describes a user
  who has both and switches. Both hold, at different times:
    - Registration: exclusive. Choosing an avatar deletes uploaded photos;
      uploading a photo clears the avatar.
    - After registration: an avatar user may add photos and flips between them
      with `avatar_active`.
  Invariant, enforced by a DB CHECK: `avatar_active` implies an avatar is chosen
  and both visibility toggles are FALSE. Activating the avatar also deletes all
  per-friend grants ("blurred for all friends").

  **Main profile picture folder.** As requested, the chosen picture also lives in
  a third folder, `MainProfilePic/`. The database (`user_photos.is_main`) decides
  which photo is the main one; the folder is a copy that follows it.

  **Image formats (requirement: all images compressed and WebP).** Every photo a
  user uploads, at registration or in profile edit, is shrunk on the phone, then
  turned by the server into compressed WebP files; the uploaded original is
  deleted. Only two uploads are kept in their original format, by design: the
  selfie (JPEG, never shown to anyone) and the identity document (PDF or JPEG,
  never shown to anyone). Avatars ship inside the app as WebP. Chat has no image
  messages today.

  **S3 layout (per-sex buckets, unchanged).** `<h>` = sha256(user_id):
    Incoming/<h>/<photo_id>.jpg                     raw upload, deleted after processing
    <h>/ProfileImages/<photo_id>/clear_{thumb,card,full}.webp
    <h>/ProfileImages/<photo_id>/blur_{thumb,card}.webp
    <h>/MainProfilePic/<photo_id>/…                  same five files, main photo only
    <h>/Selfie/<uuid>.jpg                           unchanged, never served

  **Non-goals.** OCR and face matching on documents (later phase, per the
  requirement). Sign in with Apple. Automated nudity/abuse moderation of photos
  (see Open decisions). Serving adverts. An admin UI. Automatic Instagram
  discovery (later phase, see F6.3).

  **External prerequisites the owner must provide.**
    | Needed for | Item |
    |---|---|
    | F1.2 | Google Cloud project, OAuth consent screen, Web client id + secret (stored 2026-12-13 as `knotify/<env>/google-oauth`) |
    | F4.1 | A domain the owner controls (deferred: no domain yet) |
    | F6.1 | YouTube Data API key (stored 2026-12-13); channel list — all 100 approved by the owner on 2026-12-13 |
    | F6.3 | Public Instagram reel links chosen by the owner (no Meta account needed) |
    Secrets go into Secrets Manager by hand. Never into tfvars or git.

  **Findings: email (requirement 4).**
    - The sender seen today is Cognito's built-in one. Its cap is 50 emails per
      AWS account per day, and AWS says it is below normal production volume. It
      is fine for development only.
    - Nothing needs to be hosted. "Our own email server" is SES with a verified
      domain. SES costs $0.10–0.16 per 1,000 emails with no idle cost, plus the
      domain (roughly $10–20 a year) and optionally Route 53 at $0.50 a month.
      10,000 sign-ups a month is under $2.
    - `knotify.com` is registered until 2028-07 and parked with a domain
      reseller. `knotify.app` is registered until 2027-07 at GoDaddy; check
      whether the owner already holds it.
    - Email sign-up stays available next to Google (owner decision 2026-12-13),
      and every email sign-up sends a verification code. Google sign-ups send
      none. The 50-a-day cap is enough for development; F4.1 must land before a
      public launch.

  **Findings: Cognito cost.** The pool is on the PLUS plan: $0.020 per monthly
  user with no free tier. Essentials has 10,000 free users a month, then $0.015,
  and still supports the custom access-token claims we use. F1.4 switches it.

  **Findings: news feeds, tested 2026-12-10.**
    - Kashmir, working and fresh: Greater Kashmir, Rising Kashmir, Kashmir Life,
      Kashmir Reader, Kashmir Images, The Kashmir Monitor, Free Press Kashmir,
      Kashmir Vision.
    - Kashmir, returned 403 to the test client: Kashmir Observer, Daily
      Excelsior, The Kashmiriyat, Brighter Kashmir, State Times. Retest from
      Lambda. Do not disguise the client to get past a block.
    - International, working and fresh: BBC, Al Jazeera, DW, Fox, CNBC, The
      Guardian, France 24, NPR, Sky News, New York Times, TRT World, CBS, ABC.
    - NOT available: CNN (feed still answers, but its newest item is from
      2023-09), Reuters (no public feed), X/Twitter (no RSS).

  **Findings: reels.**
    - YouTube: official API, free. Default quota is 10,000 units a day plus 100
      separate search calls. Reading a channel's playlist costs 1 unit.
    - YouTube forbids anything drawn over the player, allows only one autoplaying
      player, requires more than half of it on screen before autoplay, and API
      data must be refreshed or deleted within 30 days.
    - YouTube ADS: selling adverts on a screen showing YouTube content is
      restricted unless the screen has enough independent value of its own, and
      ads in or on the videos need written approval. Plan adverts for the NEWS
      tabs first; get approval before placing any on Reels.
    - Instagram has no public "reels by tag" feed. Hashtag search allows 30
      hashtags per 7 days and needs App Review. Since 2026-06 embedding a known
      public reel needs no token. Scraping breaks Meta's terms and is excluded.
    - Login: the app cannot sign users into YouTube or Instagram inside the
      player. Google blocks its login page in embedded web views. Ordinary public
      Shorts play without login. The app offers "Open in YouTube / Instagram".

  **Open decisions (defaults below apply unless the owner says otherwise).**
    1. DECIDED 2026-12-13: new users get both options, Google and email +
       password. Email sign-up stays fully visible.
    2. News refreshes hourly instead of every 6 hours. The cost difference is
       cents, and "fresh" is the stated goal. One Terraform variable.
    3. Users who register with photos never see toggle 3, as specified. To let
       them pick an avatar later, only the frontend gallery needs to change.
    4. Photos are not checked for nudity or abuse. Strongly recommended before a
       public launch (Amazon Rekognition, about $1 per 1,000 images).
    5. Publisher feeds may restrict commercial reuse. Check each publisher's
       terms before adverts run beside their headlines.
    6. ID documents: retention period after verification is undecided. F3 keeps
       them until account deletion.

stories:

  # ─── F1: GOOGLE SIGN-UP AND LOGIN ─────────────────────────────────────────

  - id: 16.F1.1
    title: Resolve the Cognito username from the sub in every admin call
    agent: backenddeveloper
    done: true
    tracking_issue: 241
    depends_on: [16.F7.2]
    acceptance_criteria:
      - New helper `resolve_cognito_username(user_pool_id, sub) -> str | None` in the `knotify_obs` layer, using `ListUsers` with `Filter='sub = "<sub>"'`. The sub is validated as a UUID before it enters the filter string.
      - `_write_cognito_profile_complete` in `profile/handler.py` uses it instead of `Username=user_id`.
      - Disable and delete in `cognito_user_state/handler.py` use it. A user that no longer exists is treated as already deleted (success).
      - `src/scripts/backfill_cognito_gender.py` uses it too.
      - IAM — `cognito-idp:ListUsers` on the user pool ARN only, added to the profile and cognito_user_state roles.
      - `grep -rn "Username=user_id" infrastructure/src --include=*.py` finds nothing outside tests.
      - Unit tests — native user, `Google_123` user, unknown sub, malformed sub.
    notes: "Shipped 2026-12-13 (group B, branch feat/phase-16-major-features-b). Must land first. Without it every Google user loops in onboarding. A lookup was chosen over a new column because these calls are rare and the value is always correct. BUILT: knotify_obs.resolve_cognito_username(user_pool_id, sub, *, client=None) in layer file _cognito_username.py: ListUsers Filter sub = \"<sub>\", Limit 1, returns the username or None; a sub that is not a canonical UUID (fullmatch) raises ValueError before any AWS call, so quotes, wildcards, newlines and injection strings never reach the filter. Call sites (the only three Username=user_id sites; no other spelling exists): profile _write_cognito_profile_complete (best effort, unknown or malformed sub logs a warning, PATCH still 200), cognito_user_state _disable_user and _delete_user (no Cognito user for the sub = already deleted = success; malformed sub raises so the Step Functions step fails loudly), scripts/backfill_cognito_gender.py (unknown or malformed counts as failed). Checked and safe: no other Lambda or state-machine definition calls a Cognito admin API; probe_phase8.py and deletion_e2e_test.py pass the e-mail as username for native test users and are outside the Lambdas. IAM: cognito-idp:ListUsers added to the existing user-pool-ARN-only statements of roles aurora_writer (profile; shared role, same pool ARN) and cognito_user_state; tftests decode the statements and assert action + exact ARN (fail when the action is removed). modules/cognito_user_state gained a layers variable, dev and prod pass the observability layer (the Lambda previously had no layer). CALL FREQUENCY, no cache added: profile completion once per user, account deletion twice per account (disable + delete), backfill once per user in a one-off run; ListUsers has a low request-rate quota, so never put it on a per-request path. TESTS RUN: observability layer 218 (21 new), cognito_user_state 26, profile 228, scripts 52, terraform iam_roles 122, cognito_user_state 3, fmt -check, validate dev + prod. NOT RUN: any real AWS call (the filter syntax, a Google_* lookup and ListUsers through the VPC cognito-idp endpoint are verified against mocks only; first live check is the F1.3 manual Google run)."

  - id: 16.F1.2
    title: Google identity provider, Cognito domain and OAuth app client
    agent: backenddeveloper
    done: true
    tracking_issue: 242
    depends_on: [16.F1.1]
    acceptance_criteria:
      - `modules/cognito` gains `aws_cognito_user_pool_domain` (prefix domain `knotify-<env>`, variable) and `aws_cognito_identity_provider` for Google, scopes `openid email profile`.
      - Attribute mapping contains ONLY `email`, `email_verified` and `username = sub`. It must not contain given_name, family_name, gender, birthdate or picture. A Terraform test asserts this exact set.
      - Reason for the line above, recorded as a code comment — names are write-once in `users`, and Cognito rewrites mapped attributes at every login, which would overwrite the `gender` attribute our RLS claim is built from.
      - The app client gains `supported_identity_providers = ["COGNITO", "Google"]`, authorization-code flow, scopes `openid email profile aws.cognito.signin.user.admin`, callback `knotify://callback/`, logout `knotify://signout/`. It stays a public client (PKCE, no secret). Existing SRP login keeps working.
      - Google client id and secret are read from Secrets Manager secret `knotify/<env>/google-oauth`. The docs note that the provider resource also stores them in Terraform state.
      - Everything is guarded by `enable_google_idp` (dev true, prod false until prod exists).
      - `docs/GOOGLE_SIGN_IN.md` lists the exact Google Console steps, including the redirect URI `https://<domain>/oauth2/idpresponse`.
      - Terraform outputs expose the Cognito domain for the frontend config.
      - `terraform plan` shows the user pool updated in place, NOT replaced.
    notes: "Shipped 2026-12-13 (group B). BUILT: modules/cognito/google_idp.tf (secret data source, aws_cognito_user_pool_domain, aws_cognito_identity_provider Google, all count-guarded by enable_google_idp), app client OAuth arguments in app_clients.tf (null when the flag is off), variables enable_google_idp and cognito_domain_prefix, output cognito_domain (also exported from the dev and prod environments), dev enable_google_idp=true, prod false. The user pool resource is untouched (no pool diff; schema is ignore_changes); every changed client argument is updatable in place. No prevent_destroy added (the destroy workflow would fail; no other resource uses it). Expected dev plan: create domain, identity provider; update app client in place; no replacements. TESTS: terraform test modules/cognito 21 pass, fmt -check, validate dev and prod. NOT RUN: real plan/apply (CI Plan (dev) and the post-merge dev checks). Original note: Blocked until the owner supplies the Google OAuth client. Google's consent screen will show the amazoncognito.com domain until a custom domain is added. If the prefix `knotify-dev` is taken, tell the owner the new redirect URI to enter in Google Cloud."

  - id: 16.F1.3
    title: Pre-sign-up trigger — safe account linking
    agent: backenddeveloper
    done: true
    tracking_issue: 243
    depends_on: [16.F1.2]
    acceptance_criteria:
      - New Lambda `cognito_pre_sign_up` wired as the pool's `pre_sign_up` trigger.
      - `PreSignUp_ExternalProvider` — reject when Google's `email_verified` is not true.
      - Google sign-up, and a CONFIRMED native user has the same email → `AdminLinkProviderForUser` (`ProviderAttributeName = Cognito_Subject`). The person keeps their existing sub, profile, friends and chats.
      - Google sign-up, and only an UNCONFIRMED native user has the email → delete that unconfirmed user, then continue. Never link to it. Otherwise someone could register a victim's email in advance and keep password access after the victim signs in with Google.
      - Native sign-up with an email that already belongs to a Google user → reject with the message code `EMAIL_USES_GOOGLE`.
      - Email comparison is case-insensitive.
      - First login after linking is known to fail once with "Already found an entry for username". The frontend retries once (18.F1.1). The exact error text is recorded in the handler docstring from a real run.
      - `cognito_post_confirmation` — a new CloudWatch alarm on `db_insert_failed`. Today a failed insert is only logged, which leaves a login with no profile.
      - `cognito_post_confirmation` ignores given_name/family_name/gender when the username is federated, as a second guard.
      - Unit tests for every branch. One manual dev run for each of — new Google user, Google user with an existing email account, existing email user still logging in with a password.
      - Account deletion works for a Google account, including when the Cognito user is already gone, and the same Google account can sign up again afterwards (moved here from F7.1).
    notes: "Shipped 2026-12-13 (group B). BUILT: Lambda cognito_pre_sign_up (outside VPC, 5 s, no env vars: pool id comes from the event, which avoids the pool<->Lambda cycle), role cognito_pre_sign_up with ListUsers + AdminLinkProviderForUser + AdminDeleteUser on the exact pool ARN, lambda_config.pre_sign_up + invoke permission scoped to the pool, Errors alarm. Rules in handler docstring and docs/GOOGLE_SIGN_IN.md. FAIL POLICY (owner constraint: nothing may break native users): Google/linking path FAILS CLOSED (SIGN_UP_UNAVAILABLE); native PreSignUp_SignUp FAILS OPEN (lookup error logged, sign-up allowed; only the EMAIL_USES_GOOGLE duplicate check is lost, e-mail still needs a code). Event: AdminCreateUser returned untouched; unknown trigger source rejected. Linking returns the event normally so Cognito itself fails the first sign-in (frontend 18.F1.1 matches that text); the exact text is a PLACEHOLDER in the docstring until the first real run. Case-insensitivity: lower-cased filter + docs say ListUsers is case-insensitive except username/status + client-side recheck; live run uses a mixed-case address. cognito_post_confirmation: new module log_event_alarm (metric filter on message db_insert_failed + alarm) wired in dev and prod; given_name/family_name/gender ignored when userName starts with Google_. Account deletion: cognito_user_state delete unlinks Google (AdminDisableProviderForUser, role gained that one action) and deletes the leftover Google_<id> profile before deleting a linked native user, because the AWS docs do not say what AdminDeleteUser does to the link. Pool plan: AWS provider lambda_config.pre_sign_up is not ForceNew (checked in user_pool.go: only alias_attributes, username_attributes, username_configuration.case_sensitive are), so in-place update. TESTS: cognito_pre_sign_up 68, cognito_user_state 33, cognito_post_confirmation 40 (incl. real Postgres), terraform tests cognito 23, iam_roles 124, cognito_pre_sign_up 2, log_event_alarm 2, cognito_user_state 3, fmt -check, validate dev + prod. NOT RUN: any real AWS call; the three manual dev runs, the first-login error text and the Google deletion + re-sign-up check are post-merge blockers in context.md."

  - id: 16.F1.4
    title: Move the user pool from the Plus plan to Essentials
    agent: backenddeveloper
    done: false
    tracking_issue: 244
    deferred: true  # LATER (owner decision 2026-12-13): revisit when there is a sufficient number of monthly active users for the Plus -> Essentials saving to matter (likely near prod launch). Negligible saving at dev scale, and it is the only group B story that risks existing users' tokens. Keep the two-step apply-and-verify procedure below. Does not block phase completion.
    depends_on: [16.F1.3]
    acceptance_criteria:
      - `user_pool_tier = "ESSENTIALS"` and the advanced-security add-on is removed or OFF, for dev. Prod variable is set the same way.
      - `modules/cognito/main.tf:151` says advanced security AUDIT is the minimum for the V2 pre-token trigger. So: first switch the plan to Essentials with advanced security still AUDIT, apply, and confirm a fresh access token carries `custom:profile_complete` and `custom:user_sex`. Only then switch advanced security off and check again. If the claims disappear at either step, roll back and keep the earlier setting.
      - The code comment at line 151 is corrected to what was found.
      - `architecture.md` records that compromised-credential detection was given up and how to turn it back on.
    notes: "Saves $0.02 per monthly user. Small and independent; can be dropped if the owner wants Plus."

  # ─── F2: REAL PHOTOS, BLUR AND AVATARS ────────────────────────────────────

  - id: 16.F2.1
    title: Schema — user_photos, photo_access_grants and privacy columns
    agent: backenddeveloper
    done: true
    tracking_issue: 245
    depends_on: []
    acceptance_criteria:
      - Migration 0026 plus rollback. `db-schema.json` updated.
      - Table `user_photos` — `photo_id UUID PK`, `user_id UUID` (FK, ON DELETE CASCADE), `status TEXT` in (`pending`,`ready`), `is_main BOOLEAN DEFAULT false`, `created_at`. Partial unique index on `(user_id) WHERE is_main`. CHECK that a main photo is `ready`.
      - Table `photo_access_grants` — `owner_id`, `viewer_id` (both FK, cascade), `created_at`, PK `(owner_id, viewer_id)`, CHECK owner ≠ viewer, index on `viewer_id`.
      - `users` gains `public_photos_visible`, `friends_photos_visible`, `avatar_active`, each `BOOLEAN NOT NULL DEFAULT false`. The existing `chosen_profile_avatar` column stores the avatar key.
      - CHECK `NOT avatar_active OR (chosen_profile_avatar IS NOT NULL AND NOT public_photos_visible AND NOT friends_photos_visible)`.
      - Pre-existing `chosen_profile_avatar` values that are not valid keys are set to NULL in the migration.
      - `soft_delete_aurora` sets `avatar_active = false` in the same UPDATE that nulls `chosen_profile_avatar`; without this the CHECK would make account deletion fail. A test covers deleting an avatar user.
      - Grants follow migrations 0019/0020 — `app_user` gets the rights it needs; PostgREST roles get none.
      - `reference_enums.py` gains `ALLOWED_AVATAR_KEYS_MALE` = male1…male17 and `ALLOWED_AVATAR_KEYS_FEMALE` = female1…female12, matching frontend story 18.F2.1.
    notes: "`photo_url` and `profile_image_keys` stay in place, unused after F2.8, and are dropped in a later cleanup."

  - id: 16.F2.2
    title: Image layer and photo-bucket hardening
    agent: backenddeveloper
    done: true
    tracking_issue: 246
    depends_on: [16.F2.1]
    acceptance_criteria:
      - New Lambda layer with a pinned Pillow build for python3.14 arm64, built by a script like `layers/db/build.sh`. If no such wheel exists, fall back to a supported runtime for this one function and record it.
      - Pure module `photo_variants.py` turns bytes into the five WebP files — clear thumb 200 px, card 800 px, full 1440 px; blur thumb 200 px, card 800 px. Longest side, never enlarged, quality about 80.
      - The blur is made by shrinking to 24 px on the longest side, enlarging and smoothing. It is never a light blur of the full-size image.
      - EXIF orientation is applied, then ALL metadata is removed. A test feeds a JPEG with GPS data and asserts no metadata in any output.
      - Non-images, truncated files and images above 40 megapixels are rejected before full decode.
      - Size budget, checked by tests on sample photos — thumb at most 25 KB, card at most 120 KB, full at most 300 KB. If a file is over budget, quality is lowered step by step, never below 60.
      - Both photo buckets — `Incoming/` objects expire after 1 day (it is a top-level prefix because S3 lifecycle rules cannot match a middle path segment); noncurrent versions expire after 1 day; the 30-day STANDARD_IA transition is removed (small, frequently read files cost more there).
      - The CloudFront bucket policy allows only `*/ProfileImages/*` and `*/MainProfilePic/*`. A test asserts that a signed URL for a `Selfie/` key returns 403.
    notes: "Versioning made deletes non-final. The noncurrent rule is what makes 'removed from S3' true within a day."

  - id: 16.F2.3
    title: Photo endpoints — presign, complete, list, delete, set main
    agent: backenddeveloper
    done: true
    tracking_issue: 247
    depends_on: [16.F2.2]
    acceptance_criteria:
      - `POST /v1/profile/gallery` creates a `pending` row and returns a presigned POST limited to `image/jpeg` and 10 MB by a signed `content-length-range` (the current presigned PUT cannot enforce size). Target `Incoming/<h>/<photo_id>.jpg`.
      - `POST /v1/profile/gallery/{photoId}/complete` returns 202 at once with `{ status: "processing" }` and starts processing in the background (asynchronous Lambda invoke). The API cannot wait: HTTP API requests are cut off after 30 s.
      - Processing — read, make variants, write them, delete the original, mark `ready`. Bad image → status `failed` with `invalid_image`, and its objects are removed.
      - `GET /v1/profile/gallery/{photoId}` returns `{ status: pending|processing|ready|failed, error?, photo? }`; `photo` (with clear URLs) only when `ready`. The app polls this.
      - `complete` is idempotent: repeating it while processing or after ready changes nothing.
      - The first `ready` photo becomes main automatically.
      - `GET /v1/profile/gallery` lists own photos, main first, then by `created_at`.
      - `DELETE /v1/profile/gallery/{photoId}` removes the row and every object. If it was main, the oldest remaining photo becomes main. `DELETE /v1/profile/gallery` removes all.
      - `PUT /v1/profile/gallery/{photoId}/main` copies the five files to `MainProfilePic/<photo_id>/`, then switches `is_main` in one transaction, then deletes the previous folder. Failure at any step leaves the old main photo working.
      - At most 6 photos, enforced on the server under a lock on the `users` row, counting `pending` rows younger than 1 hour. Older pending rows are cleaned up. The 7th returns 409 `photo_limit_reached`.
      - A photo id belonging to someone else returns 404.
      - Presigning a photo does not touch the avatar. Completing one during registration (`profile_complete_verified = false`) clears `chosen_profile_avatar` and `avatar_active`.
      - Processing budget 50 s (owner decision 2026-12-13): processor Lambda timeout 60 s, memory sized so a measured 10 MB worst case finishes well inside 50 s. A photo still `processing` after 60 s is marked `failed` with `processing_timeout` by the next status read. Alarm on errors and timeouts.
      - The legacy `POST /v1/profile/photos` presigned PUT keeps working unchanged until F7.3.
      - Rule — apart from `Incoming/` (deleted within 1 day) and `Selfie/`, only `.webp` files exist in the photo buckets. Every stored object has `Content-Type: image/webp` and a long cache header. A test lists a test user's folder after upload and set-main and fails on any other file type.
      - Tests — two parallel uploads at 5 photos give exactly one success; set-main interrupted between copy and commit; delete of the main photo.
    notes: "Asynchronous because of the 50 s processing budget and the 30 s API limit. New paths so the released app keeps working. The old selfie presign stays as it is. The same endpoints serve registration and profile edit, so both produce WebP."

  - id: 16.F2.4
    title: Photo privacy settings endpoint
    agent: backenddeveloper
    done: true
    tracking_issue: 248
    depends_on: [16.F2.3]
    acceptance_criteria:
      - `GET` and `PATCH /v1/profile/photo-settings` with `{ public_photos_visible, friends_photos_visible, avatar_key, avatar_active }`. All fields optional on PATCH, at least one required. The response is always the full resulting state.
      - `avatar_key` must be in the allowed set for the caller's stored sex. No sex stored yet → 400 `sex_not_configured`.
      - `avatar_active → true` requires an avatar, sets both visibility fields to false and deletes all the owner's grants, in one transaction.
      - Setting either visibility field to true while the avatar is active → 409 `avatar_active`.
      - During registration, setting `avatar_key` also activates it and deletes all uploaded photos. The DB commit comes first, then the S3 deletion; leftover objects are cleaned by F7.1.
      - `PATCH /v1/profile/me` no longer accepts `chosen_profile_avatar` or `photo_url` (ignored, not rejected).
      - Legacy compatibility until F7.3 — when `PATCH /v1/profile/me` receives `profile_image_keys` (released app), each key is validated as today and run through the F2.2 pipeline into `user_photos` (WebP variants and blur; the first becomes main), and the JPEG originals are deleted. Repeating the same keys changes nothing. The import runs in the background through the same asynchronous processor (6 photos could exceed the 30 s request limit); PATCH itself returns at once.
      - Table-driven tests cover every transition, including turning the avatar off with and without photos.
    notes: "Shipped in the knotify-photos Lambda (settings rules in photo_settings.py, one transaction under the users-row lock). Legacy import: migration 0028 adds user_photos.legacy_key (unique per user) so repeated keys are skipped after the JPEG is deleted; the profile Lambda inserts the processing rows and invokes knotify-photos asynchronously (process_photo with source_key, prefer_main for the first key). Live check after the group A merge: PATCH /v1/profile/me with 3 uploaded legacy keys, then GET /v1/profile/gallery."

  - id: 16.F2.5
    title: Per-friend photo access
    agent: backenddeveloper
    done: true
    tracking_issue: 249
    depends_on: [16.F2.4]
    acceptance_criteria:
      - `PUT` and `DELETE /v1/friends/{userId}/photo-access` create or remove the caller's grant for that friend. Both idempotent. Not friends → 404.
      - PUT while the caller's avatar is active → 409 `avatar_active`.
      - `GET /v1/friends` rows gain `photos_shared_by_me` (boolean).
      - Unfriending, blocking and account deletion remove grants in both directions, in the same transaction as the friendship row. Becoming friends again starts with no grant.
      - Tests — a grant to friend A changes nothing for friend B; regranting after unfriend/refriend is required.
    notes: "A grant only ever adds access. With 'visible to all friends' on, one friend cannot be singled out for blurring. The requirement did not ask for that."

  - id: 16.F2.6
    title: One visibility resolver and a cached URL signer
    agent: backenddeveloper
    done: true
    tracking_issue: 250
    depends_on: [16.F2.5]
    acceptance_criteria:
      - New module `knotify_obs/photo_visibility.py` with a pure function implementing the tables in this PRD's context_summary. No other file may decide whether a photo is clear.
      - Output contract `display_photo` —
          `{ "kind": "avatar", "avatar_key": "male3" }`
          `{ "kind": "photo", "photo_id": "…", "blurred": true, "urls": { "thumb": "…", "card": "…" }, "expires_at": "…" }` (`full` is added only when clear)
          `{ "kind": "default" }`
        plus a top-level `gallery: [photo, …]` only when allowed.
      - Unknown tier, missing data or any exception resolves to `default`. Never to a clear photo.
      - Main-photo URLs point at `MainProfilePic/`; gallery URLs at `ProfileImages/`.
      - A shared SQL fragment loads the needed fields live from `users` + `user_photos` + `photo_access_grants`. It never reads them from `deck_view`.
      - `sign_photo_url` caches the parsed private key per cold start. A 20-card deck makes at most 1 Secrets Manager call per key. Signing time for 20 cards is measured and recorded.
      - Exhaustive test over public × friends × grant × avatar × has-photo × tier, compared with a literal table written by hand in the test, not with a copy of the logic.
    notes: "This is the story to review most carefully."

  - id: 16.F2.7
    title: Apply the resolver to every public-tier surface
    agent: backenddeveloper
    done: true
    tracking_issue: 251
    depends_on: [16.F2.6]
    acceptance_criteria:
      - `display_photo` is returned by `GET /v1/match/deck`, `POST /v1/match/search`, `GET /v1/bookmarks`, `GET /v1/blocks` and `GET /v1/profiles?username=`.
      - `GET /v1/notifications` returns `actor_display_photo`, choosing the tier per actor in one batch query.
      - The deck query always joins the live `users` row, not only when filters are set. Paging and ordering are unchanged (existing shuffle tests pass).
      - `photo_url`, `chosen_profile_avatar` and raw S3 keys are no longer in these responses.
      - Test — hide photos, then request the deck WITHOUT refreshing `deck_view`; the card is blurred.
      - Deck p95 latency measured before and after; more than 150 ms added must be explained.
    notes: "Requires the CloudFront signing variables and secret access on the match, bookmarks, blocks, notifications, friends and profile Lambdas. Shipped 2026-12-13: env via local.photo_signing_env, GetSecretValue via iam_roles display_photo_cf_signing_keys (aurora_writer is shared with soft-delete and hard-purge Lambdas, so they get the same read access). Local resolver overhead for a 20-card deck (mocked DB, real RSA signing, warm key): median 24 ms, p95 26 ms; mocked signing 0.3 ms; first call 63 ms (key parse) plus one Secrets Manager call per key; plus one extra DB round trip. Under the 150 ms limit. The live p95 before/after check runs after the group A merge (see context.md Active blockers)."

  - id: 16.F2.8
    title: Apply the resolver to friends and profile views
    agent: backenddeveloper
    done: true
    tracking_issue: 252
    depends_on: [16.F2.7]
    acceptance_criteria:
      - `GET /v1/friends` returns `display_photo` at FRIEND tier.
      - `GET /v1/profiles/{userId}` — view `full` uses FRIEND tier and may include `gallery`; views `request` and `deck` use PUBLIC tier and never include `gallery`.
      - `GET /v1/profile/me` returns own `display_photo` at SELF tier and the settings from F2.4. Own photos are always clear to their owner.
      - Two existing test users' old JPEG uploads are run through the same processing (WebP variants and blur) by a one-off script, and the old JPEG files and their versions are deleted. Alternatively they are removed, with the owner's approval. Selfies are left as they are.
      - A contract test scans every endpoint's JSON for `ProfileImages/`, `Incoming/`, `Selfie/` or `clear_` strings when the viewer is not entitled, and fails if one appears.
      - `docs/architecture/api-phase-16.md` documents the gallery, photo-settings and photo-access endpoints and the `display_photo` / `gallery` shapes, with an example for each visibility case.
    notes: "Shipped 2026-12-13. GET /v1/profile/me also returns public_photos_visible, friends_photos_visible, avatar_key (the avatar column), avatar_active; photo_url and chosen_profile_avatar are no longer returned by friends, profile by id or profile/me. Legacy migration: infrastructure/src/scripts/migrate_legacy_photos.py, --step import (reuses legacy_photo_import; dry run unless --apply) then --step purge (deletes every version and delete marker of each legacy JPEG whose row is ready, because the processor's own delete leaves a noncurrent version on a versioned bucket). It needs the deployed processor, so it is NOT run yet: post-merge step in context.md Active blockers. Selfies untouched. Contract test: infrastructure/src/tests/contract/test_photo_privacy_contract.py (friends, 3 profile views, username, bookmarks, blocks; deck/search and notifications are scanned in their own F2.7 tests)."

  # ─── F3: IDENTITY DOCUMENTS ───────────────────────────────────────────────

  - id: 16.F3.1
    title: Dedicated document bucket and table
    agent: backenddeveloper
    done: true
    tracking_issue: 253
    depends_on: [16.F2.8]
    acceptance_criteria:
      - Bucket `knotify-profile-validation-documents-<env>-<suffix>` (S3 names must be lower case). One bucket for both sexes.
      - Key `<h>/Document/<document_id>.<pdf|jpg>`. One folder per user, matching the photo buckets.
      - Encrypted with its own KMS key ($1 a month). All public access blocked, HTTPS only, NOT connected to CloudFront. Versioning on, noncurrent versions expire after 1 day. Uploads land in `Incoming/<h>/` and are moved to the final key on completion; `Incoming/` expires after 1 day.
      - Migration — table `identity_documents` (`document_id`, `user_id` FK cascade, `s3_key`, `content_type`, `size_bytes`, `status` in `pending`/`uploaded`, `uploaded_at`).
      - Only the uploads Lambda may write to the bucket. No API role can read document contents except the bytes needed for the check in F3.2.
      - A Terraform test asserts the public-access block, the KMS key and that no CloudFront statement exists.
    notes: "Shipped 2026-12-13. Module infrastructure/modules/identity_documents (own KMS key, Deny-only bucket policy that leaves object read/write to role knotify-<env>-uploads-writer, no CloudFront), uploads_writer gets scoped S3 + KMS access via iam_roles, env DOCUMENT_BUCKET_NAME on the uploads Lambda, migration 0029 identity_documents. Migration not run locally (no Postgres); live bucket checks queued in context.md Active blockers. These are the most sensitive files in the system. Keep them apart from photos. Kept in their original format on purpose (not WebP): OCR in a later phase needs full detail."

  - id: 16.F3.2
    title: Document upload endpoints and the selfie gate
    agent: backenddeveloper
    done: true
    tracking_issue: 254
    depends_on: [16.F3.1]
    acceptance_criteria:
      - `POST /v1/profile/identity-document` returns a presigned POST for `application/pdf` or `image/jpeg`, 1 KB to 10 MB.
      - `POST /v1/profile/identity-document/{id}/complete` checks size and the first bytes of the file against the declared type, moves it to its final key, marks it `uploaded` and deletes any earlier document of that user. Mismatch → 422 `invalid_document`.
      - `GET /v1/profile/identity-document` returns only `{ status }`. No endpoint returns a URL or key.
      - `POST /v1/profile/selfie` returns 409 `document_required` when no uploaded document exists. Controlled by `require_identity_document` (default false; switched on once frontend 18.F3.1 is released, so older builds are not stranded).
      - Object keys and file names are never logged.
      - Tests — renamed .exe as PDF is rejected; replacing a document removes the old one; another user's id returns 404.
      - The identity-document endpoints are added to `docs/architecture/api-phase-16.md`.
    notes: "Shipped 2026-12-13, in the uploads Lambda (module identity_documents.py + routes in handler.py; no new Lambda or permission, /v1/profile* already covered). Request body is { contentType, sizeBytes } because identity_documents.size_bytes is NOT NULL; complete compares the real size with it, reads the first 5 bytes (PDF %PDF-, JPEG ff d8 ff), 422 invalid_document deletes file + row. GET returns { status: none|pending|uploaded } only. Selfie gate: env REQUIRE_IDENTITY_DOCUMENT from Terraform variable require_identity_document (default false, in dev + prod variables.tf), read once per cold start; flip it in tfvars after frontend 18.F3.1 ships. DELETE POLICY: replacing a document deletes EVERY version and delete marker of the old key (list_object_versions + delete_objects with VersionId) and of the Incoming copy, so no noncurrent version stays readable; the 1-day noncurrent expiry is only a safety net. Needs s3:ListBucketVersions + s3:DeleteObjectVersion, added to uploads-writer-identity-documents. Old-document deletion runs inside the DB transaction (failure rolls back, client retries); Incoming cleanup is after commit, best effort, logged. Keys and file names are never logged. KMS: the Lambda never calls KMS itself (S3 does, with the caller's grant), so no KMS endpoint is needed; in dev the Lambda is outside the VPC. In prod (VPC) the S3 gateway endpoint policy only allows the photo and tfstate buckets, so the document bucket is blocked there; NOT changed (networking), see Active blockers. Real-Postgres tests written but not run (no Docker); ledger variant ran. OCR and face matching will read identity_documents and users.selfie_key in a later phase."

  # ─── F5: NEWS ─────────────────────────────────────────────────────────────

  - id: 16.F5.1
    title: News table and hourly feed ingestion
    agent: backenddeveloper
    done: true
    tracking_issue: 255
    depends_on: [16.F3.2]
    acceptance_criteria:
      - DynamoDB table `NewsArticles`, on-demand. PK `category` (`kashmir` | `international`), SK `<published_at>#<hash of url>`, TTL 7 days.
      - Lambda `news_ingest`, started by EventBridge on `news_refresh_rate` (default 1 hour). Not VPC-attached, because it needs internet access and no database.
      - Feeds live in a reviewed file `news_feeds.json` (`name`, `url`, `category`, `enabled`), seeded with the working feeds from this PRD. Sources that returned 403 are included but disabled until they work from Lambda with an honest User-Agent.
      - Takes the 10 newest items of each feed. Stores title, plain-text snippet (max 200 characters), source name, article URL, image URL, published time. Never the full article.
      - Image order — feed media tag, enclosure, first image in the description, then the article page's `og:image` (fetched once per new article). About half the Kashmir feeds carry no image.
      - Safety — https only, private and link-local addresses refused including after redirects, 5 s timeout, 2 MB limit, XML parser with external entities disabled, HTML removed from all text.
      - Future dates are clamped to now. Items older than 7 days are skipped. The same URL is stored once.
      - One broken feed never stops the others. A metric per feed, and an alarm when a feed yields nothing for 24 hours. CNN's silent death since 2023 is the reason.
      - Tests use saved feed files, including malformed XML, missing dates and missing images.
    notes: "Shipped 2026-12-13. Lambda infrastructure/src/functions/news_ingest (feed_parser, safe_fetch, article_store, ingest, handler) + reviewed news_feeds.json (21 enabled, 5 disabled); module modules/news_ingest (Lambda 300 s/256 MB outside the VPC, EventBridge rate(var.news_refresh_rate), default 1 hour, errors alarm, one 24-hour 'yields nothing' alarm per ENABLED feed built from news_feeds.json); table NewsArticles in modules/dynamodb (PK category, SK sort_key, TTL on ttl); role news_ingest in iam_roles (Query + PutItem on the exact table ARN, no VPC); wired in dev + prod; no Postgres change (no migration, db-schema.json untouched). Table attributes for F5.2: category, sort_key, id, title, snippet, source, url, image_url (absent if none), published_at (YYYY-MM-DDTHH:MM:SSZ), ttl; ttl = published + 7 days. Dedupe: before writing, the run queries the category's last 7 days of sort keys and skips known URL hashes (also across feeds in one run), so a feed that edits a date never creates a duplicate; sort_key is built from the published time as the AC says. Missing date = now. XML: stdlib parser, any `<!ENTITY` declaration refuses the feed (no defusedxml in the layers; external entities are never fetched by expat). Fetch: own https client, host checked at connect time and connection pinned to the checked address (no DNS-rebinding gap), every redirect hop re-checked, gzip decoded with the 2 MB cap applied after decompression. Metrics are CloudWatch Embedded Metric Format lines (ItemsUsable, FetchFailed per FeedName), so no PutMetricData permission. build_package.py now also packs *.json data files (tests/ excluded). SEED LIST vs PRD: URLs were checked live on 2026-12-13 with the honest User-Agent. Kashmir Observer answered 200 with 10 items and is ENABLED (PRD listed it as 403); Free Press Kashmir answered 403 and is DISABLED (PRD listed it as working); the other four 403 sources stay disabled. Kashmir Images moved to thekashmirimages.com (old domain is parked), TRT World feed is /feed/rss.xml. Both feed alarms and the first run on dev are checked after the group A merge (see context.md Active blockers). Docs: docs/NEWS_INGEST.md. Real-DynamoDB test written (needs DDB_ENDPOINT), not run here."

  - id: 16.F5.2
    title: GET /v1/news
    agent: backenddeveloper
    done: true
    tracking_issue: 256
    depends_on: [16.F5.1]
    acceptance_criteria:
      - `GET /v1/news?category=&seed=&cursor=&limit=` (limit 1–30, default 20), behind the JWT authorizer.
      - Returns `{ articles: [{ id, title, snippet, source, image_url, url, published_at }], next_cursor }`.
      - Fresh and randomised — articles are grouped by age (under 6 h, 6–24 h, 24–48 h), shuffled within each group by the seed, and no two neighbours share a source where avoidable.
      - The same seed gives a stable order across pages. A new seed gives a new order. New articles arriving mid-scroll never cause repeats (the snapshot time is inside the cursor).
      - Fewer than 20 articles in 48 h → extends to 7 days.
      - The result is cached in Lambda memory for 5 minutes per category.
      - `GET /v1/news` is added to `docs/architecture/api-phase-16.md`.
    notes: "Shipped 2026-12-13, as a NEW small Lambda knotify-news-reader (infrastructure/src/functions/news_reader: news_feed.py pure ordering/cursor rules, news_cache.py table read + 5-minute cache, handler.py glue; stdlib + boto3, no layers). Why new: it shares nothing with another function and its role needs only dynamodb:Query on the exact NewsArticles ARN (role news_reader in iam_roles, VPC access like push_tokens, vpc_config null with Supabase); adding the route to another function would widen that function's role. Wired in dev + prod (module news_reader, integration, JWT route GET /v1/news, permission on api_execution_arn), route inventory in test_route_wiring.py, package-all in Makefile. ORDER: published <= snapshot only; age groups at the snapshot (<6 h, 6-24 h, <48 h; boundary belongs to the older group); fewer than 20 under 48 h adds a fourth group 48 h-7 days (sorted after); within a group sort by sha256(seed|group|id), so one seed gives one order for any input order; then a source spread that takes the first shuffled article whose source differs from the previous one AND keeps the rest arrangeable (max-count feasibility check), else the most frequent other source, so clashes happen only when unavoidable; previous source carries across group boundaries. CURSOR: opaque base64url JSON {v, category, seed, snapshot, offset, checksum}; the checksum is an unkeyed sha256 prefix, it detects edits and damage but is not a secret (a deliberately built cursor is harmless, it only chooses which public articles come next). Invalid shape, bad checksum, wrong category, seed differing from the cursor's, snapshot in the future -> 400 invalid_cursor; older than 24 h -> 400 cursor_expired. Other codes: invalid_category (also when missing), invalid_limit, invalid_seed (1-64 of A-Za-z0-9_-). No seed on the first request -> the server generates one and keeps it in the cursor. DynamoDB failure -> 503 news_unavailable (logged, no detail). SNAPSHOT/CACHE: per category in Lambda memory, 300 s; the snapshot of a new scroll is the moment the cache was filled (so the first page can be up to 5 min behind), and a cursor needs a cache filled at or after its snapshot, else the table is read again; the 7-day Query is paged, newest first. A late-ingested article with an old published_at could still enter a running scroll after a refill (ingest has no ingested_at); accepted, documented limit. Docs: api-phase-16.md News section. Tests: 97 unit tests pass (76 pure ordering/cursor/request, 21 cache + handler with a fake table), real-DynamoDB test written and skipped (needs DDB_ENDPOINT, not run); terraform tests news_reader 3/3 and iam_roles 105/105; validate dev + prod ok; build_package packs the zip. Not run: any live call, Docker/DynamoDB Local."

  # ─── F6: REELS ────────────────────────────────────────────────────────────

  - id: 16.F6.1
    title: YouTube Shorts ingestion from a channel table managed without deploys
    agent: backenddeveloper
    done: true
    tracking_issue: 257
    depends_on: [16.F5.2]
    acceptance_criteria:
      - DynamoDB table `Reels`, PK `feed` (`kashmir`), SK `<source>#<external_id>`. TTL 14 days for YouTube items, well inside YouTube's 30-day storage limit.
      - Lambda `reels_ingest` on a schedule, default every 3 hours. API key from Secrets Manager.
      - DynamoDB table `ReelChannels` holds the channels — `channel_id` (PK), `handle`, `name`, `category`, `status` (`active` | `disabled` | `candidate` | `rejected`), `added_at`, `added_by`, `last_ingested_at`, `last_error`. The ingest job reads it on every run, so adding or removing a channel needs no app build and no backend deploy.
      - Script `scripts/manage_channels.py` with `add @handle --category <c>`, `disable`, `enable`, `remove`, `list [--status]`, `approve @handle`, `reject @handle` and `import <file>`. `add` resolves the handle to a channel id with `channels.list?forHandle=` (1 unit) and refuses unknown handles and duplicates. Every change is logged with who made it.
      - Initial import from `C:\Users\syede\Claude-Master\questions\reel_channels_seed.json`: 100 Kashmir channels researched 2026-12-13, in 8 categories. The owner approved all 100 on 2026-12-13, so all are imported as `active`.
      - `scripts/run_reels_ingest.py` (or a documented `aws lambda invoke`) runs ingestion on demand, so a newly added channel can appear within minutes instead of waiting for the next scheduled run.
      - Categories are free text, so new genres later are only new rows.
      - Per channel, read the Shorts-only playlist (`UUSH` + channel id without `UC`; confirmed working 2026-12-11 but undocumented). If it fails, read the normal uploads playlist and keep videos of 180 s or less whose `/shorts/<id>` address does not redirect to `/watch`.
      - `videos.list` in batches of 50 drops anything private, not embeddable, age-restricted, made for kids or blocked in India. Every stored video is rechecked daily and removed when it no longer qualifies.
      - Stores id, title, channel name, channel URL, published time, duration. No view counts.
      - Discovery — a daily job runs keyword searches from a configurable list (`kashmiri comedy`, `srinagar food`, …; max 40 searches a day, strict safe search). Channels not yet in `ReelChannels` are written there with status `candidate`, plus subscriber count, number of recent Shorts and sample titles. A candidate goes live only after `manage_channels approve`. Discovered videos are never published directly: Kashmir is a conflict topic, and unreviewed search results could put violent or political clips in a matrimonial app. `rejected` channels are never suggested again.
      - `manage_channels list --status candidate` shows the pending suggestions, newest first.
      - Estimated quota — about 800 of 10,000 units a day for 100 channels, plus discovery. An alarm fires at 70 %.
    notes: "Shipped 2026-12-13. API key stored 2026-12-13 (`knotify/dev/youtube-api-key`); channel list approved 2026-12-13; the app never searches YouTube or holds a channel list; it only calls `GET /v1/reels`. NEW Lambda knotify-reels-ingest (infrastructure/src/functions/reels_ingest, stdlib + boto3, no layers, outside the VPC, 300 s / 256 MB), ONE function with three tasks chosen by the event: ingest (every 3 h, `reels_ingest_rate`), recheck (daily 03:30 UTC), discover (daily 02:30 UTC); empty event = ingest, so `aws lambda invoke --payload '{}'` works. Modules renamed with a reel_ prefix (reel_ingest, reel_recheck, reel_discovery, reel_metrics, reels_handler, handler = reels_handler.handler) so they never collide with news_ingest's ingest.py/handler.py in one pytest session. SHARING: safe_fetch.py moved to infrastructure/src/shared/ (with its tests) and is packed into a zip by build_package.py when the function lists it in `shared_modules.txt` (news_ingest and reels_ingest both do); safe_fetch gained build_fetch(user_agent, accept, extra_headers) and probe_redirect (one request, no redirect following), news_ingest behaviour and tests unchanged. TABLES (modules/dynamodb): Reels (PK feed, SK `<source>#<external_id>`, TTL attribute ttl = stored_at + 14 days for YouTube, none for Instagram) and ReelChannels (PK channel_id, no TTL, PITR follows the env flag); no GSI (the channel list is about 100 rows, so handle lookups scan). KEY: read from Secrets Manager (name var `youtube_api_key_secret_name`, default knotify/<env>/youtube-api-key; plain string or JSON {api_key}) once per container and sent in the X-Goog-Api-Key header, never in a URL, log or env var; role may GetSecretValue on `<name>-??????` only. QUOTA: YouTube gives no remaining-quota reading, so every run counts its own units (QuotaUnitsUsed EMF metric, Knotify/Reels, with and without the Task dimension) and the alarm `-quota-70-percent` fires at 7,000 units in a UTC day (YouTube resets at midnight Pacific, so approximate). A 403 from the API raises RunAborted: the run stops at once and the errors alarm fires. Other alarms: `-errors`, `-no-videos-seen` (VideosSeen zero for 24 h, missing = breaching), `-channels-failing` (10+ failed in an ingest run twice in a row). INGEST: newest 10 entries of UUSH<id>; on 404 the uploads playlist (30 entries) with the duration filter and the /shorts/<id> redirect probe (only a redirect whose path starts with /watch means not-a-Short; a probe failure counts as not-a-Short); videos.list in batches of 50 drops not public, not processed, live, not embeddable, made for kids, age restricted, blocked in India (blocked list or allowed list without IN) and over 180 s (180 itself passes). One channel failing records last_error on its row and never stops the others. Stored: id, title, channel name and URL, published time, duration; no statistics. RECHECK (daily): deletes videos that are gone or no longer qualify and all videos of channels that are not active (disable/reject/remove take effect there); an API failure deletes nothing. Only YouTube items; 16.F6.3 adds Instagram. DISCOVERY: at most 40 searches (list validated at load, 30 shipped in reel_search_terms.json), strict safe search, region IN, last 30 days, videoDuration short; channels already in ReelChannels in ANY status are skipped (so rejected ones are never suggested again); at most 50 new candidates a run, best hit count first; row = candidate, category `uncategorized`, handle, name, subscriber_count (omitted when hidden), recent_shorts (Shorts of the channel in the last 30 days from its UUSH playlist, omitted when the playlist is missing), up to 3 sample_titles, found_via; inserted with attribute_not_exists so a row the owner just changed is never overwritten; channels without a handle are skipped; discovered videos are never stored. SCRIPTS (repo-root scripts/): manage_channels.py (add resolves the handle with channels.list forHandle, refuses unknown handles and duplicates of any status; disable only from active, enable only from disabled, approve only from candidate and needs --category while uncategorized, reject from candidate/active/disabled, remove deletes the row, list [--status] with candidates newest first, import validates the whole file first, enabled true = active, false = disabled, existing ids skipped). Who: the caller's IAM ARN from STS is stored as added_by / last_changed_by (+ last_changed_at, last_change) and printed as one JSON line to stderr; the first line printed names account + region + identity. The ReelChannels table is chosen by AWS credentials, `--env` only picks the key secret. run_reels_ingest.py invokes the function (read timeout 310 s, no retries so a timeout cannot start a second run). Real seed file questions/reel_channels_seed.json parses clean (100 channels, 8 categories, all active) in a test that skips when the file is absent. Terraform: modules reels_ingest (+ tests 10/10), dynamodb 40/40, iam_roles 110/110 (role reels_ingest: Query/PutItem/DeleteItem on Reels, Scan/PutItem/UpdateItem on ReelChannels, GetSecretValue on the one secret), wired in dev + prod with vars reels_ingest_rate and youtube_api_key_secret_name, package-all builds the zip. Tests: 127 reels_ingest unit tests (saved fixture responses only, fake tables; no live YouTube call), 2 real-DynamoDB tests written and skipped (need DDB_ENDPOINT, not run). NOT run: any live YouTube call, any deploy, Docker/DynamoDB Local, the import into dev. Docs: docs/REELS.md (owner guide) and a short Reels note in api-phase-16.md (no endpoint yet)."

  - id: 16.F6.2
    title: GET /v1/reels
    agent: backenddeveloper
    done: true
    tracking_issue: 258
    depends_on: [16.F6.1]
    acceptance_criteria:
      - `GET /v1/reels?seed=&cursor=&limit=` (default 10, max 20), JWT required. Same seeded paging rules as F5.2; newer items weighted first and channels spread out.
      - Item — `{ id, source: "youtube"|"instagram", external_id, permalink, title, author_name, author_url, published_at }`.
      - `enabled_sources` is a Terraform variable, so a source can be switched off without an app release.
      - `GET /v1/reels` is added to `docs/architecture/api-phase-16.md`.
    notes: "Shipped 2026-12-13. Seen-tracking is done on the device (18.F6.2), no per-user table. NEW small Lambda knotify-reels-reader (infrastructure/src/functions/reels_reader: reel_feed.py pure ordering/request rules, reel_cache.py table read + 5-minute cache, reels_reader_handler.py glue; stdlib + boto3, no layers), same reasoning as news_reader: its role (iam_roles reels_reader) is dynamodb:Query on the exact Reels ARN and nothing else; in the VPC like news_reader (vpc_config null with Supabase). Wired in dev + prod (module reels_reader, integration, JWT route GET /v1/reels, permission on api_execution_arn), route inventory in test_route_wiring.py, package-all in Makefile. SHARED CODE: new infrastructure/src/shared/seeded_feed.py (seed + limit parsing, opaque cursor with checksum and scope, seeded shuffle, neighbour spread by key) used by news_reader and reels_reader through shared_modules.txt; news_feed.py now imports it, behaviour unchanged (97 news tests still pass, one test now calls seeded_feed.checksum); cursors carry a scope (news category or `reels`) so a cursor cannot cross feeds. Reels module names are prefixed (reel_*, reels_reader_handler) to avoid collection clashes. ITEM: {id, source, external_id, permalink, title, author_name, author_url, published_at}; id = the sort key `<source>#<external_id>`. ORDER: reels published or stored (stored_at, when present) after the snapshot are left out, so scrolling never repeats; age groups at the snapshot under 3 days, 3-7 days, older (boundary belongs to the older group, NO upper age limit because Instagram items stay until removed and YouTube items leave by ttl); seeded shuffle per group; channel spread on author_url, carried across group boundaries (clashes only when unavoidable). Limit 1-20 default 10, seed rules and cursor rules as F5.2 (400 invalid_limit / invalid_seed / invalid_cursor / cursor_expired; DynamoDB failure 503 reels_unavailable). READER: one Query of the whole feed `kashmir` (paged, at most about 1000 small rows), cached 5 minutes in memory; rows with a ttl at or before now are dropped (DynamoDB deletes up to ~48 h late) and rows of a switched-off source are dropped. ENABLED SOURCES: Terraform variable reels_enabled_sources (env roots, default [youtube, instagram]) -> module var enabled_sources (validated: 1+ entries from youtube, instagram) -> env var REELS_ENABLED_SOURCES. INSTAGRAM READINESS: rows need no ttl, channel_id, duration or stored_at (tests cover that shape); 16.F6.3 must store published_at (use the date added if oEmbed gives none) plus permalink, title, author_name and author_url on its rows. Known limits: a reel removed mid-scroll (daily recheck) can shift later pages by one; the first page can be 5 minutes behind. Docs: api-phase-16.md Reels section, REELS.md. Tests: 62 reels_reader unit tests (pure ordering/request/cursor rules, cache + handler with a fake table; 2 real-DynamoDB tests written and skipped, need DDB_ENDPOINT, not run), 5 shared seeded_feed tests, news_reader 97, terraform reels_reader 7/7, iam_roles 114/114; validate dev + prod ok. Not run: any live call, Docker/DynamoDB Local, test_route_wiring (live, skipped)."

  - id: 16.F6.3
    title: Hand-picked Instagram reels
    agent: backenddeveloper
    done: true
    tracking_issue: 259
    depends_on: [16.F6.2]
    acceptance_criteria:
      - First step: confirm the tokenless oEmbed endpoint answers for a real public reel (only a fake link was tested so far). If it does not, stop and report before building the rest.
      - Script `scripts/add_reel.py <instagram reel link> [--remove]` validates the link through Meta's tokenless oEmbed endpoint and writes it straight into the `Reels` table (`source = instagram`). New reels appear in the app within minutes, with no code release.
      - Accepts only public `instagram.com/reel/<id>` and `/p/<id>` links. Rejects duplicates, private, deleted and non-video posts with a clear message.
      - Can add many links at once from a text file (one link per line) and prints a summary of added, skipped and rejected.
      - The daily check from F6.1 also rechecks Instagram items through oEmbed and removes those that no longer work.
      - Instagram items have no 14-day expiry (they are not YouTube API data); they stay until removed or broken.
      - `GET /v1/reels` mixes them with YouTube Shorts by the same seeded rules, so neither source comes in long runs.
      - No Meta account, token, scraping, unofficial API or downloaded video files.
      - `docs/REELS.md` explains how to add and remove reels.
    notes: "Shipped 2026-12-13. FIRST STEP RESULT: Meta's tokenless oEmbed (graph.facebook.com/v25.0/instagram_oembed?url=<reel link>, no token, no account) answered HTTP 200 for a real public post and 400 code 24 / subcode 2207045 ('Media Not Found') for a missing one; checked live with curl on 2026-12-13. FINDING: the tokenless answer carries only version/provider/type/width/html (the html holds the canonical permalink) and NO title, author or date. The www.instagram.com/api/v1/oembed endpoint does return them but is an unofficial endpoint, so it is NOT used. So title, author_name and author_url come from the owner (--title, --author @user, or the user name in an instagram.com/<user>/reel/<id> link) and default to the placeholders 'Instagram reel' / 'Instagram' / https://www.instagram.com/ (documented for the frontend in api-phase-16.md); published_at and stored_at are the day added. VIDEO RULE: a post whose canonical address is under /reel/ is a video; under /p/ it is refused as a non-video (a photo; very old videos may be refused too, documented). BUILT: scripts/add_reel.py (add <link> | --file links.txt | --remove; line format `<link> | <@author> | <title>`; accepts https instagram.com[/<user>]/reel|p/<id>, drops query strings; duplicates skipped without an oEmbed call; deleted/private/non-video rejected with the reason; an oEmbed outage or rate limit adds nothing and counts as 'could not be checked'; 1 s pause between oEmbed calls; summary of added/skipped/rejected/could not be checked, exit 1 if any rejected or unchecked; prints account/region/identity first, logs a JSON line per change, stores added_by). reels_ingest/reel_instagram.py (link parser, oEmbed verdict OK/NOT_AVAILABLE/NOT_A_VIDEO/NO_ANSWER, row builder); ReelStore gained instagram_items/get/add_new (conditional put). RECHECK: the criteria require it, so the daily recheck task now runs run_instagram_recheck first (a YouTube quota failure cannot block it): NOT_AVAILABLE and NOT_A_VIDEO delete the row, NO_ANSWER (rate limit, 5xx, timeout, odd body) never deletes and is logged as instagram_recheck_unanswered; metrics InstagramRechecked/Removed/Unanswered. safe_fetch gained fetch_response/build_fetch_response (status + body for a 4xx; fetch unchanged). Rows have no ttl, so they stay until removed or broken; the reader already mixes them by the same seeded rules (spread on author_url; placeholder authors count as one author). No Terraform change: the reels_ingest role already allows Query/PutItem/DeleteItem on Reels and the Lambda is outside the VPC; the owner identity needs GetItem/PutItem/DeleteItem. No token, Secrets Manager entry or Meta account exists or is needed. Docs: docs/REELS.md, api-phase-16.md. Tests (saved real responses as fixtures, no live call from tests): reels_ingest 184 passed + 3 skipped (real-DynamoDB, need DDB_ENDPOINT, not run), shared 65, reels_reader 62 + 2 skipped, news_reader 97 + 1 skipped, news_ingest 59 + 2 skipped. NOT run: Docker/DynamoDB Local, the script against real AWS, a deploy. Automatic Instagram discovery (Meta developer app, business verification, App Review, Business Discovery, hashtag search) is NOT part of this phase. It is planned for a later phase once a business and a website exist."

  # ─── F4: EMAIL SENDER (runs when the domain exists) ───────────────────────

  - id: 16.F4.1
    title: Send Cognito email from our own domain through SES (LATER)
    agent: backenddeveloper
    done: false
    tracking_issue: 260
    deferred: true  # LATER (owner decision 2026-12-13): no domain yet. Not dispatched; does not block phase completion.
    depends_on: []
    acceptance_criteria:
      - New module `ses_sender`, created only when `email_domain` is set — domain identity, DKIM, custom MAIL FROM (SPF) and a DMARC record starting at `p=none`.
      - DNS records are created in Route 53 if the zone is there, otherwise printed as outputs for the registrar.
      - Cognito `email_configuration` switches to `DEVELOPER` with `Knotify <no-reply@<domain>>`. With no domain set it stays on the default sender.
      - Verification and password-reset templates carry the Knotify name.
      - Bounces and complaints are recorded, with alarms at 5 % and 0.1 %.
      - `docs/EMAIL.md` covers buying the domain, leaving the SES sandbox (an AWS support request) and the cost table.
      - Verified by real delivery to Gmail and Outlook inboxes with SPF, DKIM and DMARC passing.
    notes: "Email sign-up stays available, so verification codes go out through Cognito's default sender (50 a day). Fine for development; required before a public launch. Waiting on a domain."

  # ─── F7: CLOSE-OUT ────────────────────────────────────────────────────────

  - id: 16.F7.1
    title: Account deletion covers every new file and row
    agent: backenddeveloper
    done: true
    tracking_issue: 261
    depends_on: [16.F3.2, 16.F2.8]
    acceptance_criteria:
      - New Step Functions step deletes every version of every object under `<h>/` and `Incoming/<h>/` in both photo buckets and the document bucket. Present in both the soft and the hard branch. Succeeds when there is nothing to delete.
      - Soft delete also removes `user_photos`, `photo_access_grants` (both directions) and `identity_documents` rows, clears `selfie_key` and `profile_image_keys`, and resets the privacy columns.
      - A daily sweep removes photo folders that no `user_photos` row refers to and that are older than 1 day. It logs counts first and has a dry-run switch.
      - Tested for a native account, including the Cognito user being gone. Google-account deletion is checked in F1.3, after group B.
      - Integration test — after deletion, listing object versions for the prefix returns nothing.
    notes: "Shipped 2026-12-13. Implements S2 of account-deletion-data-wipe-prd.md (the allowlist wipe of old profile columns stays out). BUILT: (1) new Lambda delete_user_files (outside the VPC, S3 only, no database, no Cognito): for the male, female and document buckets it deletes EVERY version and delete marker under <h>/ and Incoming/<h>/ (h = sha256(user_id)); it never looks up the sex, so it also works for a user with no files or whose Cognito user is gone; zero files = success, replay = zero. Added as a task in BOTH parallel cleanups of the state machine (DeleteUserFiles in the soft branch, DeleteUserFilesForPurge in the purge-immediately branch) with Retry (3 attempts, backoff) and the existing Catch to RecordFailureAuditLog. (2) Shared helper src/shared/s3_versions.py (iter_versions, delete_versions, purge_prefix which refuses any prefix not ending in '/', purge_key for one exact key); the uploads Lambda's delete_all_versions (F3.2) now calls it (same behaviour, its 71 tests pass); the F2.8 migrate_legacy_photos.py has its own paginator version and was NOT changed. (3) soft_delete_aurora now also deletes user_photos and identity_documents rows (grants were already deleted by F2.5, avatar_active by F2.1) and its UPDATE clears selfie_key, profile_image_keys and sets public_photos_visible and friends_photos_visible to false. (4) Daily sweep Lambda orphan_photo_sweep (module + role + EventBridge rate(1 day)): lists object versions of the two PHOTO buckets only, considers only keys of the known layout (<64 hex>/ProfileImages|MainProfilePic/<uuid>/x and Incoming/<64 hex>/<uuid>.jpg), a folder is an orphan when its photo id has no user_photos row and every version in it (markers included) is at least 1 day old; logs counts BEFORE deleting; DRY RUN IS THE DEFAULT (Terraform dry_run = true in dev and prod, only the literal false turns deletion on; an event {\"dry_run\": false} overrides for one run); safety limit MAX_ORPHANS 500 per bucket: more than that deletes nothing and fails (Errors alarm), so a wrong or empty database cannot wipe a bucket; EMF metrics Knotify/PhotoSweep OrphanFolders and OrphanFoldersDeleted; alarms errors and orphans-found (>= 20 in a run). (5) IAM: role delete_user_files = s3:ListBucketVersions + s3:DeleteObjectVersion on exactly the three bucket ARNs (objects /*), no GetObject/GetObjectVersion/PutObject, no KMS, no wildcard; role orphan_photo_sweep = the same on the two photo buckets only + app_user credential read + VPC access. The document bucket policy was NOT touched (its deny covers only Put/Get/GetVersion); iam_roles tftest proves delete_user_files cannot GetObject there. (6) S3 gateway endpoint policy (modules/s3): new variable identity_documents_bucket_arn adds a statement for the document bucket with a LIST of actions (ListBucket, ListBucketVersions, GetObject, PutObject, DeleteObject, DeleteObjectVersion), not s3:*; wired in dev and prod; tftest decodes the policy. This fixes the prod blocker F3.2 flagged for the VPC-attached uploads Lambda; delete_user_files itself is outside the VPC so it does not use the endpoint, and the sweep only touches the photo buckets the endpoint already allowed. TESTS RUN: shared 73, delete_user_files 8, orphan_photo_sweep 34, soft_delete_aurora 15 passed + 4 skipped (real-DB, no Postgres here) + 3 pre-existing errors (old integration file needs the missing db_with_migrations fixture), uploads 71 passed + 39 skipped (real-DB), scripts 46; terraform tests iam_roles 120, s3 18, step_functions 9, delete_user_files 2, orphan_photo_sweep 7 (plus hard_purge and delete_dynamodb_personal_data unchanged); fmt -check and validate on dev and prod. NOT RUN: any real Postgres (Docker is down): the new SQL (DELETE FROM user_photos / identity_documents, the extended UPDATE users, the sweep's SELECT ... ANY(%s::uuid[])) has only been run against mocks; the real-DB tests (soft_delete_aurora/tests/test_account_files_and_rows.py, 4 tests, skipped here) must run once with a database; also not run: real S3 (only the in-memory versioned fake), a deploy, a live Step Functions execution, the sweep against real buckets. Google-account deletion is checked in F1.3, after group B. Docs: docs/ACCOUNT_DELETION_FILES.md."

  - id: 16.F7.2
    title: End-to-end privacy test on dev
    agent: backenddeveloper
    done: true
    tracking_issue: 262
    depends_on: [16.F7.1]
    acceptance_criteria:
      - This story writes the test and runs what it can against mocks in CI. The full run against dev happens right after group A's merge (the deploy only applies on merge); its result is recorded in `context.md`.
      - A gated integration test creates an owner, a friend with a grant, a friend without one, a requester and a stranger.
      - It walks every combination of the toggles and checks the deck, requests, friends, notifications, profile and gallery responses against the PRD table.
      - It downloads the returned URLs. A blurred response must decode to an image without detail above the blur size, and the same URL edited to a `clear_` path must return 403.
      - It repeats after unfriend, block and avatar activation.
      - `context.md` and `architecture.md` updated.
    notes: "Shipped 2026-12-13 (test written; the dev run happens after the group A merge). BUILT: (1) infrastructure/src/tests/integration/photo_privacy_support.py: the oracle is the F2.6 table (EXPECTED in layers/observability/tests/test_photo_visibility.py, loaded by path, so there is ONE table; expected_outcome(tier, flags) -> A/D/B/C/G), the detail measure, the response checkers and URL helpers. (2) test_photo_privacy_live.py (gated KNOTIFY_RUN_INTEGRATION=1, -m integration): creates owner (Female, two detailed JPEGs), friend_grant, friend_none, requester, stranger through Cognito and the real API; module-scoped world, 7 ordered tests: every toggle state (avatar never chosen: public x friends with a grant on friend_grant; avatar active; avatar chosen but off: public x friends again) over friends list, profile by id (full with gallery / request / deck views), username lookup, bell notification, bookmarks and deck (stranger) plus the owner's own profile (SELF); the stronger property (nothing entitled: no endpoint hands out a clear path, owner's gallery routes 404 for others); after unfriend (grant gone after re-friend, a clear viewer turns blurred); after block (404 for the blocked, grant gone after unblock + re-friend); after avatar activation (avatar for everyone, grants removed, 409 avatar_active on a visibility toggle); no photo (default / avatar); and last the owner is deleted through the real DELETE /v1/profile/me flow, every version under <h>/ and Incoming/<h>/ is gone, and the old access token cannot create a gallery photo, identity document or legacy upload. Each viewer response is checked against the table, scanned for ProfileImages/ Incoming/ Selfie/ clear_ when not entitled, every URL must be a canned-policy URL (Expires + Signature + Key-Pair-Id, no Policy) for the owner's folder with the expected file name, and is downloaded: a blurred file must measure <= 3.5 and the same URL edited to clear_ and the URL without its signature must return 403; clear files must measure >= 5.0 so the bound is meaningful. WHAT THE 403 CHECK PROVES: only that an edited URL fails the signature (a canned-policy signature covers the exact URL); the protection of the clear file is that no response ever carries a validly signed clear URL to a non-entitled viewer, which is what the no-clear-material scan, the no-Policy check and the 404 gallery routes check. (3) THE MEASURE (detail_above_blur_size): shrink the picture to 24 px (the blur size, BLUR_SOURCE_LONGEST_SIDE) with LANCZOS, enlarge it back with BICUBIC, return the RMS brightness error in 0..255. Calibrated on real make_variants output over 3 photos (two detailed, one smooth): blurred files 1.4 to 2.1, clear files 6.6 to 14.4; bounds BLURRED_MAX_DETAIL 3.5 and CLEAR_MIN_DETAIL 5.0; a light Gaussian blur (radius 2) of the full picture measures far above 3.5 and is rejected, a flat picture measures 0. (4) CI-RUNNABLE: test_photo_privacy_support.py (167 tests: the measure on real variants, the oracle, the checkers against the real resolver for every cell of the table, and mutants that leak) and test_photo_privacy_live_logic.py (13 tests: the live test's own check_viewer/check_owner/check_everyone driven against an in-memory server that uses the real resolver and a fake CDN that serves the real make_variants files, including servers that leak, a sharp file behind a blur_ name, a CDN that serves edited URLs, and a blurred own photo). The gated file collects and skips cleanly without the env var. (5) DELETED-USER FINDING (open question from F7.1): the photos Lambda (create + complete use get_user with deleted_at IS NULL, 404 user_not_found) and the uploads Lambda (legacy presign 400 user_not_found, identity-document create and complete 404 user_not_found via lock_user) ALREADY refuse a soft-deleted user, so no code change was needed; they were untested, so regression tests were added: photos/tests/test_deleted_user.py (3) and uploads/tests/test_deleted_user.py (5), DB-free (a fake users cursor that only answers when the SQL carries deleted_at IS NULL). Remaining window, not closed: an upload started before the deletion (a presigned POST lasts 5 minutes) can still land an object in Incoming/<h>/ after delete_user_files ran, and a complete that raced the deletion is abandoned by the processor (no row, objects removed); the daily orphan_photo_sweep removes such strays after 1 day. architecture.md section 13b documents the model as built. TESTS RUN: tests/integration/test_photo_privacy_support.py + test_photo_privacy_live_logic.py 180 passed, gated live file 7 skipped, tests/contract 225 passed, layers/observability 185 passed 12 skipped, layers/image 26 passed, functions/photos 30 passed 73 skipped (real-DB), functions/uploads 76 passed 39 skipped (real-DB). NOT RUN: the live test itself (no dev, no deploy before the merge), anything against real CloudFront, S3, Cognito or Postgres (Docker is down), so the live checks (notably the real clear_ 403, the deck pagination finding the owner, the bell notification arriving, the deletion flow end to end) are unproven until the post-merge run. The result of that run MUST be recorded in context.md (Active blockers has the command). Gate for calling the phase done."

  - id: 16.F7.3
    title: Remove the legacy photo upload paths (LATER)
    agent: backenddeveloper
    done: false
    tracking_issue: 263
    deferred: true  # LATER: only after frontend phase 18 is released and old builds are gone. Does not block phase completion.
    depends_on: [16.F7.2]
    acceptance_criteria:
      - Legacy `POST /v1/profile/photos` (presigned PUT) is removed, and `PATCH /v1/profile/me` ignores `profile_image_keys`.
      - Columns `photo_url` and `profile_image_keys` are dropped in a migration with rollback, after checking no code reads them.
      - `docs/architecture/api-phase-16.md` marks them removed.
    notes: "Kept separate so the released app keeps working while phase 18 is built."
