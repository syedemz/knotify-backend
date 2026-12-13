# Account deletion: files, rows and the orphan photo sweep

Story 16.F7.1 (implements S2 of `questions/account-deletion-data-wipe-prd.md`). The allowlist wipe of the old profile columns is NOT part of this story.

## What deleting an account removes

| Where | What | By |
|---|---|---|
| Both photo buckets and the document bucket | every version and delete marker under `<h>/` and `Incoming/<h>/` (`<h>` = sha256 of the user id) | `delete_user_files` Lambda, a task in both parallel cleanups (soft and purge-immediately) of the account-deletion state machine |
| `user_photos`, `identity_documents`, `photo_access_grants` (both directions) | all rows of the user | `soft_delete_aurora` (a hard purge cascades them anyway) |
| `users` | `selfie_key` and `profile_image_keys` cleared; `public_photos_visible`, `friends_photos_visible`, `avatar_active` set to false | `soft_delete_aurora` |

`delete_user_files` needs only the user id. It does not look up the user's sex (a folder missing from a bucket lists as empty), does not read the database and does not call Cognito, so it also works when the Cognito user is already gone. It runs with up to 3 retries (it is idempotent); a failure that survives them records `deletion_failed` like every other step. Running it for a user with no files succeeds.

The role `knotify-<env>-delete-user-files` holds `s3:ListBucketVersions` and `s3:DeleteObjectVersion` on the three buckets and nothing else. It cannot `GetObject` on the document bucket (a Terraform test proves it), and the document bucket policy is unchanged.

## Orphan photo sweep (`knotify-orphan-photo-sweep-<env>`)

Runs once a day. Looks in the two PHOTO buckets (never the document bucket) at folders of exactly these shapes:

- `<64 hex>/ProfileImages/<photo uuid>/...`
- `<64 hex>/MainProfilePic/<photo uuid>/...`
- `Incoming/<64 hex>/<photo uuid>.jpg`

A folder is deleted (every version) only if no `user_photos` row has that photo id AND every version in it is older than 1 day. Legacy keys, `Selfie/` and anything else are never touched.

**Dry run is the default.** Terraform variable `dry_run` of module `orphan_photo_sweep` is `true` in `environments/dev` and `environments/prod`. In a dry run the Lambda logs the counts (`orphan_photo_sweep_counts`, per bucket: folders seen, too new, orphan folders, orphan versions) and deletes nothing.

Safety limit: if one bucket has more orphan folders than `MAX_ORPHANS` (default 500) an applying run deletes nothing and fails, which raises the Errors alarm. This stops a wrong or empty database from wiping the buckets. Raise the limit only after reading the counts.

Metrics (namespace `Knotify/PhotoSweep`): `OrphanFolders`, `OrphanFoldersDeleted`. Alarms: `<function>-errors` (any failed run) and `<function>-orphans-found` (20 or more orphan folders in one run: deletion is leaving files behind).

### Running it by hand

```
aws lambda invoke --function-name knotify-orphan-photo-sweep-dev --payload '{"dry_run": true}' --cli-binary-format raw-in-base64-out out.json
aws logs tail /aws/lambda/knotify-orphan-photo-sweep-dev --since 5m
```

`{"dry_run": false}` in the payload deletes for that one run. To let the daily run delete, set `dry_run = false` in the module call and apply, after a dry run's counts look right.
