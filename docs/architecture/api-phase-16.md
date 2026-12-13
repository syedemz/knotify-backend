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
