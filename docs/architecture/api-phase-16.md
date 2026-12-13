# Phase 16 API — endpoints for the frontend

Written by the story that builds each endpoint (rule from the phase 16 PRD).
Frontend phase 18 builds against this file. Every example is JSON.

Conventions for all endpoints below:

- Base path `/v1`, served through the CloudFront domain. Every request carries
  `Authorization: Bearer <access token>`.
- Errors are `{ "error": "<code>" }` plus optional detail fields. A code listed
  under an endpoint is part of the contract; any other 5xx is a server fault.
- Identity comes from the token. A photo id that is not yours answers
  `404 not_found`, exactly like an id that does not exist.
- Timestamps are ISO 8601 UTC strings.

## Photo gallery (story 16.F2.3)

Up to 6 photos per user. The same endpoints serve registration and profile
edit. Photos are uploaded as JPEG (the app shrinks them first), processed on the
server into WebP files, and the original is deleted.

**Upload flow the app follows**

1. `POST /v1/profile/gallery` — get a `photoId` and an upload form.
2. Send the form to S3 (multipart POST, see below). S3 rejects anything that is
   not `image/jpeg` or is larger than 10 MB.
3. `POST /v1/profile/gallery/{photoId}/complete` — returns at once, processing
   runs in the background (up to 50 s).
4. Poll `GET /v1/profile/gallery/{photoId}` every 1 to 2 seconds until `status`
   is `ready` or `failed`.

Statuses: `pending` (presigned, not completed) → `processing` → `ready` or
`failed`. Failed reasons (`error`): `invalid_image` (not a usable photo, or
over 40 megapixels), `upload_missing` (complete was called but nothing was
uploaded), `processing_timeout` (still processing after 60 s),
`processing_failed` (unexpected server error; the user can try again).

**Photo object** (returned for `ready` photos, to the owner only; the URLs are
signed CloudFront URLs of the CLEAR files, valid for 1 hour):

```json
{
  "photoId": "0b6d2c58-6a43-4a3f-9c3a-0d6a6c1d3b11",
  "isMain": true,
  "createdAt": "2026-12-13T09:41:07.123456+00:00",
  "urls": {
    "thumb": "https://d111.cloudfront.net/<h>/ProfileImages/<photoId>/clear_thumb.webp?Expires=...&Signature=...&Key-Pair-Id=...",
    "card": "https://.../clear_card.webp?...",
    "full": "https://.../clear_full.webp?..."
  }
}
```

Sizes: `thumb` 200 px, `card` 800 px, `full` 1440 px on the longest side. All files
are WebP. Blurred files exist on the server but are never returned by these
endpoints (viewers other than the owner get them through story 16.F2.6).

### POST /v1/profile/gallery

Create a photo slot and get a presigned upload form.

Request: no body.

Response `201`:

```json
{
  "photoId": "0b6d2c58-6a43-4a3f-9c3a-0d6a6c1d3b11",
  "upload": {
    "url": "https://knotify-photos-male-dev-ab12cd34.s3.amazonaws.com/",
    "fields": {
      "Content-Type": "image/jpeg",
      "x-amz-server-side-encryption": "AES256",
      "key": "Incoming/<h>/0b6d2c58-6a43-4a3f-9c3a-0d6a6c1d3b11.jpg",
      "policy": "...",
      "x-amz-algorithm": "...",
      "x-amz-credential": "...",
      "x-amz-date": "...",
      "x-amz-signature": "..."
    }
  },
  "maxBytes": 10485760,
  "expiresAt": "2026-12-13T09:46:07.123456+00:00"
}
```

Upload: `multipart/form-data` POST to `upload.url` with every entry of
`upload.fields` as a form field, in the order given, and the file LAST as the
field named `file`. Success is HTTP 204 (or 200/201) from S3. The form is valid
for 5 minutes. Presigning does not change the avatar.

| Status | `error` | Meaning |
|--------|---------|---------|
| 400 | `sex_not_configured` | The user has no sex stored yet, so no bucket can be chosen. |
| 404 | `user_not_found` | No active account for this token. |
| 409 | `photo_limit_reached` | 6 photos already (ready, processing, or presigned in the last hour). Body also has `max: 6`. |

### POST /v1/profile/gallery/{photoId}/complete

Tell the server the upload finished. Starts processing and returns immediately.
Safe to repeat: repeating while `processing` or after `ready`/`failed` changes
nothing and returns the current state.

Request: no body.

Response `202` (processing started or still running):

```json
{ "status": "processing" }
```

Response `200` (already finished):

```json
{ "status": "ready" }
```

```json
{ "status": "failed", "error": "invalid_image" }
```

During registration (`profile_complete_verified = false`) completing a photo
clears `chosen_profile_avatar` and `avatar_active` (uploading a photo replaces
the avatar). After registration the avatar is left alone.

| Status | `error` | Meaning |
|--------|---------|---------|
| 400 | `sex_not_configured` | See above. |
| 404 | `not_found` | Unknown photo id, or not yours. |
| 503 | `processing_unavailable` | The background job could not be started. The photo is back to `pending`; call `complete` again. |

### GET /v1/profile/gallery/{photoId}

Status of one photo. This is what the app polls. A photo that has been
`processing` for more than 60 seconds is reported (and stored) as
`failed` with `processing_timeout`.

Response `200`:

```json
{ "status": "processing" }
```

```json
{ "status": "failed", "error": "processing_timeout" }
```

```json
{
  "status": "ready",
  "photo": {
    "photoId": "0b6d2c58-6a43-4a3f-9c3a-0d6a6c1d3b11",
    "isMain": true,
    "createdAt": "2026-12-13T09:41:07.123456+00:00",
    "urls": { "thumb": "https://...", "card": "https://...", "full": "https://..." }
  }
}
```

`photo` is present only when `status` is `ready`; `error` only when `failed`.

| Status | `error` | Meaning |
|--------|---------|---------|
| 404 | `not_found` | Unknown photo id, malformed id, or not yours. |

### GET /v1/profile/gallery

List the caller's `ready` photos: the main photo first, then the rest by
`createdAt` (oldest first). Photos that are still uploading or failed are not
listed.

Response `200`:

```json
{
  "photos": [
    {
      "photoId": "0b6d2c58-6a43-4a3f-9c3a-0d6a6c1d3b11",
      "isMain": true,
      "createdAt": "2026-12-13T09:41:07.123456+00:00",
      "urls": { "thumb": "https://...", "card": "https://...", "full": "https://..." }
    }
  ]
}
```

Each call signs three URLs per photo (up to 18). Caching of the signing key is
part of story 16.F2.6.

### DELETE /v1/profile/gallery/{photoId}

Delete one photo: the row and every stored file. If it was the main photo, the
oldest remaining ready photo becomes main (none left: the user has no main
photo).

Response `204`, no body.

| Status | `error` | Meaning |
|--------|---------|---------|
| 404 | `not_found` | Unknown photo id, or not yours. |

### DELETE /v1/profile/gallery

Delete every photo of the caller, rows and files. Response `204`, no body.

### PUT /v1/profile/gallery/{photoId}/main

Make a ready photo the main photo. The five files are copied to
`MainProfilePic/<photoId>/`, the main flag switches in one transaction, then the
previous main folder is removed. If anything fails before the switch, the old
main photo keeps working. Setting the photo that is already main changes
nothing.

Request: no body.

Response `200`:

```json
{
  "photo": {
    "photoId": "6f1f0f0e-2b0e-4e6e-8f7e-5d6b8f3c9a21",
    "isMain": true,
    "createdAt": "2026-12-13T09:50:12.000000+00:00",
    "urls": { "thumb": "https://...", "card": "https://...", "full": "https://..." }
  }
}
```

| Status | `error` | Meaning |
|--------|---------|---------|
| 404 | `not_found` | Unknown photo id, or not yours. |
| 409 | `photo_not_ready` | The photo is still uploading, processing or failed. |

### Not changed by this story

`POST /v1/profile/photos` (legacy presigned PUT) and `POST /v1/profile/selfie`
keep working exactly as before. The selfie is never processed or shown. The
legacy photo endpoint is removed in story 16.F7.3.

## Photo privacy settings (story 16.F2.4)

Three stored toggles decide who sees clear photos. All are stored positively, so
`false` is always the private state:

| Field | Default | When `true` |
|-------|---------|-------------|
| `public_photos_visible` | `false` | everyone sees clear photos |
| `friends_photos_visible` | `false` | all friends see clear photos |
| `avatar_active` | `false` | the chosen avatar replaces photos everywhere |

`avatar_key` is the chosen avatar (`male1`..`male17` for male users,
`female1`..`female12` for female users), or `null` when none was chosen.
An active avatar always has both visibility fields `false`. A single friend
being let in (story 16.F2.5) is separate from these fields.

Both endpoints return the full state:

```json
{
  "public_photos_visible": false,
  "friends_photos_visible": true,
  "avatar_key": "male3",
  "avatar_active": false
}
```

### GET /v1/profile/photo-settings

Response `200`: the state above. `404 user_not_found` when there is no active
account for the token.

### PATCH /v1/profile/photo-settings

Request: any of the four fields; at least one is required. Other fields in the
body are ignored. Booleans must be real JSON booleans, `avatar_key` a string.

```json
{ "avatar_key": "male3", "avatar_active": true }
```

Response `200`: the full state after the change, in the shape above. The whole
change is one transaction; on any error nothing is changed.

What a request does:

- **Choosing an avatar** (`avatar_key`) stores it. It does not activate it,
  except during registration (below).
- **Activating** (`avatar_active: true`) needs an avatar (stored, or sent in the
  same request). It sets both visibility fields to `false` and removes every
  per-friend photo grant the user gave out.
- **Turning the avatar off** (`avatar_active: false`) changes only that flag.
  The chosen avatar is kept, photos (if any) are untouched, both visibility
  fields stay `false` until the user turns one on. With photos, viewers fall
  back to the visibility rules; without photos they see the default picture.
- **Visibility** (`public_photos_visible`, `friends_photos_visible`) can be set
  freely while the avatar is off. While the avatar is active, setting either to
  `true` is refused. Turning the avatar off and setting a visibility field to
  `true` in one request is allowed.
- **During registration** (`profile_complete_verified = false`) choosing an
  `avatar_key` also activates it and deletes all the user's uploaded photos
  (rows first, then the files; a file that could not be removed is swept up
  later and never reaches the response). Activating through `avatar_active:
  true` during registration also deletes the photos. Sending `avatar_active:
  false` together with `avatar_key` during registration only stores the avatar.
  After registration, choosing an avatar never deletes photos.

| Status | `error` | Meaning |
|--------|---------|---------|
| 400 | `invalid_body` / `invalid_json` | The body is missing, is not JSON, or is not an object. |
| 400 | `no_valid_fields` | None of the four fields is present. |
| 400 | `invalid_field` | A field has the wrong type. Body also has `field`. |
| 400 | `sex_not_configured` | `avatar_key` was sent but the user has no sex stored yet. |
| 400 | `invalid_avatar_key` | `avatar_key` is not in the allowed set for the user's sex. |
| 404 | `user_not_found` | No active account for this token. |
| 409 | `avatar_required` | `avatar_active: true` but no avatar is stored or sent. |
| 409 | `avatar_active` | A visibility field was set to `true` while the avatar is (or becomes) active. |

Example, activating an avatar after registration while friends could see photos:

```
PATCH /v1/profile/photo-settings   { "avatar_active": true }
200  { "public_photos_visible": false, "friends_photos_visible": false,
       "avatar_key": "male3", "avatar_active": true }
```

Example, refused:

```
PATCH /v1/profile/photo-settings   { "public_photos_visible": true }     (avatar is active)
409  { "error": "avatar_active" }
```

## Changed: PATCH /v1/profile/me (story 16.F2.4)

- `chosen_profile_avatar` and `photo_url` are no longer accepted. A request that
  still contains them is not rejected; those two fields are ignored (a request
  with nothing else in it answers `400 no_valid_fields`, as for any unknown
  field). Use `PATCH /v1/profile/photo-settings` for the avatar.
- `profile_image_keys` keeps working for the released app until story 16.F7.3.
  The keys are validated as before (`403 invalid_key_ownership`, `400
  key_not_uploaded`) and stored on the user as before. A key must now be a flat
  key, `<hash>/ProfileImages/<name>` with nothing below it, otherwise
  `403 invalid_key_ownership`.
- In addition each new key is imported into the photo gallery: the JPEG is made
  into the WebP variants and blur by the same background processor as
  `/v1/profile/gallery`, and the JPEG is deleted. The first key becomes the main
  photo when the user has no other photo yet. PATCH returns at once; each photo
  appears in `GET /v1/profile/gallery` once it is ready (normally within
  seconds). One that is still processing after 60 s is failed with
  `processing_timeout` and does not appear.
- Sending the same keys again changes nothing: a key that was imported is
  skipped, even though its JPEG no longer exists.
- Importing counts against the 6-photo limit: `409 photo_limit_reached` (body
  has `max: 6`), and nothing is saved.
- `503 photo_import_unavailable`: the profile was saved but the background job
  could not be started for some keys. Send the same request again; keys that
  were started are skipped, the others are imported.

New code (the frontend phase 18 app) must not send `profile_image_keys`; it uses
`/v1/profile/gallery`.

## Per-friend photo access (story 16.F2.5)

An owner can let one named friend see their clear photos (a row in
`photo_access_grants`). A grant only ever adds access: with "visible to all
friends" on, one friend cannot be singled out for blurring. All three routes are
served by the friends Lambda.

### PUT /v1/friends/{userId}/photo-access

Grant the caller's clear photos to that friend. No body. Idempotent: repeating it
changes nothing.

```
PUT /v1/friends/6f1c0f0e-2b0a-4a3e-9d57-0a4f6c1d9e11/photo-access
200  { "user_id": "6f1c0f0e-2b0a-4a3e-9d57-0a4f6c1d9e11", "photos_shared_by_me": true }
```

| Status | Body | When |
| --- | --- | --- |
| 200 | as above | grant exists after the call (new or already there) |
| 404 | `{ "error": "not_friends" }` | the id is not a current, live friend (also: yourself, unknown id, deleted account) |
| 409 | `{ "error": "avatar_active" }` | the caller's avatar is active; turn it off first via `PATCH /v1/profile/photo-settings` |

### DELETE /v1/friends/{userId}/photo-access

Withdraw the grant. Idempotent: no grant to remove is still `200`. Allowed while
the avatar is active.

```
DELETE /v1/friends/6f1c0f0e-2b0a-4a3e-9d57-0a4f6c1d9e11/photo-access
200  { "user_id": "6f1c0f0e-2b0a-4a3e-9d57-0a4f6c1d9e11", "photos_shared_by_me": false }
```

`404 not_friends` as for PUT.

### Changed: GET /v1/friends

Every row gains `photos_shared_by_me` (boolean): `true` when the caller has
granted that friend access. It says nothing about what that friend granted to
the caller.

```
200  { "friends": [ { "user_id": "6f1c0f0e-...", "first_name": "...", "photos_shared_by_me": true }, ... ] }
```

### When grants disappear

Grants are removed in both directions, in the same database transaction, when
the friendship ends: unfriend (`DELETE /v1/friends/{userId}`), block
(`POST /v1/blocks`) and account deletion. Becoming friends again starts with no
grant; the owner must grant again. Turning the avatar on (`PATCH
/v1/profile/photo-settings`) also removes all of the owner's grants.

## `display_photo` and `gallery` (story 16.F2.6)

Built and implemented in `knotify_obs/photo_visibility.py`. Story 16.F2.7 switched the public-tier endpoints over (deck, search, bookmarks, blocked list, username lookup, notifications; see "Changed responses (story 16.F2.7)" at the end of this file). Story 16.F2.8 switches friends, profile by id and own profile. The client never chooses a tier and never decides whether a picture is clear: it renders what it is given.

### Shapes

```
{ "kind": "avatar",  "avatar_key": "male3" }

{ "kind": "photo", "photo_id": "11111111-1111-4111-8111-111111111111", "blurred": true,
  "urls": { "thumb": "https://...", "card": "https://..." },
  "expires_at": "2026-12-13T14:45:00Z" }

{ "kind": "photo", "photo_id": "11111111-...", "blurred": false,
  "urls": { "thumb": "https://...", "card": "https://...", "full": "https://..." },
  "expires_at": "2026-12-13T14:45:00Z" }

{ "kind": "default" }          // the app shows Male1 (men) or Female3 (women)
```

- `full` exists only when `blurred` is `false`. A blurred photo never has it.
- A blurred photo is a different image (shrunk to 24 px, then enlarged), so no
  detail can be recovered from it.
- `gallery` is a sibling of `display_photo` in the response row. It is present
  only when the viewer may see clear photos at tier FRIEND or SELF. Otherwise
  the key is absent, not `[]`. Each entry has the photo shape above plus
  `is_main`, always `blurred: false`; the main photo comes first.
- `display_photo` is the main photo (`MainProfilePic/` files). `gallery` entries
  are the `ProfileImages/` files.
- `expires_at` is a signed-URL expiry on a 15-minute boundary, 45 to 60 minutes
  away. Within one window the same URL is returned, so the app and the CDN can
  cache it. Refetch the profile when `expires_at` is near; do not guess.
- Hiding photos stops new access. A URL already issued stays valid until
  `expires_at`; nothing can recall a picture someone has already seen.

### Which tier a screen gets

| Surface | Tier |
| --- | --- |
| Deck, search, username lookup, bookmarks, blocked list | PUBLIC (even if the viewer is a friend) |
| Friend requests (either direction) and the profile opened from one | PUBLIC, never a gallery |
| Friends list, message list, chat header, friend profile | FRIEND |
| Bell notifications | FRIEND if currently friends, otherwise PUBLIC |
| Own profile | SELF |

### Result for every visibility case

First match wins. "Photo" means the owner has a ready main photo.

| # | Tier | Owner state | Viewer | `display_photo` | `gallery` |
| --- | --- | --- | --- | --- | --- |
| 1 | PUBLIC / FRIEND | avatar active with a valid avatar | anyone | `avatar` | absent |
| 2 | PUBLIC / FRIEND | no photo, no active avatar | anyone | `default` | absent |
| 3 | PUBLIC | photo, `public_photos_visible` false | anyone | `photo`, `blurred: true` | absent |
| 4 | PUBLIC | photo, `public_photos_visible` true | anyone | `photo`, `blurred: false` | absent |
| 5 | FRIEND | photo, all three of public / friends / grant off | friend | `photo`, `blurred: true` | absent |
| 6 | FRIEND | photo, `friends_photos_visible` true | any friend | `photo`, `blurred: false` | present |
| 7 | FRIEND | photo, grant from owner to this viewer | that friend only | `photo`, `blurred: false` | present |
| 8 | FRIEND | photo, `public_photos_visible` true | friend | `photo`, `blurred: false` | present |
| 9 | SELF | photo (even with the avatar active) | the owner | `photo`, `blurred: false` | present |
| 10 | SELF | no photo, avatar active | the owner | `avatar` | absent |

Anything unexpected (an unknown tier, a missing field, a deleted or hidden
owner, a missing sex, a failed query or a signing error) gives `default`.
Never a clear photo. Owners the database does not return to the caller (row
level security shows only the opposite sex and the caller) also give `default`.

Examples:

```
Row 1  { "display_photo": { "kind": "avatar", "avatar_key": "female4" } }

Row 2  { "display_photo": { "kind": "default" } }

Row 3  { "display_photo": { "kind": "photo", "photo_id": "11111111-...", "blurred": true,
           "urls": { "thumb": ".../MainProfilePic/11111111-.../blur_thumb.webp?Expires=...&Signature=...&Key-Pair-Id=...",
                     "card":  ".../MainProfilePic/11111111-.../blur_card.webp?..." },
           "expires_at": "2026-12-13T14:45:00Z" } }

Row 4  { "display_photo": { "kind": "photo", "photo_id": "11111111-...", "blurred": false,
           "urls": { "thumb": ".../MainProfilePic/11111111-.../clear_thumb.webp?...",
                     "card":  ".../clear_card.webp?...", "full": ".../clear_full.webp?..." },
           "expires_at": "2026-12-13T14:45:00Z" } }

Rows 6-9  { "display_photo": { ...as row 4... },
            "gallery": [
              { "kind": "photo", "photo_id": "11111111-...", "is_main": true,  "blurred": false,
                "urls": { "thumb": ".../ProfileImages/11111111-.../clear_thumb.webp?...", "card": "...", "full": "..." },
                "expires_at": "2026-12-13T14:45:00Z" },
              { "kind": "photo", "photo_id": "22222222-...", "is_main": false, "blurred": false, "urls": { ... },
                "expires_at": "2026-12-13T14:45:00Z" } ] }

Row 5  { "display_photo": { ...as row 3... } }          // no "gallery" key
```

### Server notes

- The only decision code is `photo_visibility.decide`; the URL builder takes the
  file prefix (`blur_` or `clear_`) from the decision, so a blurred decision
  cannot produce a clear key.
- Privacy fields are read live from `users`, `user_photos` and
  `photo_access_grants` (one query for a whole page of owners, plus one for
  galleries). `deck_view` is never used, so hiding photos takes effect at once.
- `sign_photo_url` keeps the parsed CloudFront key per cold start. A 20-card
  deck signs 40 URLs with at most one Secrets Manager call per key. Measured on
  a dev PC: 40 URLs in 57 ms on the first call (includes parsing the key) and
  23 ms afterwards. Lambda arm64 timings are to be read from the F2.7 latency
  check.


## Changed responses (story 16.F2.7)

Six public-tier endpoints now return the server-decided `display_photo` (shape
and cases in the section above). Every one of them stopped returning
`photo_url`, `chosen_profile_avatar` and any raw S3 key. **Old app builds read
those removed fields, so they show the default picture until the user updates;
this is accepted by the phase 16 PRD.** New builds render only `display_photo`.

Tier is chosen by the server (see "Which tier a screen gets"). A viewer who is
a friend of the card's owner still gets PUBLIC tier on these screens: a blurred
photo stays blurred on the deck and in search even for a friend. None of these
responses carries a `gallery`.

`display_photo` is read from the live `users` row, never from `deck_view`: when
a user hides their photos the next deck request already shows them blurred, no
`deck_view` refresh needed. The deck page itself (ordering, paging, cursor) is
unchanged; it now always joins the live `users` row (`deck_view dv JOIN users
uc`), for the page and for the pool count, so both count the same rows.

| Endpoint | Tier | Where `display_photo` is | Removed |
| --- | --- | --- | --- |
| `GET /v1/match/deck` | PUBLIC | each item of `results` | `photo_url`, `chosen_profile_avatar` |
| `POST /v1/match/search` | PUBLIC | each item of `results` | `photo_url`, `chosen_profile_avatar` |
| `GET /v1/bookmarks` | PUBLIC | each item of `bookmarks` | `photo_url`, `chosen_profile_avatar` |
| `GET /v1/blocks` | PUBLIC | each item of `blocks` | `photo_url` |
| `GET /v1/profiles?username=` | PUBLIC | top level of the object | `photo_url`, `chosen_profile_avatar` |
| `GET /v1/notifications` | FRIEND per actor who is currently a friend, otherwise PUBLIC | each item as `actor_display_photo` | `actor_photo_url` |

Examples (a user who hid photos: blurred; a user with an avatar; nobody found):

```
GET /v1/match/deck
{
  "results": [
    { "user_id": "cccccccc-0000-4000-8000-000000000001", "username": "zed", "age": 27,
      "first_name": "Z", "last_name": "E", "sex": "Female", "...": "...",
      "display_photo": { "kind": "photo", "photo_id": "11111111-1111-4111-8111-000000000001",
                         "blurred": true,
                         "urls": { "thumb": "https://d222.cloudfront.net/<h>/MainProfilePic/11111111-.../blur_thumb.webp?Expires=...&Signature=...&Key-Pair-Id=...",
                                   "card":  "https://d222.cloudfront.net/<h>/MainProfilePic/11111111-.../blur_card.webp?..." },
                         "expires_at": "2026-12-13T14:45:00Z" } },
    { "user_id": "cccccccc-0000-4000-8000-000000000002", "...": "...",
      "display_photo": { "kind": "avatar", "avatar_key": "female1" } },
    { "user_id": "cccccccc-0000-4000-8000-000000000003", "...": "...",
      "display_photo": { "kind": "default" } }
  ],
  "next_cursor": "..."
}
```

```
GET /v1/notifications            (the row's actor is a current friend, photos shared with friends)
[ { "notification_id": "...", "type": "friend_request_accepted", "actor_user_id": "cccccccc-...",
    "actor_first_name": "Z",
    "actor_display_photo": { "kind": "photo", "photo_id": "...", "blurred": false,
                             "urls": { "thumb": "...", "card": "...", "full": "..." },
                             "expires_at": "2026-12-13T14:45:00Z" },
    "room_id": null, "read_at": null, "created_at": "..." } ]
```

Notes for the client:

- `actor_display_photo` is `{ "kind": "default" }` when the actor is unknown or
  deleted, or when the lookup failed; the list itself never fails because of it.
- A user who sends a friend request (a non-friend) gets PUBLIC tier in the bell;
  after the request is accepted, the same actor resolves at FRIEND tier.
- A blocked user's `display_photo` in `GET /v1/blocks` is PUBLIC tier too.
- Friends list, profile by id and own profile were switched in story 16.F2.8
  (next section).

## Changed responses (story 16.F2.8)

Friends, profile by id and own profile now return the server-decided
`display_photo` (shapes and the ten visibility cases are in the
"`display_photo` and `gallery`" section). Like F2.7, the old fields are gone
(`photo_url`, `chosen_profile_avatar`); old app builds show the default picture
until the user updates. The server picks the tier from the relationship; the
client sends nothing.

| Endpoint | Tier | Where | Gallery | Removed |
| --- | --- | --- | --- | --- |
| `GET /v1/friends` | FRIEND | `display_photo` on each item of `friends` | never (open the profile for it) | `photo_url`, `chosen_profile_avatar` |
| `GET /v1/profiles/{userId}`, `"view": "full"` (friend) | FRIEND | `display_photo` | `gallery` when clear photos are allowed (rows 6-8) | `photo_url`, `chosen_profile_avatar` |
| `GET /v1/profiles/{userId}`, `"view": "request"` (pending request, either way) | PUBLIC | `display_photo` | never | `photo_url`, `chosen_profile_avatar` |
| `GET /v1/profiles/{userId}`, `"view": "deck"` (anyone else) | PUBLIC | `display_photo` | never | `photo_url`, `chosen_profile_avatar` |
| `GET /v1/profile/me` | SELF | `display_photo` | never (use `GET /v1/profile/gallery`) | `photo_url`, `chosen_profile_avatar` (now `avatar_key`) |

A blocked pair still gets `404 not_found` before any photo is read.

### GET /v1/profile/me: photo fields

The owner always gets their own ready main photo clear (SELF tier), even while
the avatar is active (row 9). The settings are returned so the app can draw its
own Menu and preview without a second call; when `avatar_active` is true the app
shows the avatar on its own surfaces itself.

```
200 {
  "user_id": "...", "first_name": "...", "...": "...",
  "display_photo": { "kind": "photo", "photo_id": "11111111-...", "blurred": false,
                     "urls": { "thumb": ".../MainProfilePic/11111111-.../clear_thumb.webp?...",
                               "card": "...", "full": "..." },
                     "expires_at": "2026-12-13T14:45:00Z" },
  "public_photos_visible": false,
  "friends_photos_visible": true,
  "avatar_key": "male3",
  "avatar_active": false
}
```

No photo and the avatar active: `"display_photo": { "kind": "avatar", "avatar_key": "male3" }`.
No photo and no active avatar: `{ "kind": "default" }`. `selfie_key` and
`profile_image_keys` are still returned to the owner only (the app's own
upload bookkeeping); no other user's response contains them.

### GET /v1/friends

```
200 { "friends": [
  { "user_id": "...", "first_name": "...", "photos_shared_by_me": true,
    "display_photo": { "kind": "photo", "photo_id": "...", "blurred": false,
                       "urls": { "thumb": "...", "card": "...", "full": "..." },
                       "expires_at": "2026-12-13T14:45:00Z" } },
  { "user_id": "...", "first_name": "...", "photos_shared_by_me": false,
    "display_photo": { "kind": "photo", "photo_id": "...", "blurred": true,
                       "urls": { "thumb": ".../blur_thumb.webp?...", "card": ".../blur_card.webp?..." },
                       "expires_at": "2026-12-13T14:45:00Z" } },
  { "user_id": "...", "first_name": "...", "photos_shared_by_me": false,
    "display_photo": { "kind": "avatar", "avatar_key": "female2" } }
] }
```

A friend gets a clear photo when the owner has friends-visible or public on, or
has granted this friend (rows 6-8); otherwise blurred (row 5).

### GET /v1/profiles/{userId}

```
view "full"    friend, owner shares with friends (row 6)
{ "view": "full", "user_id": "...", "first_name": "...", "phone_number": "...", "siblings": [ ... ],
  "display_photo": { "kind": "photo", "blurred": false, "urls": { "thumb": "...", "card": "...", "full": "..." }, "...": "..." },
  "gallery": [ { "kind": "photo", "photo_id": "...", "is_main": true, "blurred": false, "urls": { "...": "..." }, "expires_at": "..." },
               { "kind": "photo", "photo_id": "...", "is_main": false, "blurred": false, "urls": { "...": "..." }, "expires_at": "..." } ] }

view "full"    friend, owner shares with nobody (row 5): blurred and no "gallery" key
{ "view": "full", "...": "...", "display_photo": { "kind": "photo", "blurred": true, "urls": { "thumb": ".../blur_thumb.webp?...", "card": ".../blur_card.webp?..." }, "...": "..." } }

view "request" pending request, owner photos public (row 4): clear, never a gallery
{ "view": "request", "...": "...", "display_photo": { "kind": "photo", "blurred": false, "urls": { "...": "..." } } }

view "request" or "deck", photos not public (row 3): blurred
{ "view": "deck", "user_id": "...", "...": "...", "display_photo": { "kind": "photo", "blurred": true, "urls": { "thumb": "...", "card": "..." } } }

any view, avatar active (row 1) / no photo (row 2)
{ "display_photo": { "kind": "avatar", "avatar_key": "female2" } }      { "display_photo": { "kind": "default" } }
```

### Contract test

`infrastructure/src/tests/contract/test_photo_privacy_contract.py` drives the
real handlers and the real resolver for friends, the three profile views, the
username lookup, bookmarks and blocks over all 32 combinations of the owner's
toggles (public, friends, avatar active, grant, has a photo). Whenever the viewer
is not entitled to a clear photo, the response body must contain none of
`ProfileImages/`, `Incoming/`, `Selfie/` or `clear_`, and no `gallery` key. A
leak fails the build.

## Identity document (story 16.F3.2)

One identity document per user, uploaded as a PDF or a JPEG. It is stored in a
separate, private bucket and is never served back: no endpoint returns a URL, an
object key or the file. Later phases read it on the server (OCR, face match).
A new upload replaces the earlier document; the earlier file is removed with
every stored version.

**Upload flow the app follows**

1. `POST /v1/profile/identity-document` with the type and size of the file.
2. Send the returned form to S3 (multipart POST, same as the gallery: all
   `fields` first, `file` last). S3 rejects another content type or a file
   outside 1 KB to 10 MB.
3. `POST /v1/profile/identity-document/{documentId}/complete`. The server checks
   the size and the first bytes against the declared type before it accepts.
4. `GET /v1/profile/identity-document` any time to see `{ "status" }`.

### POST /v1/profile/identity-document

Request:

```json
{ "contentType": "application/pdf", "sizeBytes": 483201 }
```

- `contentType`: `application/pdf` or `image/jpeg`.
- `sizeBytes`: exact size of the file in bytes, 1024 to 10485760. `complete`
  rejects the file if the real size differs.

Response `201`:

```json
{
  "documentId": "7b0d3a52-6c1f-4f5e-9a35-0c1f7c1d2e11",
  "upload": {
    "url": "https://knotify-profile-validation-documents-dev-xxxx.s3.eu-central-1.amazonaws.com/",
    "fields": { "Content-Type": "application/pdf", "key": "...", "policy": "...", "x-amz-signature": "..." }
  },
  "minBytes": 1024,
  "maxBytes": 10485760,
  "expiresAt": "2026-12-13T10:05:00+00:00"
}
```

`upload` is the only URL this feature ever returns, and it is for writing. Send
the `fields` exactly as given. The form is valid for 5 minutes. Asking again
before `complete` discards the earlier unfinished upload (its `documentId` then
answers `404`).

Errors: `400 unsupported_content_type`, `400 invalid_size`, `400 invalid_json`,
`400 body_must_be_object`, `404 user_not_found`.

### POST /v1/profile/identity-document/{documentId}/complete

No body. Response `200`:

```json
{ "status": "uploaded" }
```

Calling it again for a finished document also answers `200 { "status": "uploaded" }`.
On success any earlier document of the user is deleted.

Errors:

| Status | `error` | Meaning |
| --- | --- | --- |
| 404 | `not_found` | Unknown id, or an id that belongs to another user |
| 409 | `upload_missing` | Nothing arrived in S3 yet; send the form, then call again |
| 422 | `invalid_document` | Size differs from `sizeBytes`, or the first bytes do not match the type (a renamed `.exe` sent as PDF). The file and the record are deleted; start again from step 1 |

### GET /v1/profile/identity-document

Response `200`, only the status:

```json
{ "status": "uploaded" }
```

`status` is `none` (never started), `pending` (a form was issued, no accepted
file yet) or `uploaded` (an accepted document exists; a replacement in progress
does not change this).

### Changed: POST /v1/profile/selfie

Returns `409` when the document is required and missing:

```json
{ "error": "document_required" }
```

This only happens when the server setting `require_identity_document` is on. It
is off by default and is switched on once the app version with the document step
(frontend 18.F3.1) is released, so older builds are not blocked. The app should
upload and complete the document before it asks for a selfie upload URL, and
treat `409 document_required` as "send the user back to the document step".
`POST /v1/profile/photos` is not affected.

## News (story 16.F5.2)

A mixed, fresh feed of article headlines for the Home screen. The server never
stores or returns the article text: each item is a title, a short snippet, the
source name, an image address (when the publisher gave one) and the link to the
publisher's page, which the app opens in the browser. Articles come from the
hourly ingest in `docs/NEWS_INGEST.md`.

### GET /v1/news

Query parameters:

| Name | Required | Rule |
|------|----------|------|
| `category` | yes | `kashmir` or `international`. |
| `seed` | no | 1 to 64 characters from `A-Z a-z 0-9 _ -`. Same seed, same order; a new seed, a new order. Left out on the first request, the server picks one and keeps it inside `next_cursor`. |
| `cursor` | no | The `next_cursor` of the previous page, passed back unchanged. Never build or read it; its format may change. |
| `limit` | no | 1 to 30, default 20. |

Response `200`:

```json
{
  "articles": [
    {
      "id": "9f2c0c1d5a7e4b3c8d6e1f0a2b3c4d5e",
      "title": "Snowfall expected in Gulmarg this week",
      "snippet": "Forecasters say the first heavy snowfall of the season ...",
      "source": "Greater Kashmir",
      "image_url": "https://example.com/images/gulmarg.jpg",
      "url": "https://example.com/news/gulmarg-snowfall",
      "published_at": "2026-12-13T08:15:00Z"
    }
  ],
  "next_cursor": "eyJ2IjoxLCJjIjoia2FzaG1pciIs..."
}
```

- `image_url` is `null` when the publisher gave no image (about half of the
  Kashmir sources). Show a placeholder.
- `next_cursor` is `null` on the last page. Stop asking then.
- `id` is stable for an article. Use it as the list key.

How the order is built:

1. Articles are grouped by age: under 6 hours, 6 to 24 hours, 24 to 48 hours.
   Groups keep that order, freshest first.
2. Inside a group the articles are shuffled with the seed.
3. Two neighbours never share a source when that can be avoided, also across a
   group boundary.
4. With fewer than 20 articles from the last 48 hours, articles up to 7 days old
   follow as a last group.

Scrolling rules the app can rely on:

- Pages of one scroll never repeat an article and never skip one. The cursor
  holds a snapshot time, and articles published after it are not part of that
  scroll; they appear when the app starts a new one.
- To refresh ("pull to refresh"), start again without a cursor and with a new
  seed. Keep the same seed only while following `next_cursor`.
- A cursor works for 24 hours. After that the answer is `400 cursor_expired`:
  start again without a cursor.
- A first page can be up to 5 minutes behind the publisher (the server keeps
  each category in memory for 5 minutes).

Errors (all `{ "error": "<code>" }`):

| Status | Code | When |
|--------|------|------|
| 400 | `invalid_category` | `category` missing or not one of the two values. |
| 400 | `invalid_limit` | `limit` is not a whole number from 1 to 30. |
| 400 | `invalid_seed` | `seed` is empty, longer than 64 characters or has other characters. |
| 400 | `invalid_cursor` | The cursor is damaged or edited, belongs to the other category, or `seed` differs from the seed inside it. |
| 400 | `cursor_expired` | The cursor is older than 24 hours. |
| 401 | (gateway) | No valid access token. |
| 503 | `news_unavailable` | The news table could not be read. Retry later. |

Examples:

```
GET /v1/news?category=kashmir&seed=a1b2c3&limit=20
GET /v1/news?category=kashmir&seed=a1b2c3&limit=20&cursor=<next_cursor from the page above>
GET /v1/news?category=international
```

## Reels (stories 16.F6.1, 16.F6.2, 16.F6.3)

A shuffled feed of short videos for the Reels tab. The server returns links and
text only, never video files. Today every item is a YouTube Short (ingested by
`reels_ingest`, see `docs/REELS.md`) or a hand-picked public Instagram reel
(added by the owner with `scripts/add_reel.py`), in the same item shape, so the
app switches on `source`.
The app never calls the YouTube API and never holds a channel list.

### GET /v1/reels

Query parameters:

| Name | Required | Rule |
|------|----------|------|
| `seed` | no | 1 to 64 characters from `A-Z a-z 0-9 _ -`. Same seed, same order; a new seed, a new order. Left out on the first request, the server picks one and keeps it inside `next_cursor`. |
| `cursor` | no | The `next_cursor` of the previous page, passed back unchanged. Never build or read it; its format may change. |
| `limit` | no | 1 to 20, default 10. |

Response `200`:

```json
{
  "reels": [
    {
      "id": "youtube#dQw4w9WgXcQ",
      "source": "youtube",
      "external_id": "dQw4w9WgXcQ",
      "permalink": "https://www.youtube.com/shorts/dQw4w9WgXcQ",
      "title": "Shikara ride on Dal Lake",
      "author_name": "Kashmir Vlogs",
      "author_url": "https://www.youtube.com/channel/UC1234567890abcdefghijkl",
      "published_at": "2026-12-13T08:15:00Z"
    }
  ],
  "next_cursor": "eyJ2IjoxLCJjIjoicmVlbHMiLC..."
}
```

- `id` is stable for a reel and unique across sources (`<source>#<external_id>`).
  Use it as the list key and for the device's seen-list. The server keeps no
  per-user state.
- `source` is `youtube` or `instagram`. For `youtube`, embed `external_id` with
  the YouTube player; `permalink` is the public address of the Short.
- For `instagram`, embed with Instagram's own embed: `external_id` is the post
  id and `permalink` is `https://www.instagram.com/reel/<external_id>/`, the
  address to give the embed (a WebView or the Instagram embed script) and to
  open in the Instagram app. The server never returns video files or embed HTML.
  Instagram's oEmbed gives no title or author, so an Instagram item's `title`
  is what the owner typed, or the placeholder `Instagram reel`, and
  `author_name`/`author_url` are the creator's `@user` and profile page, or the
  placeholders `Instagram` and `https://www.instagram.com/`. `published_at` is
  the day the owner added the reel. Treat the placeholders as "no title/author
  to show" rather than as real names.
- `next_cursor` is `null` on the last page. Stop asking then. An empty `reels`
  array with a `null` cursor means nothing is available (for example every
  source is switched off): show the empty state.
- A reel that is removed or expires while the user scrolls simply stops
  appearing; if that happens between two pages one reel may be skipped.

How the order is built:

1. Reels are grouped by age: under 3 days, 3 to 7 days, older (YouTube reels
   leave after 14 days; hand-picked ones stay until the owner removes them).
   Groups keep that order, newer first.
2. Inside a group the reels are shuffled with the seed.
3. Two neighbours never come from the same channel (`author_url`) when that can
   be avoided, also across a group boundary.

Scrolling rules the app can rely on:

- Pages of one scroll never repeat a reel. The cursor holds a snapshot time, and
  reels published or stored after it are not part of that scroll; they appear
  when the app starts a new one.
- To refresh, start again without a cursor and with a new seed. Keep the same
  seed only while following `next_cursor`.
- A cursor works for 24 hours. After that the answer is `400 cursor_expired`:
  start again without a cursor.
- A first page can be up to 5 minutes behind the table (the server keeps the
  reels in memory for 5 minutes).
- The owner can switch a source off for every app version (Terraform variable
  `reels_enabled_sources`); its reels then vanish from the feed with no release.

Errors (all `{ "error": "<code>" }`):

| Status | Code | When |
|--------|------|------|
| 400 | `invalid_limit` | `limit` is not a whole number from 1 to 20. |
| 400 | `invalid_seed` | `seed` is empty, longer than 64 characters or has other characters. |
| 400 | `invalid_cursor` | The cursor is damaged or edited, was not made by this endpoint, or `seed` differs from the seed inside it. |
| 400 | `cursor_expired` | The cursor is older than 24 hours. |
| 401 | (gateway) | No valid access token. |
| 503 | `reels_unavailable` | The reels table could not be read. Retry later. |

Examples:

```
GET /v1/reels
GET /v1/reels?seed=a1b2c3&limit=10
GET /v1/reels?seed=a1b2c3&limit=10&cursor=<next_cursor from the page above>
```

## Google sign-in (stories 16.F1.1-16.F1.3)

Google sign-in uses Cognito's hosted OAuth endpoints, not a REST endpoint of
ours. This section lists what the app needs. Background, Google Console steps
and the full linking rules are in `docs/GOOGLE_SIGN_IN.md`.

### App configuration

| Setting | Dev value |
|---------|-----------|
| Cognito domain (Terraform output `cognito_domain`) | `knotify-dev.auth.eu-central-1.amazoncognito.com` |
| User pool | `eu-central-1_LpNtSxYGJ` |
| App client | `knotify-dev-app` (public, no secret, PKCE) |
| Identity providers | `COGNITO` (email + password, unchanged) and `Google` |
| OAuth flow | authorization code (`code`) |
| Scopes | `openid email profile aws.cognito.signin.user.admin` |
| Callback URL | `knotify://callback/` |
| Sign-out URL | `knotify://signout/` |

Prod has no Google provider yet (`enable_google_idp = false`); the prod value
of `cognito_domain` is empty until then.

Google only supplies `email` and `email_verified`. Names, gender, birthday and
picture are never copied from Google: the user enters them in registration as
an email user does. A Google user's tokens carry the same claims
(`custom:profile_complete`, `custom:user_sex`) as an email user's.

### Sign-up error codes

The pre-sign-up trigger rejects some sign-ups. Cognito reports the rejection
as the message `PreSignUp failed with error <CODE>.` Match on `<CODE>`, not on
the whole sentence.

- For email sign-up (`signUp`) the message arrives in the thrown error
  (Cognito exception `UserLambdaValidationException`).
- For Google sign-in the hosted flow ends at the callback URL with the message
  in the `error_description` query parameter (URL-encoded).

Both delivery paths are the documented Cognito behaviour but have not yet been
seen on a real run; the first frontend test of each records what actually
arrives (see Active blockers in `context.md`).

| Code | When | Suggested app behaviour |
|------|------|-------------------------|
| `EMAIL_USES_GOOGLE` | Email sign-up with an address that already belongs to a Google account | "This email is registered with Google. Continue with Google." |
| `GOOGLE_EMAIL_NOT_VERIFIED` | Google says the address is not verified | Ask the user to verify the address with Google, or sign up with email |
| `GOOGLE_EMAIL_INVALID` | Google sent no usable email address | Generic "Google sign-in failed, try email sign-up" |
| `EMAIL_ACCOUNT_NOT_LINKABLE` | An email account with this address exists but cannot be linked safely (not verified, disabled, or more than one) | "An account with this email already exists. Log in with your password." |
| `SIGN_UP_UNAVAILABLE` | Temporary server problem during Google sign-up (fails closed on purpose) | "Something went wrong, try again in a moment." Retry is safe. |
| `UNSUPPORTED_SIGN_UP` | Any other provider or flow | Generic error; should never happen in the app |

Email sign-up is never refused because of a server problem: on a server error
the trigger lets the email sign-up through.

### First Google sign-in for an existing email account

When a person who already has a confirmed email account signs in with Google
for the first time, the backend links Google to that existing account (same
user id, profile, friends and chats). Cognito then fails that one sign-in. The
next attempt signs in to the existing account. The app retries automatically,
once (frontend story 18.F1.1).

The error text is reported as `Already found an entry for username` (AWS
re:Post), but it has NOT been confirmed on a real run yet. Until it is:

- match loosely (case-insensitive substring `already found an entry`);
- retry only once, and only for this error;
- log the exact text received on the first real test and record it in
  `context.md` and in the docstring of
  `infrastructure/src/functions/cognito_pre_sign_up/handler.py`.

### Account deletion

Unchanged for the app (`DELETE /v1/profile/me`). For a Google account, or an
email account linked to Google, deletion also removes the Google link, so the
same Google account can sign up again later as a new user.
