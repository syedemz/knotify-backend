terraform {
  required_version = ">= 1.9.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.20"
    }
  }
}

# ---------------------------------------------------------------------------
# Data sources — used to construct portable ARN patterns without hardcoding
# partition, region, or account ID.
# ---------------------------------------------------------------------------

data "aws_partition" "current" {}
data "aws_region" "current" {}
data "aws_caller_identity" "current" {}

# ---------------------------------------------------------------------------
# Locals
# ---------------------------------------------------------------------------

locals {
  # Managed policy ARN for Lambda ENI attachment. Every role here attaches this
  # so the Lambda can run inside the project VPC.
  vpc_access_policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"

  # Shared ARN prefix used in all inline policy resource ARN patterns.
  sm_arn_prefix = "arn:${data.aws_partition.current.partition}:secretsmanager:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}"

  # Bucket ARNs used by the file-deletion roles (story 16.F7.1). The fallbacks
  # are exact-prefix patterns used only in isolated module tests where the
  # s3 / identity_documents modules are not wired.
  photo_bucket_arns = [
    var.male_photo_bucket_arn != "" ? var.male_photo_bucket_arn : "arn:aws:s3:::knotify-photos-male-*",
    var.female_photo_bucket_arn != "" ? var.female_photo_bucket_arn : "arn:aws:s3:::knotify-photos-female-*",
  ]
  delete_user_files_bucket_arns = concat(local.photo_bucket_arns, [
    var.identity_documents_bucket_arn != "" ? var.identity_documents_bucket_arn : "arn:aws:s3:::knotify-profile-validation-documents-*",
  ])
}

# ---------------------------------------------------------------------------
# Trust policy documents
# ---------------------------------------------------------------------------

# All Lambda roles share the same Lambda service trust policy.
data "aws_iam_policy_document" "lambda_assume_role" {
  statement {
    sid     = "LambdaAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

# Step Functions tasks use the states service principal.
data "aws_iam_policy_document" "states_assume_role" {
  statement {
    sid     = "StatesAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
  }
}

# ===========================================================================
# Role: db_migrator
#
# Runs yoyo migrations against the Aurora cluster and manages the app_user
# credential in Secrets Manager. Connects as the Aurora master user via the
# Aurora-managed Secrets Manager secret (no IAM DB auth needed).
# ===========================================================================

resource "aws_iam_role" "db_migrator" {
  name               = "knotify-${var.environment}-db-migrator"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "db_migrator_vpc_access" {
  role       = aws_iam_role.db_migrator.name
  policy_arn = local.vpc_access_policy_arn
}

# Allow reading whichever DB master secret is live for the current flag state.
# When use_supabase=false: aurora_master_user_secret_arn is non-empty,
#   supabase_master_user_secret_arn is "".
# When use_supabase=true: supabase_master_user_secret_arn is non-empty,
#   aurora_master_user_secret_arn is "".
# compact() filters the empty string so the policy gets exactly one ARN in its
# Resource list regardless of which flag state is active.
# WHY compact() rather than a conditional: the env-root passes
#   try(one(module.aurora[*].attr), "") so null is already coerced to ""; compact()
#   then eliminates the empty string. A bare [var.aurora_master_user_secret_arn]
#   would error with "Null value found in list" when count=0 even if compact() is
#   present, because compact() only filters empty strings, not nulls. The try()
#   upstream + compact() here together guarantee a valid single-element list for
#   any flag state. (Bug confirmed in the 2026-11-08 plan run, story 14.6.)
data "aws_iam_policy_document" "db_migrator_secrets" {
  statement {
    sid    = "ReadDbMasterSecret"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = compact([
      var.aurora_master_user_secret_arn,
      var.supabase_master_user_secret_arn,
    ])
  }
}

resource "aws_iam_role_policy" "db_migrator_secrets" {
  name   = "db-migrator-secrets"
  role   = aws_iam_role.db_migrator.name
  policy = data.aws_iam_policy_document.db_migrator_secrets.json
}

# Allow creating and updating the app_user credential post-migration.
# CreateSecret on first run; PutSecretValue + DescribeSecret on subsequent
# runs (brainstorm B2 — split 0007 fix). GetSecretValue added by story 14.14b:
# _set_once_role_secret_supabase() probes the secret before rotating.
data "aws_iam_policy_document" "db_migrator_app_user_credential" {
  statement {
    sid    = "ManageAppUserCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:CreateSecret",
      "secretsmanager:PutSecretValue",
      "secretsmanager:DescribeSecret",
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "db_migrator_app_user_credential" {
  name   = "db-migrator-app-user-credential"
  role   = aws_iam_role.db_migrator.name
  policy = data.aws_iam_policy_document.db_migrator_app_user_credential.json
}

# ===========================================================================
# Role: cognito_trigger
#
# Handles PostConfirmation Cognito events. Reads the app_user credential to
# open a DB connection and insert the new user row.
# Cognito-side invoke permission (aws_lambda_permission) is intentionally NOT
# created here — it ships with phase 4 story 4.3 (brainstorm N1).
# ===========================================================================

resource "aws_iam_role" "cognito_trigger" {
  name               = "knotify-${var.environment}-cognito-trigger"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "cognito_trigger_vpc_access" {
  role       = aws_iam_role.cognito_trigger.name
  policy_arn = local.vpc_access_policy_arn
}

# Allow reading the app_user credential so the handler can connect to Aurora
# as app_user after confirmation.
data "aws_iam_policy_document" "cognito_trigger_app_user_credential" {
  statement {
    sid    = "ReadAppUserCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "cognito_trigger_app_user_credential" {
  name   = "cognito-trigger-app-user-credential"
  role   = aws_iam_role.cognito_trigger.name
  policy = data.aws_iam_policy_document.cognito_trigger_app_user_credential.json
}

# ===========================================================================
# Role: aurora_reader
#
# For Lambdas that read from Aurora (phases 6–9).
# Trust policy + VPC access only; per-action DB policies ship with the
# consuming phase (AC bullet 5).
# ===========================================================================

resource "aws_iam_role" "aurora_reader" {
  name               = "knotify-${var.environment}-aurora-reader"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "aurora_reader_vpc_access" {
  role       = aws_iam_role.aurora_reader.name
  policy_arn = local.vpc_access_policy_arn
}

# ===========================================================================
# Role: aurora_writer
#
# For Lambdas that write to Aurora (phases 6–9): profile, friends, bookmarks.
# Trust policy + VPC access + app_user credential read.
# The app_user credential is required so domain Lambdas can open a DB
# connection as app_user (same pattern as cognito_trigger).
# ===========================================================================

resource "aws_iam_role" "aurora_writer" {
  name               = "knotify-${var.environment}-aurora-writer"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "aurora_writer_vpc_access" {
  role       = aws_iam_role.aurora_writer.name
  policy_arn = local.vpc_access_policy_arn
}

# Allow reading the app_user credential so domain Lambdas can connect to Aurora.
data "aws_iam_policy_document" "aurora_writer_app_user_credential" {
  statement {
    sid    = "ReadAppUserCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "aurora_writer_app_user_credential" {
  name   = "aurora-writer-app-user-credential"
  role   = aws_iam_role.aurora_writer.name
  policy = data.aws_iam_policy_document.aurora_writer_app_user_credential.json
}

# Allow the profile Lambda (aurora_writer role) to set the custom:profile_complete
# Cognito attribute after a successful profile-completion flip (story 7.0b).
# ListUsers (phase 16 F1.1) resolves the sub to the Cognito username first: a
# Google account's username is Google_<id>, not the sub. ListUsers is a
# pool-level action, so it is scoped to the same user pool ARN.
# Scoped to the specific user pool ARN — not "*" — per least-privilege principle.
# The default "" value is used in the IAM unit tests (which mock the cognito module);
# the real ARN is plumbed from module.cognito.user_pool_arn in each env root module.
data "aws_iam_policy_document" "aurora_writer_cognito_profile_complete" {
  statement {
    sid    = "CognitoSetProfileCompleteAttribute"
    effect = "Allow"
    actions = [
      "cognito-idp:AdminUpdateUserAttributes",
      "cognito-idp:ListUsers",
    ]
    resources = [
      var.cognito_user_pool_arn != "" ? var.cognito_user_pool_arn : "arn:aws:cognito-idp:*:*:userpool/*",
    ]
  }
}

resource "aws_iam_role_policy" "aurora_writer_cognito_profile_complete" {
  name   = "aurora-writer-cognito-profile-complete"
  role   = aws_iam_role.aurora_writer.name
  policy = data.aws_iam_policy_document.aurora_writer_cognito_profile_complete.json
}

# ===========================================================================
# Role: dynamodb_chat_writer
#
# For the chat-message Lambda that writes to the DynamoDB chat table (phase 6).
# Trust policy + VPC access only; per-action policies ship with the consuming phase.
# ===========================================================================

resource "aws_iam_role" "dynamodb_chat_writer" {
  name               = "knotify-${var.environment}-dynamodb-chat-writer"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "dynamodb_chat_writer_vpc_access" {
  role       = aws_iam_role.dynamodb_chat_writer.name
  policy_arn = local.vpc_access_policy_arn
}

# ===========================================================================
# Role: dynamodb_notifications_writer
#
# For the notifications Lambda that writes to the DynamoDB notifications table
# (phase 6). Trust policy + VPC access only; per-action policies ship later.
# ===========================================================================

resource "aws_iam_role" "dynamodb_notifications_writer" {
  name               = "knotify-${var.environment}-dynamodb-notifications-writer"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "dynamodb_notifications_writer_vpc_access" {
  role       = aws_iam_role.dynamodb_notifications_writer.name
  policy_arn = local.vpc_access_policy_arn
}

# ===========================================================================
# Role: blocks_writer
#
# For the knotify-blocks Lambda (phase 6 story 6.4).
# Needs Aurora app-user access (same as aurora_writer) PLUS DynamoDB UpdateItem
# on the ChatRooms table to deactivate/reactivate chat rooms on block/unblock.
# The DynamoDB action is scoped to the ChatRooms table only — no other tables.
# ===========================================================================

resource "aws_iam_role" "blocks_writer" {
  name               = "knotify-${var.environment}-blocks-writer"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "blocks_writer_vpc_access" {
  role       = aws_iam_role.blocks_writer.name
  policy_arn = local.vpc_access_policy_arn
}

# Allow reading the app_user credential so the blocks Lambda can connect to Aurora.
data "aws_iam_policy_document" "blocks_writer_app_user_credential" {
  statement {
    sid    = "ReadAppUserCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "blocks_writer_app_user_credential" {
  name   = "blocks-writer-app-user-credential"
  role   = aws_iam_role.blocks_writer.name
  policy = data.aws_iam_policy_document.blocks_writer_app_user_credential.json
}

# Allow DynamoDB UpdateItem on the ChatRooms table ONLY.
# No other DynamoDB actions and no other tables — least-privilege per codingprinciples.md.
# Table ARN sourced from var.chat_rooms_table_arn (story 8.9 AC-2: must not be
# hardcoded; default wildcard fallback is used only in isolated unit tests where
# the dynamodb module is not wired).
data "aws_iam_policy_document" "blocks_writer_dynamodb" {
  statement {
    sid    = "ChatRoomsUpdateItem"
    effect = "Allow"
    actions = [
      "dynamodb:UpdateItem",
    ]
    resources = [
      var.chat_rooms_table_arn != "" ? var.chat_rooms_table_arn : "arn:aws:dynamodb:*:*:table/ChatRooms",
    ]
  }
}

resource "aws_iam_role_policy" "blocks_writer_dynamodb" {
  name   = "blocks-writer-dynamodb"
  role   = aws_iam_role.blocks_writer.name
  policy = data.aws_iam_policy_document.blocks_writer_dynamodb.json
}

# ===========================================================================
# Role: friends_writer
#
# For the knotify-friends Lambda (phase 6 story 6.2, extended by story 8.9b).
# Needs Aurora app-user access (same as aurora_writer) PLUS DynamoDB UpdateItem
# on the ChatRooms table to flip friendship_active on accept and unfriend.
# The DynamoDB action is scoped to the ChatRooms table only — no other tables.
# Mirrors the blocks_writer pattern exactly (story 8.9 precedent).
# ===========================================================================

resource "aws_iam_role" "friends_writer" {
  name               = "knotify-${var.environment}-friends-writer"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "friends_writer_vpc_access" {
  role       = aws_iam_role.friends_writer.name
  policy_arn = local.vpc_access_policy_arn
}

# Allow reading the app_user credential so the friends Lambda can connect to Aurora.
data "aws_iam_policy_document" "friends_writer_app_user_credential" {
  statement {
    sid    = "ReadAppUserCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "friends_writer_app_user_credential" {
  name   = "friends-writer-app-user-credential"
  role   = aws_iam_role.friends_writer.name
  policy = data.aws_iam_policy_document.friends_writer_app_user_credential.json
}

# Allow DynamoDB UpdateItem on the ChatRooms table ONLY.
# No other DynamoDB actions and no other tables — least-privilege per codingprinciples.md.
# Table ARN sourced from var.chat_rooms_table_arn (story 8.9b AC-2: must not be
# hardcoded; default wildcard fallback is used only in isolated unit tests where
# the dynamodb module is not wired).
data "aws_iam_policy_document" "friends_writer_dynamodb" {
  statement {
    sid    = "ChatRoomsUpdateItem"
    effect = "Allow"
    actions = [
      "dynamodb:UpdateItem",
    ]
    resources = [
      var.chat_rooms_table_arn != "" ? var.chat_rooms_table_arn : "arn:aws:dynamodb:*:*:table/ChatRooms",
    ]
  }
}

resource "aws_iam_role_policy" "friends_writer_dynamodb" {
  name   = "friends-writer-dynamodb"
  role   = aws_iam_role.friends_writer.name
  policy = data.aws_iam_policy_document.friends_writer_dynamodb.json
}

# Allow DynamoDB PutItem on the Notifications table ONLY (FR-5).
# Kept separate from friends_writer_dynamodb (ChatRooms-only) so reviewers
# see the scope expansion as its own diff and the two grants remain narrowly
# scoped: ChatRooms→UpdateItem, Notifications→PutItem.
data "aws_iam_policy_document" "friends_writer_notifications" {
  statement {
    sid    = "NotificationsPutItem"
    effect = "Allow"
    actions = [
      "dynamodb:PutItem",
    ]
    resources = [
      var.notifications_table_arn != "" ? var.notifications_table_arn : "arn:aws:dynamodb:*:*:table/Notifications",
    ]
  }
}

resource "aws_iam_role_policy" "friends_writer_notifications" {
  name   = "friends-writer-notifications"
  role   = aws_iam_role.friends_writer.name
  policy = data.aws_iam_policy_document.friends_writer_notifications.json
}

# ===========================================================================
# Role: stepfn_task
#
# For Step Functions state machine tasks (phase 8–9 orchestration flows).
# Trust principal is states.amazonaws.com, not lambda.amazonaws.com.
# AWSLambdaVPCAccessExecutionRole is still attached so any Lambda invoked by
# this state machine can attach ENIs if needed.
# Trust policy + VPC access only; per-action policies ship with the consuming phase.
# ===========================================================================

resource "aws_iam_role" "stepfn_task" {
  name               = "knotify-${var.environment}-stepfn-task"
  assume_role_policy = data.aws_iam_policy_document.states_assume_role.json
}

resource "aws_iam_role_policy_attachment" "stepfn_task_vpc_access" {
  role       = aws_iam_role.stepfn_task.name
  policy_arn = local.vpc_access_policy_arn
}

# ===========================================================================
# Role: aurora_reader_match
#
# For the knotify-match Lambda (phase 7).
# Reads from Aurora via the app_user credential (same app_user connection
# pattern as aurora_writer — app_user has SELECT on users and deck_view).
# No DynamoDB, no write access.
# ===========================================================================

resource "aws_iam_role" "aurora_reader_match" {
  name               = "knotify-${var.environment}-aurora-reader-match"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "aurora_reader_match_vpc_access" {
  role       = aws_iam_role.aurora_reader_match.name
  policy_arn = local.vpc_access_policy_arn
}

# Allow reading the app_user credential so the match Lambda can connect to Aurora.
# Scoped to the knotify-<env>-app-user-credential wildcard (matches the
# Secrets Manager secret name pattern used by the db_migrator on first run).
data "aws_iam_policy_document" "aurora_reader_match_app_user_credential" {
  statement {
    sid    = "ReadAppUserCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "aurora_reader_match_app_user_credential" {
  name   = "aurora-reader-match-app-user-credential"
  role   = aws_iam_role.aurora_reader_match.name
  policy = data.aws_iam_policy_document.aurora_reader_match_app_user_credential.json
}

# ===========================================================================
# Role: aurora_writer — lambda:InvokeFunction on refresh_deck_view (story 7.4)
#
# The profile Lambda (aurora_writer role) async-invokes the refresh Lambda
# after a profile_complete_verified false→true flip commits.  Scoped to the
# refresh Lambda's function ARN — not "*" — per least-privilege principle.
# Default "" ARN value is used in unit tests (refresh module not yet created).
# ===========================================================================

data "aws_iam_policy_document" "aurora_writer_invoke_refresh" {
  statement {
    sid    = "InvokeRefreshDeckViewLambda"
    effect = "Allow"
    actions = [
      "lambda:InvokeFunction",
    ]
    resources = [
      var.refresh_lambda_arn != "" ? var.refresh_lambda_arn : "arn:aws:lambda:*:*:function:knotify-refresh-deck-view-*",
    ]
  }
}

resource "aws_iam_role_policy" "aurora_writer_invoke_refresh" {
  name   = "aurora-writer-invoke-refresh"
  role   = aws_iam_role.aurora_writer.name
  policy = data.aws_iam_policy_document.aurora_writer_invoke_refresh.json
}

# ---------------------------------------------------------------------------
# Role: aurora_writer — lambda:InvokeFunction on knotify-photos (story 16.F2.4)
#
# PATCH /v1/profile/me imports legacy profile_image_keys by invoking the
# knotify-photos Lambda asynchronously (one event per key). Scoped to that one
# function; the ARN is built from the deterministic function name, as for the
# photos_writer self-invoke below.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "aurora_writer_invoke_photos" {
  statement {
    sid    = "InvokePhotosLambdaForLegacyImport"
    effect = "Allow"
    actions = [
      "lambda:InvokeFunction",
    ]
    resources = [
      "arn:${data.aws_partition.current.partition}:lambda:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:function:knotify-photos-${var.environment}",
    ]
  }
}

resource "aws_iam_role_policy" "aurora_writer_invoke_photos" {
  name   = "aurora-writer-invoke-photos"
  role   = aws_iam_role.aurora_writer.name
  policy = data.aws_iam_policy_document.aurora_writer_invoke_photos.json
}

# ---------------------------------------------------------------------------
# Role: aurora_writer — S3 HeadObject on the photo buckets
#
# PATCH /v1/profile/me validates profile_image_keys / selfie_key with
# s3:HeadObject, which IAM authorises via s3:GetObject. s3:ListBucket on the
# bucket ARNs makes S3 answer 404 (not 403) for a missing key, so the handler
# can tell "not uploaded" from "no permission". Scoped to the two photo
# buckets only; no write or delete.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "aurora_writer_photo_buckets_head" {
  statement {
    sid    = "HeadObjectPhotoBuckets"
    effect = "Allow"
    actions = [
      "s3:GetObject",
    ]
    resources = [
      var.male_photo_bucket_arn != "" ? "${var.male_photo_bucket_arn}/*" : "arn:aws:s3:::knotify-photos-male-*/*",
      var.female_photo_bucket_arn != "" ? "${var.female_photo_bucket_arn}/*" : "arn:aws:s3:::knotify-photos-female-*/*",
    ]
  }

  statement {
    sid    = "ListPhotoBucketsFor404Semantics"
    effect = "Allow"
    actions = [
      "s3:ListBucket",
    ]
    resources = [
      var.male_photo_bucket_arn != "" ? var.male_photo_bucket_arn : "arn:aws:s3:::knotify-photos-male-*",
      var.female_photo_bucket_arn != "" ? var.female_photo_bucket_arn : "arn:aws:s3:::knotify-photos-female-*",
    ]
  }
}

resource "aws_iam_role_policy" "aurora_writer_photo_buckets_head" {
  name   = "aurora-writer-photo-buckets-head"
  role   = aws_iam_role.aurora_writer.name
  policy = data.aws_iam_policy_document.aurora_writer_photo_buckets_head.json
}

# ===========================================================================
# Role: aurora_refresh_lambda
#
# For the knotify-refresh-deck-view Lambda (story 7.4).
# Connects to Aurora as the aurora_refresh role using the dedicated
# knotify-<env>-aurora-refresh-credential Secrets Manager secret.
# Does NOT use the app_user credential — isolated surface per design.
#
# KMS: the project uses the default AWS-managed Secrets Manager KMS key
# (aws/secretsmanager), so no explicit kms:Decrypt statement is required —
# the default key policy grants Decrypt to the secret's resource-based policy
# and the IAM principal automatically. Mirroring aurora_reader_match which
# also has no explicit kms:Decrypt statement (story 7.0 precedent).
# ===========================================================================

resource "aws_iam_role" "aurora_refresh_lambda" {
  name               = "knotify-${var.environment}-aurora-refresh-lambda"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "aurora_refresh_lambda_vpc_access" {
  role       = aws_iam_role.aurora_refresh_lambda.name
  policy_arn = local.vpc_access_policy_arn
}

# Allow reading the aurora_refresh credential so the refresh Lambda can connect
# to Aurora as aurora_refresh (NOT as app_user).
data "aws_iam_policy_document" "aurora_refresh_lambda_credential" {
  statement {
    sid    = "ReadAuroraRefreshCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-aurora-refresh-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "aurora_refresh_lambda_credential" {
  name   = "aurora-refresh-lambda-credential"
  role   = aws_iam_role.aurora_refresh_lambda.name
  policy = data.aws_iam_policy_document.aurora_refresh_lambda_credential.json
}

# Also allow the db_migrator to write (create/update) the aurora-refresh
# credential secret. The db_migrator IAM role is extended in the same module
# rather than opening a separate policy attachment. GetSecretValue added by
# story 14.14b: _set_once_role_secret_supabase() probes the secret before rotating.
data "aws_iam_policy_document" "db_migrator_aurora_refresh_credential" {
  statement {
    sid    = "ManageAuroraRefreshCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:CreateSecret",
      "secretsmanager:PutSecretValue",
      "secretsmanager:DescribeSecret",
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-aurora-refresh-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "db_migrator_aurora_refresh_credential" {
  name   = "db-migrator-aurora-refresh-credential"
  role   = aws_iam_role.db_migrator.name
  policy = data.aws_iam_policy_document.db_migrator_aurora_refresh_credential.json
}

# ===========================================================================
# Role: chat_resolver
#
# For the knotify-chat-resolver AppSync Lambda resolver (phase 8 story 8.0).
# Connects to Aurora as app_user via the app_user_credential.
# Has scoped DynamoDB permissions on the five chat domain tables:
#   ChatRooms, ChatRoomMembership, ChatMessages, MessageReads, Notifications.
# Table ARNs are sourced from module.dynamodb outputs; default "" is used in
# unit tests (dynamodb module not yet created).
#
# Actions granted match the chat resolver's access pattern:
#   GetItem        — membership checks, room lookups, read-receipt reads
#   PutItem        — new chat room creation, new message creation
#   UpdateItem     — last_message_* on ChatRooms, MessageReads upsert
#   Query          — messages-by-room, membership-by-user pagination
#   BatchGetItem   — bulk room fetch (listMyRooms)
#   TransactWriteItems — atomic multi-table writes (createOrGetRoom, sendMessage)
#
# Trust principals: lambda.amazonaws.com (Lambda execution) AND
# appsync.amazonaws.com (AppSync DynamoDB datasource service role). The dev
# environment passes this role as `dynamodb_role_arn` into the appsync module,
# which assigns it as `service_role_arn` on the chat-domain DDB datasources
# (ChatRoomsDS, ChatRoomMembershipDS, ChatMessagesDS, MessageReadsDS,
# NotificationsDS). Without the appsync trust, every pipeline resolver that
# touches a DDB datasource — including the membership check on
# Subscription.onMessageInRoom — returns Unauthorized at subscribe time,
# silently breaking real-time chat delivery (discovered 2026-06-22 by
# scripts/probe_phase9.py).
# ===========================================================================

data "aws_iam_policy_document" "chat_resolver_assume_role" {
  statement {
    sid     = "LambdaAndAppSyncAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com", "appsync.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "chat_resolver" {
  name               = "knotify-${var.environment}-chat-resolver"
  assume_role_policy = data.aws_iam_policy_document.chat_resolver_assume_role.json
}

resource "aws_iam_role_policy_attachment" "chat_resolver_vpc_access" {
  role       = aws_iam_role.chat_resolver.name
  policy_arn = local.vpc_access_policy_arn
}

# Allow reading the app_user credential so the chat resolver can connect to Aurora.
# Scoped to the knotify-<env>-app-user-credential wildcard (matches the
# Secrets Manager secret name pattern used by the db_migrator on first run).
data "aws_iam_policy_document" "chat_resolver_app_user_credential" {
  statement {
    sid    = "ReadAppUserCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "chat_resolver_app_user_credential" {
  name   = "chat-resolver-app-user-credential"
  role   = aws_iam_role.chat_resolver.name
  policy = data.aws_iam_policy_document.chat_resolver_app_user_credential.json
}

# Scoped DynamoDB permissions on the five chat domain tables.
# Table ARNs sourced from module.dynamodb outputs (var.*_table_arn) so the
# policy is portable across environments and avoids hardcoded ARN strings.
# Default "" fallback is a wildcard pattern used only in IAM unit tests.
data "aws_iam_policy_document" "chat_resolver_dynamodb" {
  statement {
    sid    = "ChatTableReadWrite"
    effect = "Allow"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:Query",
      "dynamodb:BatchGetItem",
      "dynamodb:TransactWriteItems",
    ]
    resources = [
      var.chat_rooms_table_arn != "" ? var.chat_rooms_table_arn : "arn:aws:dynamodb:*:*:table/ChatRooms",
      var.chat_room_membership_table_arn != "" ? var.chat_room_membership_table_arn : "arn:aws:dynamodb:*:*:table/ChatRoomMembership",
      var.chat_messages_table_arn != "" ? var.chat_messages_table_arn : "arn:aws:dynamodb:*:*:table/ChatMessages",
      var.message_reads_table_arn != "" ? var.message_reads_table_arn : "arn:aws:dynamodb:*:*:table/MessageReads",
      var.notifications_table_arn != "" ? var.notifications_table_arn : "arn:aws:dynamodb:*:*:table/Notifications",
    ]
  }
}

resource "aws_iam_role_policy" "chat_resolver_dynamodb" {
  name   = "chat-resolver-dynamodb"
  role   = aws_iam_role.chat_resolver.name
  policy = data.aws_iam_policy_document.chat_resolver_dynamodb.json
}

# ===========================================================================
# Role: appsync_logs
#
# Grants AppSync the permission to push execution logs to CloudWatch Logs.
# Trust principal is appsync.amazonaws.com (not lambda.amazonaws.com).
# Managed policy AWSAppSyncPushToCloudWatchLogs is the AWS-published policy
# for this purpose — no custom inline policy needed.
# This role ARN is passed into aws_appsync_graphql_api.log_config
# .cloudwatch_logs_role_arn in the appsync module (story 8.1).
# ===========================================================================

data "aws_iam_policy_document" "appsync_assume_role" {
  statement {
    sid     = "AppSyncAssumeRole"
    effect  = "Allow"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["appsync.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "appsync_logs" {
  name               = "knotify-${var.environment}-appsync-logs"
  assume_role_policy = data.aws_iam_policy_document.appsync_assume_role.json
}

resource "aws_iam_role_policy_attachment" "appsync_logs_cloudwatch" {
  role       = aws_iam_role.appsync_logs.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSAppSyncPushToCloudWatchLogs"
}

# ===========================================================================
# Role: appsync_chat_resolver_invoke
#
# Grants AppSync the permission to invoke the chat_resolver Lambda function.
# Trust principal is appsync.amazonaws.com.
# Inline policy grants lambda:InvokeFunction scoped to the exact Lambda ARN
# supplied from module.chat_resolver.lambda_arn in the root modules.
# This role is registered as the service_role_arn on the chat_resolver_ds
# AWS_LAMBDA datasource in the appsync module (story 8.1).
# Default "" ARN value is used in IAM unit tests (chat_resolver module not
# yet wired when running isolated module tests).
# ===========================================================================

resource "aws_iam_role" "appsync_chat_resolver_invoke" {
  name               = "knotify-${var.environment}-appsync-chat-resolver-invoke"
  assume_role_policy = data.aws_iam_policy_document.appsync_assume_role.json
}

data "aws_iam_policy_document" "appsync_chat_resolver_invoke_lambda" {
  statement {
    sid    = "InvokeChatResolverLambda"
    effect = "Allow"
    actions = [
      "lambda:InvokeFunction",
    ]
    resources = [
      var.chat_resolver_lambda_arn != "" ? var.chat_resolver_lambda_arn : "arn:aws:lambda:*:*:function:knotify-chat-resolver-*",
    ]
  }
}

resource "aws_iam_role_policy" "appsync_chat_resolver_invoke_lambda" {
  name   = "appsync-chat-resolver-invoke-lambda"
  role   = aws_iam_role.appsync_chat_resolver_invoke.name
  policy = data.aws_iam_policy_document.appsync_chat_resolver_invoke_lambda.json
}

# ===========================================================================
# Role: room_state_publisher
#
# For the room_state_publisher Lambda (story 8.9a).
# Consumes the ChatRooms DynamoDB Stream and publishes AppSync mutations via
# SigV4 (IAM auth mode).
#
# OUTSIDE the VPC: AppSync HTTPS is reachable via public DNS; no VPC endpoint
# or ENI attachment needed (same rationale as hotfix #106 lesson).
# No VPC access policy attached — this role does NOT run in a VPC.
#
# DynamoDB stream actions scoped to the ChatRooms stream ARN only:
#   dynamodb:DescribeStream + GetRecords + GetShardIterator + ListStreams
#
# AppSync actions scoped to the exact publish-mutation field ARNs:
#   appsync:GraphQL on ${appsync_api_arn}/types/Mutation/fields/_publishRoomDeactivated
#   appsync:GraphQL on ${appsync_api_arn}/types/Mutation/fields/_publishRoomReactivated
#   NOT a wildcard on the entire API — least-privilege per codingprinciples.md.
# ===========================================================================

resource "aws_iam_role" "room_state_publisher" {
  name               = "knotify-${var.environment}-room-state-publisher"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — creates log group and can write CloudWatch logs.
# The managed AWSLambdaBasicExecutionRole is used instead of VPC access because
# this Lambda runs OUTSIDE the VPC (no ENI attachment needed).
resource "aws_iam_role_policy_attachment" "room_state_publisher_basic_execution" {
  role       = aws_iam_role.room_state_publisher.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# DynamoDB stream read actions — scoped to the ChatRooms stream ARN.
# These four actions are exactly what a Lambda ESM consumer needs to read
# a DynamoDB stream: DescribeStream + GetRecords + GetShardIterator + ListStreams.
data "aws_iam_policy_document" "room_state_publisher_dynamodb_stream" {
  statement {
    sid    = "ChatRoomsStreamRead"
    effect = "Allow"
    actions = [
      "dynamodb:DescribeStream",
      "dynamodb:GetRecords",
      "dynamodb:GetShardIterator",
      "dynamodb:ListStreams",
    ]
    resources = [
      var.chat_rooms_stream_arn != "" ? var.chat_rooms_stream_arn : "arn:aws:dynamodb:*:*:table/ChatRooms/stream/*",
    ]
  }
}

resource "aws_iam_role_policy" "room_state_publisher_dynamodb_stream" {
  name   = "room-state-publisher-dynamodb-stream"
  role   = aws_iam_role.room_state_publisher.name
  policy = data.aws_iam_policy_document.room_state_publisher_dynamodb_stream.json
}

# AppSync GraphQL publish — scoped to the two backend-only publish mutation
# field ARNs.  NOT a wildcard on ${appsync_api_arn}/* — codingprinciples.md
# forbids wildcard Resource on any committed IAM policy.
# Field ARN format: ${api_arn}/types/Mutation/fields/${field_name}
data "aws_iam_policy_document" "room_state_publisher_appsync" {
  statement {
    sid    = "AppSyncPublishRoomState"
    effect = "Allow"
    actions = [
      "appsync:GraphQL",
    ]
    resources = var.appsync_api_arn != "" ? [
      "${var.appsync_api_arn}/types/Mutation/fields/_publishRoomDeactivated",
      "${var.appsync_api_arn}/types/Mutation/fields/_publishRoomReactivated",
      ] : [
      "arn:aws:appsync:*:*:apis/*/types/Mutation/fields/_publishRoomDeactivated",
      "arn:aws:appsync:*:*:apis/*/types/Mutation/fields/_publishRoomReactivated",
    ]
  }
}

resource "aws_iam_role_policy" "room_state_publisher_appsync" {
  name   = "room-state-publisher-appsync"
  role   = aws_iam_role.room_state_publisher.name
  policy = data.aws_iam_policy_document.room_state_publisher_appsync.json
}

# ===========================================================================
# Role: notifications_publisher
#
# For the notifications_publisher Lambda (story 8.9c).
# Consumes the Notifications DynamoDB Stream and publishes AppSync mutations
# via SigV4 (IAM auth mode).
#
# OUTSIDE the VPC: AppSync HTTPS is reachable via public DNS; no VPC endpoint
# or ENI attachment needed (same rationale as room_state_publisher hotfix #106
# lesson).
# No VPC access policy attached — this role does NOT run in a VPC.
#
# DynamoDB stream actions scoped to the Notifications stream ARN only:
#   dynamodb:DescribeStream + GetRecords + GetShardIterator + ListStreams
#
# AppSync actions scoped to the exact publish-mutation field ARNs:
#   appsync:GraphQL on ${appsync_api_arn}/types/Mutation/fields/publishNotification
#   appsync:GraphQL on ${appsync_api_arn}/types/Mutation/fields/_publishFriendRequestUpdated
#   NOT a wildcard on the entire API — least-privilege per codingprinciples.md.
# ===========================================================================

resource "aws_iam_role" "notifications_publisher" {
  name               = "knotify-${var.environment}-notifications-publisher"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — creates log group and can write CloudWatch logs.
# The managed AWSLambdaBasicExecutionRole is used instead of VPC access because
# this Lambda runs OUTSIDE the VPC (no ENI attachment needed).
resource "aws_iam_role_policy_attachment" "notifications_publisher_basic_execution" {
  role       = aws_iam_role.notifications_publisher.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# DynamoDB stream read actions — scoped to the Notifications stream ARN.
# These four actions are exactly what a Lambda ESM consumer needs to read
# a DynamoDB stream: DescribeStream + GetRecords + GetShardIterator + ListStreams.
data "aws_iam_policy_document" "notifications_publisher_dynamodb_stream" {
  statement {
    sid    = "NotificationsStreamRead"
    effect = "Allow"
    actions = [
      "dynamodb:DescribeStream",
      "dynamodb:GetRecords",
      "dynamodb:GetShardIterator",
      "dynamodb:ListStreams",
    ]
    resources = [
      var.notifications_stream_arn != "" ? var.notifications_stream_arn : "arn:aws:dynamodb:*:*:table/Notifications/stream/*",
    ]
  }
}

resource "aws_iam_role_policy" "notifications_publisher_dynamodb_stream" {
  name   = "notifications-publisher-dynamodb-stream"
  role   = aws_iam_role.notifications_publisher.name
  policy = data.aws_iam_policy_document.notifications_publisher_dynamodb_stream.json
}

# AppSync GraphQL publish — scoped to the two backend-only publish mutation
# field ARNs.  NOT a wildcard on ${appsync_api_arn}/* — codingprinciples.md
# forbids wildcard Resource on any committed IAM policy.
# Field ARN format: ${api_arn}/types/Mutation/fields/${field_name}
data "aws_iam_policy_document" "notifications_publisher_appsync" {
  statement {
    sid    = "AppSyncPublishNotifications"
    effect = "Allow"
    actions = [
      "appsync:GraphQL",
    ]
    resources = var.appsync_api_arn != "" ? [
      "${var.appsync_api_arn}/types/Mutation/fields/publishNotification",
      "${var.appsync_api_arn}/types/Mutation/fields/_publishFriendRequestUpdated",
      ] : [
      "arn:aws:appsync:*:*:apis/*/types/Mutation/fields/publishNotification",
      "arn:aws:appsync:*:*:apis/*/types/Mutation/fields/_publishFriendRequestUpdated",
    ]
  }
}

resource "aws_iam_role_policy" "notifications_publisher_appsync" {
  name   = "notifications-publisher-appsync"
  role   = aws_iam_role.notifications_publisher.name
  policy = data.aws_iam_policy_document.notifications_publisher_appsync.json
}

# ===========================================================================
# Role: push_fanout
#
# For the push_fanout Lambda (story 8.10).
# Consumes BOTH ChatMessages and Notifications DynamoDB Streams and sends
# push notifications via the Expo Push API.
#
# OUTSIDE the VPC: only touches DynamoDB and Expo (open internet); no VPC
# endpoint or ENI attachment needed.  Avoids hotfix #106 blackhole trap.
# No VPC access policy attached — this role does NOT run in a VPC.
#
# DynamoDB data-plane actions on four tables:
#   ChatRooms            — GetItem (find recipient from user_a/user_b)
#   ChatRoomMembership   — GetItem (check notifications_muted, cached_other_name)
#   Notifications        — UpdateItem (SET delivered=true on HTTP 200)
#   PushNotificationTokens — Query (get tokens for recipient),
#                            DeleteItem (purge DeviceNotRegistered tokens)
#
# DynamoDB stream read actions on BOTH stream ARNs:
#   ChatMessages stream  — DescribeStream + GetRecords + GetShardIterator + ListStreams
#   Notifications stream — same four actions
#
# Secrets Manager (prod only):
#   GetSecretValue on knotify-prod-expo-push-credential
#   Conditional on var.expo_push_secret_arn != "" so dev keeps a wildcard fallback.
# ===========================================================================

resource "aws_iam_role" "push_fanout" {
  name               = "knotify-${var.environment}-push-fanout"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — creates log group and can write CloudWatch logs.
# AWSLambdaBasicExecutionRole instead of VPC access because this Lambda runs
# OUTSIDE the VPC (no ENI attachment needed).
resource "aws_iam_role_policy_attachment" "push_fanout_basic_execution" {
  role       = aws_iam_role.push_fanout.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# DynamoDB stream read actions on ChatMessages and Notifications stream ARNs.
# Both stream ARNs in a single statement — same four actions required for each.
data "aws_iam_policy_document" "push_fanout_dynamodb_streams" {
  statement {
    sid    = "ChatMessagesStreamRead"
    effect = "Allow"
    actions = [
      "dynamodb:DescribeStream",
      "dynamodb:GetRecords",
      "dynamodb:GetShardIterator",
      "dynamodb:ListStreams",
    ]
    resources = [
      var.chat_messages_stream_arn != "" ? var.chat_messages_stream_arn : "arn:aws:dynamodb:*:*:table/ChatMessages/stream/*",
    ]
  }

  statement {
    sid    = "NotificationsStreamRead"
    effect = "Allow"
    actions = [
      "dynamodb:DescribeStream",
      "dynamodb:GetRecords",
      "dynamodb:GetShardIterator",
      "dynamodb:ListStreams",
    ]
    resources = [
      var.notifications_stream_arn != "" ? var.notifications_stream_arn : "arn:aws:dynamodb:*:*:table/Notifications/stream/*",
    ]
  }
}

resource "aws_iam_role_policy" "push_fanout_dynamodb_streams" {
  name   = "push-fanout-dynamodb-streams"
  role   = aws_iam_role.push_fanout.name
  policy = data.aws_iam_policy_document.push_fanout_dynamodb_streams.json
}

# DynamoDB data-plane permissions on the four tables the handler touches.
# Scoped to exact table ARNs — no wildcard Resource per codingprinciples.md.
# Default fallback patterns are used only in isolated IAM unit tests.
data "aws_iam_policy_document" "push_fanout_dynamodb_tables" {
  statement {
    sid    = "ChatRoomsAndMembershipRead"
    effect = "Allow"
    actions = [
      "dynamodb:GetItem",
    ]
    resources = [
      var.chat_rooms_table_arn != "" ? var.chat_rooms_table_arn : "arn:aws:dynamodb:*:*:table/ChatRooms",
      var.chat_room_membership_table_arn != "" ? var.chat_room_membership_table_arn : "arn:aws:dynamodb:*:*:table/ChatRoomMembership",
    ]
  }

  statement {
    sid    = "NotificationsMarkDelivered"
    effect = "Allow"
    actions = [
      "dynamodb:UpdateItem",
    ]
    resources = [
      var.notifications_table_arn != "" ? var.notifications_table_arn : "arn:aws:dynamodb:*:*:table/Notifications",
    ]
  }

  statement {
    sid    = "PushTokensQueryAndDelete"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
      "dynamodb:DeleteItem",
    ]
    resources = [
      var.push_notification_tokens_table_arn != "" ? var.push_notification_tokens_table_arn : "arn:aws:dynamodb:*:*:table/PushNotificationTokens",
    ]
  }
}

resource "aws_iam_role_policy" "push_fanout_dynamodb_tables" {
  name   = "push-fanout-dynamodb-tables"
  role   = aws_iam_role.push_fanout.name
  policy = data.aws_iam_policy_document.push_fanout_dynamodb_tables.json
}

# Secrets Manager — GetSecretValue on the Expo prod credential.
# Only provisioned when expo_push_secret_arn is non-empty (prod root module
# passes the real ARN; dev omits it so the policy uses a wildcard fallback that
# still validates but won't match any real secret in the dev account).
data "aws_iam_policy_document" "push_fanout_secrets" {
  statement {
    sid    = "ReadExpoPushCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      var.expo_push_secret_arn != "" ? var.expo_push_secret_arn : "${local.sm_arn_prefix}:secret:knotify-prod-expo-push-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "push_fanout_secrets" {
  name   = "push-fanout-secrets"
  role   = aws_iam_role.push_fanout.name
  policy = data.aws_iam_policy_document.push_fanout_secrets.json
}

# Allow reading the app_user credential so push_fanout can look up the actor's
# users.first_name for the push title. Same pattern as notifications_reader.
data "aws_iam_policy_document" "push_fanout_app_user_credential" {
  statement {
    sid       = "ReadAppUserCredential"
    effect    = "Allow"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*"]
  }
}

resource "aws_iam_role_policy" "push_fanout_app_user_credential" {
  name   = "push-fanout-app-user-credential"
  role   = aws_iam_role.push_fanout.name
  policy = data.aws_iam_policy_document.push_fanout_app_user_credential.json
}

# ===========================================================================
# Role: push_tokens
#
# For the push_tokens Lambda (story 8.11 — POST /v1/push-tokens).
# Registers or refreshes device push notification tokens via a single
# DynamoDB PutItem (unconditional upsert) on PushNotificationTokens.
#
# Inside the VPC: the Lambda is placed in private subnets (same pattern as
# other REST handlers) so it can reach the DynamoDB VPC endpoint.
# AWSLambdaVPCAccessExecutionRole is attached for ENI attachment capability.
#
# NOT decorated with @require_profile_complete — token registration happens
# at first app launch before onboarding completes.
#
# DynamoDB permissions (PushNotificationTokens only, no other tables):
#   dynamodb:PutItem    — register / refresh a token
#   dynamodb:DeleteItem — DELETE /v1/push-tokens/{device_id}, and removing
#                         other accounts' rows for the same device
#   dynamodb:Query      — on DeviceIndex only, to find those rows
# ===========================================================================

resource "aws_iam_role" "push_tokens" {
  name               = "knotify-${var.environment}-push-tokens"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# VPC access — Lambda runs inside the VPC (private subnets + lambda SG)
# to reach the DynamoDB VPC endpoint. Consistent with other REST handlers.
resource "aws_iam_role_policy_attachment" "push_tokens_vpc_access" {
  role       = aws_iam_role.push_tokens.name
  policy_arn = local.vpc_access_policy_arn
}

# DynamoDB PutItem on PushNotificationTokens — scoped to exact table ARN.
# Default wildcard fallback is used only in isolated IAM unit tests.
data "aws_iam_policy_document" "push_tokens_dynamodb" {
  statement {
    sid    = "PushTokensWriteDelete"
    effect = "Allow"
    actions = [
      "dynamodb:PutItem",
      "dynamodb:DeleteItem",
    ]
    resources = [
      var.push_notification_tokens_table_arn != "" ? var.push_notification_tokens_table_arn : "arn:aws:dynamodb:*:*:table/PushNotificationTokens",
    ]
  }

  statement {
    sid     = "PushTokensDeviceIndexQuery"
    effect  = "Allow"
    actions = ["dynamodb:Query"]
    resources = [
      var.push_notification_tokens_table_arn != "" ? "${var.push_notification_tokens_table_arn}/index/DeviceIndex" : "arn:aws:dynamodb:*:*:table/PushNotificationTokens/index/DeviceIndex",
    ]
  }
}

resource "aws_iam_role_policy" "push_tokens_dynamodb" {
  name   = "push-tokens-dynamodb"
  role   = aws_iam_role.push_tokens.name
  policy = data.aws_iam_policy_document.push_tokens_dynamodb.json
}

# ===========================================================================
# Role: stepfn_deletion_exec
#
# Dedicated Step Functions execution role for the account-deletion state machine
# (story 9.1). Trust principal is states.amazonaws.com.
#
# Three inline policies:
#   1. lambda:InvokeFunction — scoped to every deletion task Lambda ARN
#      (all nine task Lambdas from stories 9.2–9.8/9.11–9.12).
#      When deletion_task_lambda_arns is empty (unit-test default), a wildcard
#      fallback pattern is used so validate still passes.
#   2. cloudwatch:PutMetricData — needed to emit the DeletionFailed metric
#      from the global Catch handler. CloudWatch PutMetricData does not support
#      resource-level scoping; the resource is "*" per AWS documentation.
#   3. logs:* — scoped to the Step Functions log group ARN with the :* suffix
#      required by the Step Functions logging integration.
#      When deletion_sfn_log_group_arn is empty (unit-test default), a wildcard
#      fallback pattern is used so validate still passes.
#
# NOT a Lambda execution role — no VPC access managed policy is attached.
# Step Functions invokes Lambdas directly; the Lambda functions themselves
# run in the VPC under their own Lambda execution roles.
# ===========================================================================

resource "aws_iam_role" "stepfn_deletion_exec" {
  name               = "knotify-${var.environment}-stepfn-deletion-exec"
  assume_role_policy = data.aws_iam_policy_document.states_assume_role.json
}

# lambda:InvokeFunction scoped to each deletion task Lambda ARN.
# codingprinciples.md forbids wildcard Resource; the fallback wildcard is used
# only in isolated module tests where no real ARNs are provided.
data "aws_iam_policy_document" "stepfn_deletion_exec_lambda_invoke" {
  statement {
    sid    = "InvokeDeletionTaskLambdas"
    effect = "Allow"
    actions = [
      "lambda:InvokeFunction",
    ]
    resources = length(var.deletion_task_lambda_arns) > 0 ? var.deletion_task_lambda_arns : [
      "arn:aws:lambda:*:*:function:knotify-*-deletion-*",
    ]
  }
}

resource "aws_iam_role_policy" "stepfn_deletion_exec_lambda_invoke" {
  name   = "stepfn-deletion-exec-lambda-invoke"
  role   = aws_iam_role.stepfn_deletion_exec.name
  policy = data.aws_iam_policy_document.stepfn_deletion_exec_lambda_invoke.json
}

# cloudwatch:PutMetricData — no resource-level scoping available for this action.
# The DeletionFailed custom metric is emitted from the global Catch on every
# failed execution. The resource "*" is required by AWS; this is the one
# permitted exception to the no-wildcard-Resource rule per AWS documentation
# (CloudWatch PutMetricData does not support resource-level permissions).
data "aws_iam_policy_document" "stepfn_deletion_exec_cloudwatch" {
  statement {
    sid    = "PutDeletionFailedMetric"
    effect = "Allow"
    actions = [
      "cloudwatch:PutMetricData",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "stepfn_deletion_exec_cloudwatch" {
  name   = "stepfn-deletion-exec-cloudwatch"
  role   = aws_iam_role.stepfn_deletion_exec.name
  policy = data.aws_iam_policy_document.stepfn_deletion_exec_cloudwatch.json
}

# Step Functions logging needs two distinct permission scopes.
#
# (1) Vended-logs delivery + account-level policy management. These IAM
#     actions do not support resource-level scoping in AWS — they must
#     use Resource: "*". Scoping them to the log-group ARN causes
#     CreateStateMachine to fail with "The state machine IAM Role is
#     not authorized to access the Log Destination".
#
# (2) Per-log-group writes (CreateLogStream, PutLogEvents) DO support
#     resource-level scoping, so we keep those narrow.
data "aws_iam_policy_document" "stepfn_deletion_exec_logs" {
  statement {
    sid    = "StepFunctionsLogDelivery"
    effect = "Allow"
    actions = [
      "logs:CreateLogDelivery",
      "logs:GetLogDelivery",
      "logs:UpdateLogDelivery",
      "logs:DeleteLogDelivery",
      "logs:ListLogDeliveries",
      "logs:PutResourcePolicy",
      "logs:DescribeResourcePolicies",
      "logs:DescribeLogGroups",
    ]
    resources = ["*"]
  }

  statement {
    sid    = "StepFunctionsLogGroupWrites"
    effect = "Allow"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = [
      var.deletion_sfn_log_group_arn != "" ? var.deletion_sfn_log_group_arn : "arn:aws:logs:*:*:log-group:/aws/states/knotify-*-account-deletion:*",
    ]
  }
}

resource "aws_iam_role_policy" "stepfn_deletion_exec_logs" {
  name   = "stepfn-deletion-exec-logs"
  role   = aws_iam_role.stepfn_deletion_exec.name
  policy = data.aws_iam_policy_document.stepfn_deletion_exec_logs.json
}

# ===========================================================================
# Role: write_audit_log
#
# For the knotify-write-audit-log Lambda (story 9.8).
# Writes audit records to the account_deletion_audit DynamoDB table on every
# account-deletion workflow event (initiated / completed / failed).
#
# OUTSIDE the VPC: DynamoDB is reachable via public service endpoints or
# a VPC endpoint; however, this Lambda has no Aurora access and no AppSync
# calls so running it outside the VPC avoids the ENI attachment cold-start
# penalty and prevents the blackhole failure documented in hotfix #106.
# AWSLambdaBasicExecutionRole is sufficient — no VPC access policy attached.
#
# DynamoDB permission:
#   dynamodb:PutItem on account_deletion_audit only — no read, no delete,
#   no other tables.  Least-privilege per codingprinciples.md.
# ===========================================================================

resource "aws_iam_role" "write_audit_log" {
  name               = "knotify-${var.environment}-write-audit-log"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — CloudWatch Logs only.
# No VPC access policy: this Lambda runs OUTSIDE the VPC.
resource "aws_iam_role_policy_attachment" "write_audit_log_basic_execution" {
  role       = aws_iam_role.write_audit_log.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# DynamoDB PutItem on account_deletion_audit — scoped to exact table ARN.
# Default wildcard fallback is used only in isolated IAM unit tests where
# the dynamodb module is not wired.
data "aws_iam_policy_document" "write_audit_log_dynamodb" {
  statement {
    sid    = "AuditLogPutItem"
    effect = "Allow"
    actions = [
      "dynamodb:PutItem",
    ]
    resources = [
      var.account_deletion_audit_table_arn != "" ? var.account_deletion_audit_table_arn : "arn:aws:dynamodb:*:*:table/account_deletion_audit",
    ]
  }
}

resource "aws_iam_role_policy" "write_audit_log_dynamodb" {
  name   = "write-audit-log-dynamodb"
  role   = aws_iam_role.write_audit_log.name
  policy = data.aws_iam_policy_document.write_audit_log_dynamodb.json
}

# ===========================================================================
# Role: cognito_user_state
#
# For the knotify-cognito-user-state Lambda (story 9.3).
# Dispatches to Cognito IDP AdminDisableUser or AdminDeleteUser depending on
# the mode input.  Called twice by the account-deletion Step Functions state
# machine: DisableCognitoUser (mode=disable) and DeleteCognitoUser (mode=delete).
#
# OUTSIDE the VPC: only calls Cognito IDP (public HTTPS endpoint) — no Aurora,
# no DynamoDB.  AWSLambdaBasicExecutionRole is sufficient — no ENI attachment.
# No VPC access policy attached — consistent with room_state_publisher and
# write_audit_log which also run outside the VPC.
#
# Least-privilege Cognito IDP permissions:
#   cognito-idp:AdminDisableUser — needed for mode=disable
#   cognito-idp:AdminDeleteUser  — needed for mode=delete
#   cognito-idp:AdminGetUser     — needed to verify the already-disabled state
#   cognito-idp:ListUsers        — resolves the sub to the Cognito username
#                                  (a Google account is Google_<id>; phase 16 F1.1)
#   cognito-idp:AdminDisableProviderForUser — removes a Google link before the
#                                  linked native user is deleted (phase 16 F1.3)
# All five actions are scoped to the exact Cognito user pool ARN.
# When cognito_user_pool_arn is empty (unit-test default), a wildcard fallback
# is used so `terraform validate` passes in isolated module tests.
# ===========================================================================

resource "aws_iam_role" "cognito_user_state" {
  name               = "knotify-${var.environment}-cognito-user-state"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — CloudWatch Logs only.
# No VPC access policy: this Lambda runs OUTSIDE the VPC.
resource "aws_iam_role_policy_attachment" "cognito_user_state_basic_execution" {
  role       = aws_iam_role.cognito_user_state.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# Cognito IDP actions scoped to the project's user pool ARN.
# AdminGetUser is included alongside the write actions because the handler uses
# it in the idempotency check path to detect already-disabled users cleanly.
data "aws_iam_policy_document" "cognito_user_state_cognito" {
  statement {
    sid    = "CognitoUserStateActions"
    effect = "Allow"
    actions = [
      "cognito-idp:AdminDisableUser",
      "cognito-idp:AdminDeleteUser",
      "cognito-idp:AdminGetUser",
      "cognito-idp:ListUsers",
      # Phase 16 F1.3: unlink a Google identity before deleting a linked native user.
      "cognito-idp:AdminDisableProviderForUser",
    ]
    resources = [
      var.cognito_user_pool_arn != "" ? var.cognito_user_pool_arn : "arn:aws:cognito-idp:*:*:userpool/*",
    ]
  }
}

resource "aws_iam_role_policy" "cognito_user_state_cognito" {
  name   = "cognito-user-state-cognito"
  role   = aws_iam_role.cognito_user_state.name
  policy = data.aws_iam_policy_document.cognito_user_state_cognito.json
}

# ===========================================================================
# Role: cognito_pre_sign_up (phase 16 story F1.3)
#
# For the knotify-cognito-pre-sign-up Lambda (Cognito PreSignUp trigger).
# Outside the VPC: it only calls the Cognito IDP public endpoint.
#
# Exactly three Cognito actions, on the exact user pool ARN:
#   ListUsers                — find users by e-mail
#   AdminLinkProviderForUser — link a Google identity to a confirmed native user
#   AdminDeleteUser          — delete an UNCONFIRMED native user with the same e-mail
#
# Dependency cycle: the pool needs the Lambda ARN and this policy needs the pool
# ARN.  Only the inline POLICY depends on the pool; the ROLE (and so the Lambda,
# and so the pool's lambda_config) does not.  Same pattern as aurora_writer and
# cognito_user_state.  When cognito_user_pool_arn is empty (isolated module test
# default) a wildcard fallback is used so validate passes.
# ===========================================================================

resource "aws_iam_role" "cognito_pre_sign_up" {
  name               = "knotify-${var.environment}-cognito-pre-sign-up"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "cognito_pre_sign_up_basic_execution" {
  role       = aws_iam_role.cognito_pre_sign_up.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "cognito_pre_sign_up_cognito" {
  statement {
    sid    = "CognitoPreSignUpActions"
    effect = "Allow"
    actions = [
      "cognito-idp:ListUsers",
      "cognito-idp:AdminLinkProviderForUser",
      "cognito-idp:AdminDeleteUser",
    ]
    resources = [
      var.cognito_user_pool_arn != "" ? var.cognito_user_pool_arn : "arn:aws:cognito-idp:*:*:userpool/*",
    ]
  }
}

resource "aws_iam_role_policy" "cognito_pre_sign_up_cognito" {
  name   = "cognito-pre-sign-up-cognito"
  role   = aws_iam_role.cognito_pre_sign_up.name
  policy = data.aws_iam_policy_document.cognito_pre_sign_up_cognito.json
}

# ===========================================================================
# Role: deactivate_chat_rooms
#
# For the knotify-deactivate-chat-rooms Lambda (story 9.4).
# Deactivates all ChatRooms the deleted user was a member of and removes the
# deleted user's ChatRoomMembership rows.  Called from the account-deletion
# Step Functions state machine.
#
# OUTSIDE the VPC: only touches DynamoDB (ChatRooms and ChatRoomMembership).
# No Aurora, no AppSync.  AWSLambdaBasicExecutionRole is sufficient —
# no ENI attachment needed.  Consistent with write_audit_log and push_fanout.
#
# Least-privilege DynamoDB permissions (scoped to exact table ARNs):
#   dynamodb:Query          — ChatRoomMembership (collect all room_ids for user_id)
#   dynamodb:UpdateItem     — ChatRooms (conditional deactivation per room)
#   dynamodb:BatchWriteItem — ChatRoomMembership (delete user's membership rows)
# ===========================================================================

resource "aws_iam_role" "deactivate_chat_rooms" {
  name               = "knotify-${var.environment}-deactivate-chat-rooms"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — CloudWatch Logs only.
# No VPC access policy: this Lambda runs OUTSIDE the VPC.
resource "aws_iam_role_policy_attachment" "deactivate_chat_rooms_basic_execution" {
  role       = aws_iam_role.deactivate_chat_rooms.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# DynamoDB permissions — scoped to the exact table ARNs sourced from module.dynamodb.
# Default wildcard fallbacks are used only in isolated IAM unit tests where
# the dynamodb module is not wired.
data "aws_iam_policy_document" "deactivate_chat_rooms_dynamodb" {
  statement {
    sid    = "ChatRoomMembershipQuery"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
    ]
    resources = [
      var.chat_room_membership_table_arn != "" ? var.chat_room_membership_table_arn : "arn:aws:dynamodb:*:*:table/ChatRoomMembership",
    ]
  }

  statement {
    sid    = "ChatRoomsConditionalUpdate"
    effect = "Allow"
    actions = [
      "dynamodb:UpdateItem",
    ]
    resources = [
      var.chat_rooms_table_arn != "" ? var.chat_rooms_table_arn : "arn:aws:dynamodb:*:*:table/ChatRooms",
    ]
  }

  statement {
    sid    = "ChatRoomMembershipBatchDelete"
    effect = "Allow"
    actions = [
      "dynamodb:BatchWriteItem",
    ]
    resources = [
      var.chat_room_membership_table_arn != "" ? var.chat_room_membership_table_arn : "arn:aws:dynamodb:*:*:table/ChatRoomMembership",
    ]
  }
}

resource "aws_iam_role_policy" "deactivate_chat_rooms_dynamodb" {
  name   = "deactivate-chat-rooms-dynamodb"
  role   = aws_iam_role.deactivate_chat_rooms.name
  policy = data.aws_iam_policy_document.deactivate_chat_rooms_dynamodb.json
}

# ===========================================================================
# Role: anonymize_chat_messages
#
# For the knotify-anonymize-chat-messages Lambda (story 9.6).
# Rewrites sender_id to '[deleted-user]' on every ChatMessages row sent by
# the deleted user, across all rooms they were a member of.
# Called from the soft-delete branch of the account-deletion Step Functions
# state machine inside ParallelCleanup.
#
# OUTSIDE the VPC: only touches DynamoDB (ChatMessages table) — no Aurora,
# no AppSync.  AWSLambdaBasicExecutionRole is sufficient — no ENI attachment.
# Consistent with write_audit_log, deactivate_chat_rooms, and push_fanout
# which also run outside the VPC (hotfix #106 lesson).
#
# Least-privilege DynamoDB permissions (scoped to ChatMessages table only):
#   dynamodb:Query      — fetch all messages in a room sent by the deleted user
#                         (room_id PK + sender_id FilterExpression, no GSI)
#   dynamodb:UpdateItem — rewrite sender_id to '[deleted-user]' per row
# ===========================================================================

resource "aws_iam_role" "anonymize_chat_messages" {
  name               = "knotify-${var.environment}-anonymize-chat-messages"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — CloudWatch Logs only.
# No VPC access policy: this Lambda runs OUTSIDE the VPC.
resource "aws_iam_role_policy_attachment" "anonymize_chat_messages_basic_execution" {
  role       = aws_iam_role.anonymize_chat_messages.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# DynamoDB permissions scoped to the ChatMessages table only.
# Query + UpdateItem is the minimum required to anonymize messages:
#   Query   — find all messages sent by the deleted user in a given room
#   UpdateItem — rewrite sender_id on each matched row
# No other tables, no other actions — least-privilege per codingprinciples.md.
# Default wildcard fallback is used only in isolated IAM unit tests where
# the dynamodb module is not wired.
data "aws_iam_policy_document" "anonymize_chat_messages_dynamodb" {
  statement {
    sid    = "ChatMessagesQueryAndUpdate"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
      "dynamodb:UpdateItem",
    ]
    resources = [
      var.chat_messages_table_arn != "" ? var.chat_messages_table_arn : "arn:aws:dynamodb:*:*:table/ChatMessages",
    ]
  }
}

resource "aws_iam_role_policy" "anonymize_chat_messages_dynamodb" {
  name   = "anonymize-chat-messages-dynamodb"
  role   = aws_iam_role.anonymize_chat_messages.name
  policy = data.aws_iam_policy_document.anonymize_chat_messages_dynamodb.json
}

# ===========================================================================
# Role: hard_delete_user_chat_messages
#
# For the knotify-hard-delete-user-chat-messages Lambda (story 9.12).
# Hard-deletes (DeleteItem) all ChatMessages rows sent by the deleted user
# across all rooms they were a member of.  Called from the purge_immediately
# branch of the account-deletion Step Functions state machine inside
# PurgeImmediately_ParallelCleanup.
#
# OUTSIDE the VPC: only touches DynamoDB (ChatMessages table) — no Aurora,
# no AppSync.  AWSLambdaBasicExecutionRole is sufficient — no ENI attachment.
# Consistent with anonymize_chat_messages (story 9.6), write_audit_log,
# deactivate_chat_rooms, and push_fanout (hotfix #106 lesson).
#
# Least-privilege DynamoDB permissions (scoped to ChatMessages table only):
#   dynamodb:Query      — fetch all messages in a room sent by the deleted user
#                         (room_id PK + sender_id FilterExpression, no GSI)
#   dynamodb:DeleteItem — remove each matched row from the table
# ===========================================================================

resource "aws_iam_role" "hard_delete_user_chat_messages" {
  name               = "knotify-${var.environment}-hard-delete-user-chat-messages"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — CloudWatch Logs only.
# No VPC access policy: this Lambda runs OUTSIDE the VPC.
resource "aws_iam_role_policy_attachment" "hard_delete_user_chat_messages_basic_execution" {
  role       = aws_iam_role.hard_delete_user_chat_messages.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# DynamoDB permissions scoped to the ChatMessages table only.
# Query + DeleteItem is the minimum required to hard-delete messages:
#   Query      — find all messages sent by the deleted user in a given room
#   DeleteItem — remove each matched row entirely (not UpdateItem — rows are gone)
# No other tables, no other actions — least-privilege per codingprinciples.md.
# Default wildcard fallback is used only in isolated IAM unit tests where
# the dynamodb module is not wired.
data "aws_iam_policy_document" "hard_delete_user_chat_messages_dynamodb" {
  statement {
    sid    = "ChatMessagesQueryAndDelete"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
      "dynamodb:DeleteItem",
    ]
    resources = [
      var.chat_messages_table_arn != "" ? var.chat_messages_table_arn : "arn:aws:dynamodb:*:*:table/ChatMessages",
    ]
  }
}

resource "aws_iam_role_policy" "hard_delete_user_chat_messages_dynamodb" {
  name   = "hard-delete-user-chat-messages-dynamodb"
  role   = aws_iam_role.hard_delete_user_chat_messages.name
  policy = data.aws_iam_policy_document.hard_delete_user_chat_messages_dynamodb.json
}

# ===========================================================================
# Role: stale_token_cleanup
#
# For the stale_token_cleanup Lambda (story 8.12 — daily EventBridge cron).
# Scans PushNotificationTokens and deletes rows whose last_seen is older
# than 60 days.
#
# OUTSIDE the VPC: only touches DynamoDB (no Aurora, no external HTTP).
# AWSLambdaBasicExecutionRole is sufficient — no ENI attachment needed.
# Consistent with push_fanout and room_state_publisher placement strategy
# (hotfix #106 lesson: private subnets without NAT cannot reach DynamoDB
# service endpoints when placed outside a VPC endpoint; running outside the
# VPC is simpler for DynamoDB-only Lambdas).
#
# DynamoDB permissions (PushNotificationTokens only — least privilege):
#   dynamodb:Scan   — paginated full-table scan to find stale items.
#   dynamodb:DeleteItem — remove each stale row by (user_id, device_id).
# ===========================================================================

resource "aws_iam_role" "stale_token_cleanup" {
  name               = "knotify-${var.environment}-stale-token-cleanup"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — CloudWatch Logs only.
# No VPC access policy: this Lambda runs OUTSIDE the VPC.
resource "aws_iam_role_policy_attachment" "stale_token_cleanup_basic_execution" {
  role       = aws_iam_role.stale_token_cleanup.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# DynamoDB Scan + DeleteItem on PushNotificationTokens — scoped to exact ARN.
# Default wildcard fallback is used only in isolated IAM unit tests.
data "aws_iam_policy_document" "stale_token_cleanup_dynamodb" {
  statement {
    sid    = "PushTokensScanAndDelete"
    effect = "Allow"
    actions = [
      "dynamodb:Scan",
      "dynamodb:DeleteItem",
    ]
    resources = [
      var.push_notification_tokens_table_arn != "" ? var.push_notification_tokens_table_arn : "arn:aws:dynamodb:*:*:table/PushNotificationTokens",
    ]
  }
}

resource "aws_iam_role_policy" "stale_token_cleanup_dynamodb" {
  name   = "stale-token-cleanup-dynamodb"
  role   = aws_iam_role.stale_token_cleanup.name
  policy = data.aws_iam_policy_document.stale_token_cleanup_dynamodb.json
}

# ===========================================================================
# Role: delete_dynamodb_personal_data
#
# For the knotify-delete-dynamodb-personal-data Lambda (story 9.7).
# Deletes all Notifications and PushNotificationTokens rows for the deleted
# user.  Called from the account-deletion Step Functions state machine inside
# the ParallelCleanup block.
#
# OUTSIDE the VPC: only touches DynamoDB (Notifications and
# PushNotificationTokens tables) — no Aurora, no AppSync.
# AWSLambdaBasicExecutionRole is sufficient — no ENI attachment needed.
# Consistent with deactivate_chat_rooms, anonymize_chat_messages,
# write_audit_log, and push_fanout (hotfix #106 lesson).
#
# Least-privilege DynamoDB permissions:
#   dynamodb:Query          — find all rows for user_id in each table
#   dynamodb:BatchWriteItem — delete found rows in chunks of ≤25
# Both actions are scoped to the exact table ARNs only — no wildcard resources.
# ===========================================================================

resource "aws_iam_role" "delete_dynamodb_personal_data" {
  name               = "knotify-${var.environment}-delete-dynamodb-personal-data"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — CloudWatch Logs only.
# No VPC access policy: this Lambda runs OUTSIDE the VPC.
resource "aws_iam_role_policy_attachment" "delete_dynamodb_personal_data_basic_execution" {
  role       = aws_iam_role.delete_dynamodb_personal_data.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# DynamoDB Query + BatchWriteItem on Notifications and PushNotificationTokens.
# Both tables are scoped to their exact ARNs.  Default wildcard fallbacks are
# used only in isolated IAM unit tests where the dynamodb module is not wired.
data "aws_iam_policy_document" "delete_dynamodb_personal_data_dynamodb" {
  statement {
    sid    = "NotificationsQueryAndDelete"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
      "dynamodb:BatchWriteItem",
    ]
    resources = [
      var.notifications_table_arn != "" ? var.notifications_table_arn : "arn:aws:dynamodb:*:*:table/Notifications",
    ]
  }

  statement {
    sid    = "PushNotificationTokensQueryAndDelete"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
      "dynamodb:BatchWriteItem",
    ]
    resources = [
      var.push_notification_tokens_table_arn != "" ? var.push_notification_tokens_table_arn : "arn:aws:dynamodb:*:*:table/PushNotificationTokens",
    ]
  }
}

resource "aws_iam_role_policy" "delete_dynamodb_personal_data_dynamodb" {
  name   = "delete-dynamodb-personal-data-dynamodb"
  role   = aws_iam_role.delete_dynamodb_personal_data.name
  policy = data.aws_iam_policy_document.delete_dynamodb_personal_data_dynamodb.json
}

# ===========================================================================
# Role: validate_deletion_request
#
# For the knotify-validate-deletion-request Lambda (story 9.2).
# First task in the account-deletion Step Functions state machine.
# Validates the deletion request: checks user_id == jwt_sub, queries the
# audit table for an in-progress deletion, and writes a "deletion_initiated"
# audit record.
#
# OUTSIDE the VPC: only touches DynamoDB (account_deletion_audit) via the
# regional public endpoint — no Aurora, no AppSync.
# AWSLambdaBasicExecutionRole is sufficient — no ENI attachment needed.
# Consistent with write_audit_log, deactivate_chat_rooms, anonymize_chat_messages,
# and delete_dynamodb_personal_data (hotfix #106 lesson).
#
# Least-privilege DynamoDB permissions:
#   dynamodb:Query   — idempotency check (fetch all audit rows for user_id)
#   dynamodb:PutItem — write the "deletion_initiated" audit record
# Both actions scoped to account_deletion_audit only — no other tables.
# ===========================================================================

resource "aws_iam_role" "validate_deletion_request" {
  name               = "knotify-${var.environment}-validate-deletion-request"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — CloudWatch Logs only.
# No VPC access policy: this Lambda runs OUTSIDE the VPC.
resource "aws_iam_role_policy_attachment" "validate_deletion_request_basic_execution" {
  role       = aws_iam_role.validate_deletion_request.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# DynamoDB Query + PutItem on account_deletion_audit.
# Default wildcard fallback is used only in isolated IAM unit tests where
# the dynamodb module is not wired.
data "aws_iam_policy_document" "validate_deletion_request_dynamodb" {
  statement {
    sid    = "AuditTableQueryAndPutItem"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
      "dynamodb:PutItem",
    ]
    resources = [
      var.account_deletion_audit_table_arn != "" ? var.account_deletion_audit_table_arn : "arn:aws:dynamodb:*:*:table/account_deletion_audit",
    ]
  }
}

resource "aws_iam_role_policy" "validate_deletion_request_dynamodb" {
  name   = "validate-deletion-request-dynamodb"
  role   = aws_iam_role.validate_deletion_request.name
  policy = data.aws_iam_policy_document.validate_deletion_request_dynamodb.json
}

# ===========================================================================
# Role: deletion_initiator
#
# For the knotify-deletion-initiator Lambda (story 9.9).
# Serves DELETE /v1/profile/me (story 9.9) and GET /v1/profile/me/deletion-status
# (story 9.10 — DescribeExecution permission pre-declared here so 9.10 does not
# need a role change).
#
# OUTSIDE the VPC: only calls Step Functions (public HTTPS endpoints) — no Aurora,
# no DynamoDB.  AWSLambdaBasicExecutionRole is sufficient — no ENI attachment.
# Consistent with write_audit_log, validate_deletion_request which also run
# outside the VPC (hotfix #106 lesson).
#
# Least-privilege Step Functions permissions:
#   states:StartExecution   — initiate the account-deletion state machine (9.9)
#   states:DescribeExecution — query execution status (9.10, pre-declared now)
#
# states:StartExecution is scoped to the state machine ARN.
# states:DescribeExecution is scoped to executions of that state machine
# (ARN format: arn:...:execution:<state-machine-name>:*).
#
# When deletion_state_machine_arn is empty (unit-test default), wildcard
# fallback patterns are used so `terraform validate` passes in isolated tests.
# ===========================================================================

resource "aws_iam_role" "deletion_initiator" {
  name               = "knotify-${var.environment}-deletion-initiator"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# Basic Lambda execution — CloudWatch Logs only.
# No VPC access policy: this Lambda runs OUTSIDE the VPC.
resource "aws_iam_role_policy_attachment" "deletion_initiator_basic_execution" {
  role       = aws_iam_role.deletion_initiator.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# states:StartExecution scoped to the state machine ARN.
# states:DescribeExecution scoped to all executions of that state machine.
# Both scoped to exact ARNs — default wildcard fallback for isolated tests only.
#
# states:DescribeExecution resource ARN pattern:
#   arn:aws:states:<region>:<account>:execution:<machine-name>:*
# We derive this from the state machine ARN by replacing
#   stateMachine:<name>  →  execution:<name>:*
# using replace() because the execution ARN has a different resource type prefix.
#
# When deletion_state_machine_arn is "" (test default), a wildcard fallback is
# used for both resources so terraform validate does not fail in isolated tests.
locals {
  # Derive the execution ARN pattern from the state machine ARN.
  # Real ARN:    arn:aws:states:eu-central-1:123:stateMachine:knotify-dev-account-deletion
  # Exec ARN:    arn:aws:states:eu-central-1:123:execution:knotify-dev-account-deletion:*
  deletion_execution_arn_pattern = var.deletion_state_machine_arn != "" ? "${replace(var.deletion_state_machine_arn, ":stateMachine:", ":execution:")}:*" : "arn:aws:states:*:*:execution:knotify-*-account-deletion:*"
}

data "aws_iam_policy_document" "deletion_initiator_stepfunctions" {
  statement {
    sid    = "StartDeletionExecution"
    effect = "Allow"
    actions = [
      "states:StartExecution",
    ]
    resources = [
      var.deletion_state_machine_arn != "" ? var.deletion_state_machine_arn : "arn:aws:states:*:*:stateMachine:knotify-*-account-deletion",
    ]
  }

  statement {
    sid    = "DescribeDeletionExecution"
    effect = "Allow"
    actions = [
      "states:DescribeExecution",
      "states:GetExecutionHistory",
    ]
    resources = [
      local.deletion_execution_arn_pattern,
    ]
  }
}

resource "aws_iam_role_policy" "deletion_initiator_stepfunctions" {
  name   = "deletion-initiator-stepfunctions"
  role   = aws_iam_role.deletion_initiator.name
  policy = data.aws_iam_policy_document.deletion_initiator_stepfunctions.json
}

# ===========================================================================
# Role: uploads_writer (story 15.F1.5)
#
# For the knotify-uploads Lambda that generates presigned S3 PutObject URLs
# for profile photos and selfies.
#
# Permissions:
#   - VPC access (Lambda ENI attachment) — same pattern as all domain Lambdas
#   - GetSecretValue on the app_user credential — needed to look up users.sex
#     from Aurora before picking the target bucket
#   - s3:PutObject on both sex-partitioned photo buckets — required so the
#     presigned URL can be generated; the client performs the actual PUT via
#     the presigned URL.  The ARNs are passed in from the s3 module outputs.
#
# Note on presigned URL signing:
#   boto3.generate_presigned_url delegates signing to the executing IAM role.
#   The role MUST have s3:PutObject on the target bucket or S3 will reject
#   the signed request (even though no direct PUT occurs from Lambda).
# ===========================================================================

resource "aws_iam_role" "uploads_writer" {
  name               = "knotify-${var.environment}-uploads-writer"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "uploads_writer_vpc_access" {
  role       = aws_iam_role.uploads_writer.name
  policy_arn = local.vpc_access_policy_arn
}

# GetSecretValue on the app_user credential so the Lambda can open a DB
# connection to look up users.sex.
data "aws_iam_policy_document" "uploads_writer_app_user_credential" {
  statement {
    sid    = "ReadAppUserCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "uploads_writer_app_user_credential" {
  name   = "uploads-writer-app-user-credential"
  role   = aws_iam_role.uploads_writer.name
  policy = data.aws_iam_policy_document.uploads_writer_app_user_credential.json
}

# s3:PutObject on both sex-partitioned photo buckets.
# Scoped to exact bucket ARNs (not "*") per least-privilege principle.
# Default fallback patterns used in IAM unit tests (s3 module not in scope
# for those tests) — the fallbacks validate but do not match real buckets.
data "aws_iam_policy_document" "uploads_writer_s3_put" {
  statement {
    sid    = "PutObjectPhotoBuckets"
    effect = "Allow"
    actions = [
      "s3:PutObject",
    ]
    resources = [
      var.male_photo_bucket_arn != "" ? "${var.male_photo_bucket_arn}/*" : "arn:aws:s3:::knotify-photos-male-*/*",
      var.female_photo_bucket_arn != "" ? "${var.female_photo_bucket_arn}/*" : "arn:aws:s3:::knotify-photos-female-*/*",
    ]
  }
}

resource "aws_iam_role_policy" "uploads_writer_s3_put" {
  name   = "uploads-writer-s3-put"
  role   = aws_iam_role.uploads_writer.name
  policy = data.aws_iam_policy_document.uploads_writer_s3_put.json
}

# Identity-document bucket (story 16.F3.1). The uploads Lambda is the only role
# with access: it signs presigned POSTs into Incoming/, reads the first bytes
# of the upload, copies it to its final key, and deletes the Incoming copy and
# the user's earlier document (story 16.F3.2). ListBucket is granted only so a
# missing upload answers NoSuchKey instead of AccessDenied. The bucket is
# versioned, so replacing a document lists the key's versions
# (ListBucketVersions) and removes each one (DeleteObjectVersion); a plain delete
# would leave a readable noncurrent version. The KMS key is the
# bucket's own key; no other role is granted it.
data "aws_iam_policy_document" "uploads_writer_identity_documents" {
  statement {
    sid    = "IdentityDocumentObjects"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:DeleteObjectVersion",
    ]
    resources = [
      var.identity_documents_bucket_arn != "" ? "${var.identity_documents_bucket_arn}/*" : "arn:aws:s3:::knotify-profile-validation-documents-*/*",
    ]
  }

  statement {
    sid       = "IdentityDocumentBucketList"
    effect    = "Allow"
    actions   = ["s3:ListBucket", "s3:ListBucketVersions"]
    resources = [var.identity_documents_bucket_arn != "" ? var.identity_documents_bucket_arn : "arn:aws:s3:::knotify-profile-validation-documents-*"]
  }

  statement {
    sid    = "IdentityDocumentKey"
    effect = "Allow"
    actions = [
      "kms:GenerateDataKey",
      "kms:Decrypt",
    ]
    resources = [
      var.identity_documents_kms_key_arn != "" ? var.identity_documents_kms_key_arn : "arn:aws:kms:*:*:key/*",
    ]
  }
}

resource "aws_iam_role_policy" "uploads_writer_identity_documents" {
  name   = "uploads-writer-identity-documents"
  role   = aws_iam_role.uploads_writer.name
  policy = data.aws_iam_policy_document.uploads_writer_identity_documents.json
}

# GetSecretValue on the CloudFront signing key secrets so any Lambda using
# sign_photo_url (knotify_obs._sign_url) can fetch the RSA private key PEM.
# ARN fallback patterns used in IAM unit tests (photos_cloudfront module not
# in scope for those tests) — the fallbacks validate but do not match real secrets.
data "aws_iam_policy_document" "uploads_writer_cf_signing_keys" {
  statement {
    sid    = "ReadCFSigningKeys"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      var.male_cf_signing_key_secret_arn != "" ? var.male_cf_signing_key_secret_arn : "${local.sm_arn_prefix}:secret:knotify-*/cf-signing-key-male-*",
      var.female_cf_signing_key_secret_arn != "" ? var.female_cf_signing_key_secret_arn : "${local.sm_arn_prefix}:secret:knotify-*/cf-signing-key-female-*",
    ]
  }
}

resource "aws_iam_role_policy" "uploads_writer_cf_signing_keys" {
  name   = "uploads-writer-cf-signing-keys"
  role   = aws_iam_role.uploads_writer.name
  policy = data.aws_iam_policy_document.uploads_writer_cf_signing_keys.json
}

# ---------------------------------------------------------------------------
# GetSecretValue on the two CloudFront signing key secrets for every Lambda
# that returns display_photo through knotify_obs.photo_visibility (story
# 16.F2.7): match (aurora_reader_match), bookmarks + profile (aurora_writer),
# blocks (blocks_writer), friends (friends_writer), notifications
# (notifications_reader). Exactly those two secrets, nothing else.
# NOTE: aurora_writer is also used by the soft-delete and hard-purge Lambdas, so
# they get the same read access until that role is split.
# ---------------------------------------------------------------------------
locals {
  display_photo_role_names = {
    aurora_reader_match  = aws_iam_role.aurora_reader_match.name
    aurora_writer        = aws_iam_role.aurora_writer.name
    blocks_writer        = aws_iam_role.blocks_writer.name
    friends_writer       = aws_iam_role.friends_writer.name
    notifications_reader = aws_iam_role.notifications_reader.name
  }
}

resource "aws_iam_role_policy" "display_photo_cf_signing_keys" {
  for_each = local.display_photo_role_names

  name   = "display-photo-cf-signing-keys"
  role   = each.value
  policy = data.aws_iam_policy_document.uploads_writer_cf_signing_keys.json
}

# ===========================================================================
# Role: photos_writer (story 16.F2.3)
#
# For the knotify-photos Lambda: the profile photo gallery API and, in the same
# function, the background photo processing.
#
# Permissions:
#   - VPC access (ENI attachment), same as every domain Lambda
#   - GetSecretValue on the app_user credential (users / user_photos access)
#   - GetSecretValue on the CloudFront signing keys (clear URLs for the owner)
#   - S3 object access on both photo buckets: PutObject (presigned POST signing,
#     variants, main copy), GetObject (read the original, copy source),
#     DeleteObject (original, variants, main folder). ListBucket is granted
#     only so a missing original answers NoSuchKey instead of AccessDenied;
#     the handler never lists.
#   - lambda:InvokeFunction on its own function: `complete` starts the
#     processing with an asynchronous self-invoke. The ARN is built from the
#     deterministic function name; a reference to the function would be a
#     dependency cycle (function -> role -> function).
# ===========================================================================

resource "aws_iam_role" "photos_writer" {
  name               = "knotify-${var.environment}-photos-writer"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "photos_writer_vpc_access" {
  role       = aws_iam_role.photos_writer.name
  policy_arn = local.vpc_access_policy_arn
}

data "aws_iam_policy_document" "photos_writer_secrets" {
  statement {
    sid    = "ReadAppUserCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*",
    ]
  }

  statement {
    sid    = "ReadCFSigningKeys"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      var.male_cf_signing_key_secret_arn != "" ? var.male_cf_signing_key_secret_arn : "${local.sm_arn_prefix}:secret:knotify-*/cf-signing-key-male-*",
      var.female_cf_signing_key_secret_arn != "" ? var.female_cf_signing_key_secret_arn : "${local.sm_arn_prefix}:secret:knotify-*/cf-signing-key-female-*",
    ]
  }
}

resource "aws_iam_role_policy" "photos_writer_secrets" {
  name   = "photos-writer-secrets"
  role   = aws_iam_role.photos_writer.name
  policy = data.aws_iam_policy_document.photos_writer_secrets.json
}

data "aws_iam_policy_document" "photos_writer_s3" {
  statement {
    sid    = "PhotoObjects"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
    ]
    resources = [
      var.male_photo_bucket_arn != "" ? "${var.male_photo_bucket_arn}/*" : "arn:aws:s3:::knotify-photos-male-*/*",
      var.female_photo_bucket_arn != "" ? "${var.female_photo_bucket_arn}/*" : "arn:aws:s3:::knotify-photos-female-*/*",
    ]
  }

  statement {
    sid    = "PhotoBucketsList"
    effect = "Allow"
    actions = [
      "s3:ListBucket",
    ]
    resources = [
      var.male_photo_bucket_arn != "" ? var.male_photo_bucket_arn : "arn:aws:s3:::knotify-photos-male-*",
      var.female_photo_bucket_arn != "" ? var.female_photo_bucket_arn : "arn:aws:s3:::knotify-photos-female-*",
    ]
  }
}

resource "aws_iam_role_policy" "photos_writer_s3" {
  name   = "photos-writer-s3"
  role   = aws_iam_role.photos_writer.name
  policy = data.aws_iam_policy_document.photos_writer_s3.json
}

data "aws_iam_policy_document" "photos_writer_self_invoke" {
  statement {
    sid    = "InvokeOwnFunctionAsync"
    effect = "Allow"
    actions = [
      "lambda:InvokeFunction",
    ]
    resources = [
      "arn:${data.aws_partition.current.partition}:lambda:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:function:knotify-photos-${var.environment}",
    ]
  }
}

resource "aws_iam_role_policy" "photos_writer_self_invoke" {
  name   = "photos-writer-self-invoke"
  role   = aws_iam_role.photos_writer.name
  policy = data.aws_iam_policy_document.photos_writer_self_invoke.json
}

# ===========================================================================
# Role: news_ingest (story 16.F5.1)
#
# For the news_ingest Lambda (hourly EventBridge schedule): reads the reviewed
# feed list shipped inside the function, fetches feeds and article pages from
# the public internet, and writes articles to the NewsArticles table.
#
# OUTSIDE the VPC: it needs the internet and uses no database. Basic execution
# (CloudWatch Logs) is enough. Per-feed metrics are CloudWatch Embedded Metric
# Format log lines, so the role needs no cloudwatch:PutMetricData.
#
# DynamoDB, NewsArticles only:
#   dynamodb:Query   - the URLs already stored for a category (dedupe)
#   dynamodb:PutItem - write a new article
# ===========================================================================

resource "aws_iam_role" "news_ingest" {
  name               = "knotify-${var.environment}-news-ingest"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "news_ingest_basic_execution" {
  role       = aws_iam_role.news_ingest.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "news_ingest_dynamodb" {
  statement {
    sid    = "NewsArticlesQueryAndPut"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
      "dynamodb:PutItem",
    ]
    resources = [
      var.news_articles_table_arn != "" ? var.news_articles_table_arn : "arn:${data.aws_partition.current.partition}:dynamodb:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:table/NewsArticles",
    ]
  }
}

resource "aws_iam_role_policy" "news_ingest_dynamodb" {
  name   = "news-ingest-dynamodb"
  role   = aws_iam_role.news_ingest.name
  policy = data.aws_iam_policy_document.news_ingest_dynamodb.json
}

# ===========================================================================
# Role: news_reader (story 16.F5.2)
#
# For the news_reader Lambda behind GET /v1/news. Reads the NewsArticles table
# and nothing else: no Postgres, no secrets, no other table, no writes.
#
# In the VPC (private subnets + lambda SG) to reach the DynamoDB gateway
# endpoint, same as push_tokens; vpc_config is null with Supabase.
#
# DynamoDB, NewsArticles only:
#   dynamodb:Query - the last 7 days of one category (no GSI, so the table ARN
#                    is enough)
# ===========================================================================

resource "aws_iam_role" "news_reader" {
  name               = "knotify-${var.environment}-news-reader"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "news_reader_vpc_access" {
  role       = aws_iam_role.news_reader.name
  policy_arn = local.vpc_access_policy_arn
}

data "aws_iam_policy_document" "news_reader_dynamodb" {
  statement {
    sid    = "NewsArticlesQuery"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
    ]
    resources = [
      var.news_articles_table_arn != "" ? var.news_articles_table_arn : "arn:${data.aws_partition.current.partition}:dynamodb:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:table/NewsArticles",
    ]
  }
}

resource "aws_iam_role_policy" "news_reader_dynamodb" {
  name   = "news-reader-dynamodb"
  role   = aws_iam_role.news_reader.name
  policy = data.aws_iam_policy_document.news_reader_dynamodb.json
}

# ===========================================================================
# Role: reels_reader (story 16.F6.2)
#
# For the reels_reader Lambda behind GET /v1/reels. Reads the Reels table and
# nothing else: no Postgres, no secrets, no other table, no writes.
#
# In the VPC (private subnets + lambda SG) to reach the DynamoDB gateway
# endpoint, same as news_reader; vpc_config is null with Supabase.
#
# DynamoDB, Reels only:
#   dynamodb:Query - every reel of the feed (no GSI, so the table ARN is enough)
# ===========================================================================

resource "aws_iam_role" "reels_reader" {
  name               = "knotify-${var.environment}-reels-reader"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "reels_reader_vpc_access" {
  role       = aws_iam_role.reels_reader.name
  policy_arn = local.vpc_access_policy_arn
}

data "aws_iam_policy_document" "reels_reader_dynamodb" {
  statement {
    sid    = "ReelsQuery"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
    ]
    resources = [
      var.reels_table_arn != "" ? var.reels_table_arn : "arn:${data.aws_partition.current.partition}:dynamodb:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:table/Reels",
    ]
  }
}

resource "aws_iam_role_policy" "reels_reader_dynamodb" {
  name   = "reels-reader-dynamodb"
  role   = aws_iam_role.reels_reader.name
  policy = data.aws_iam_policy_document.reels_reader_dynamodb.json
}

# ===========================================================================
# Role: reels_ingest (story 16.F6.1)
#
# For the reels_ingest Lambda (3-hourly ingest, daily recheck, daily discovery,
# and on-demand runs). Calls the YouTube Data API over the public internet,
# reads the API key from Secrets Manager and keeps two DynamoDB tables.
#
# OUTSIDE the VPC: it needs the internet and uses no database. Basic execution
# (CloudWatch Logs) is enough. Metrics are CloudWatch Embedded Metric Format log
# lines, so the role needs no cloudwatch:PutMetricData.
#
# DynamoDB, exact table ARNs (neither table has a GSI):
#   Reels         Query      - which videos are stored; the recheck's list
#                 PutItem    - store a new Short
#                 DeleteItem - remove a video that no longer qualifies
#   ReelChannels  Scan       - the channel list, read on every run
#                 PutItem    - a discovered candidate (conditional: never overwrites)
#                 UpdateItem - last_ingested_at / last_error after each channel
#
# Secrets Manager: GetSecretValue on the one YouTube key secret. The ARN ends in
# the six random characters Secrets Manager appends to every secret name.
# ===========================================================================

resource "aws_iam_role" "reels_ingest" {
  name               = "knotify-${var.environment}-reels-ingest"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "reels_ingest_basic_execution" {
  role       = aws_iam_role.reels_ingest.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "reels_ingest_dynamodb" {
  statement {
    sid    = "ReelsQueryPutDelete"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
      "dynamodb:PutItem",
      "dynamodb:DeleteItem",
    ]
    resources = [
      var.reels_table_arn != "" ? var.reels_table_arn : "arn:${data.aws_partition.current.partition}:dynamodb:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:table/Reels",
    ]
  }

  statement {
    sid    = "ReelChannelsScanPutUpdate"
    effect = "Allow"
    actions = [
      "dynamodb:Scan",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
    ]
    resources = [
      var.reel_channels_table_arn != "" ? var.reel_channels_table_arn : "arn:${data.aws_partition.current.partition}:dynamodb:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:table/ReelChannels",
    ]
  }
}

resource "aws_iam_role_policy" "reels_ingest_dynamodb" {
  name   = "reels-ingest-dynamodb"
  role   = aws_iam_role.reels_ingest.name
  policy = data.aws_iam_policy_document.reels_ingest_dynamodb.json
}

data "aws_iam_policy_document" "reels_ingest_youtube_key" {
  statement {
    sid       = "ReadYouTubeApiKey"
    effect    = "Allow"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["${local.sm_arn_prefix}:secret:${var.youtube_api_key_secret_name}-??????"]
  }
}

resource "aws_iam_role_policy" "reels_ingest_youtube_key" {
  name   = "reels-ingest-youtube-key"
  role   = aws_iam_role.reels_ingest.name
  policy = data.aws_iam_policy_document.reels_ingest_youtube_key.json
}

# ===========================================================================
# Role: notifications_reader (story 15.F2.2)
#
# Also reads the app_user Postgres credential (secretsmanager:GetSecretValue)
# for the actor-profile enrichment on GET /v1/notifications.
#
# For the knotify-notifications Lambda that serves:
#   GET  /v1/notifications?limit=N    — newest rows for the caller
#   POST /v1/notifications/mark-all-read — bulk set read_at on unread rows
#
# INSIDE the VPC: placed in private subnets with the lambda security group
# to reach the DynamoDB VPC endpoint (consistent with push_tokens and other
# REST Lambdas that access DynamoDB but not Aurora).
# Shed VPC cost when use_supabase=true via the optional vpc_config variable
# on the module (same pattern as push_tokens).
#
# Least-privilege DynamoDB permissions on the Notifications table only:
#   dynamodb:Query      — GET /v1/notifications (main table, newest-first)
#                         + mark-all-read (UnreadIndex GSI, fetch unread rows)
#   dynamodb:UpdateItem — mark-all-read (set read_at on each unread row)
#
# Both actions are scoped to the Notifications table ARN.  The GSI does not
# require a separate ARN — Query on a GSI is covered by the table ARN with
# /index/* or by the table ARN alone (AWS will accept either; table ARN is
# simpler and correct per IAM docs).
# ===========================================================================

resource "aws_iam_role" "notifications_reader" {
  name               = "knotify-${var.environment}-notifications-reader"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# VPC access — Lambda runs inside the VPC (private subnets + lambda SG)
# to reach the DynamoDB VPC endpoint.  Consistent with push_tokens.
resource "aws_iam_role_policy_attachment" "notifications_reader_vpc_access" {
  role       = aws_iam_role.notifications_reader.name
  policy_arn = local.vpc_access_policy_arn
}

# DynamoDB Query + UpdateItem on Notifications — scoped to exact table ARN.
# Default wildcard fallback is used only in isolated IAM unit tests.
data "aws_iam_policy_document" "notifications_reader_dynamodb" {
  statement {
    sid    = "NotificationsQueryAndUpdate"
    effect = "Allow"
    actions = [
      "dynamodb:Query",
      "dynamodb:UpdateItem",
    ]
    resources = [
      var.notifications_table_arn != "" ? var.notifications_table_arn : "arn:aws:dynamodb:*:*:table/Notifications",
      # Include the UnreadIndex GSI ARN so Query on the GSI is explicitly allowed.
      var.notifications_table_arn != "" ? "${var.notifications_table_arn}/index/UnreadIndex" : "arn:aws:dynamodb:*:*:table/Notifications/index/UnreadIndex",
    ]
  }
}

resource "aws_iam_role_policy" "notifications_reader_dynamodb" {
  name   = "notifications-reader-dynamodb"
  role   = aws_iam_role.notifications_reader.name
  policy = data.aws_iam_policy_document.notifications_reader_dynamodb.json
}

# Allow reading the app_user credential so GET /v1/notifications can look up
# actor profiles in Postgres. Same pattern as can_request_reader.
data "aws_iam_policy_document" "notifications_reader_app_user_credential" {
  statement {
    sid       = "ReadAppUserCredential"
    effect    = "Allow"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*"]
  }
}

resource "aws_iam_role_policy" "notifications_reader_app_user_credential" {
  name   = "notifications-reader-app-user-credential"
  role   = aws_iam_role.notifications_reader.name
  policy = data.aws_iam_policy_document.notifications_reader_app_user_credential.json
}

# ===========================================================================
# Role: can_request_reader (story 15.F4.3)
#
# For the knotify-can-request Lambda that serves:
#   GET /v1/users/{userId}/can-request
#
# Read-only preflight: runs five SELECT queries against Postgres
# (blocks, users, friendships, friend_requests) using the app_user credential.
# No DynamoDB, no S3, no CloudFront — Postgres read-only access only.
#
# INSIDE the VPC: placed in private subnets with the lambda security group
# to reach the Postgres endpoint (Supabase pooler in dev, Aurora in prod).
#
# Least-privilege:
#   secretsmanager:GetSecretValue  — app_user credential only (same wildcard
#                                    as other Aurora-reading Lambdas)
#   VPC execution policy           — ENI create/delete for VPC attachment
# ===========================================================================

resource "aws_iam_role" "can_request_reader" {
  name               = "knotify-${var.environment}-can-request-reader"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

# VPC access — Lambda runs inside the VPC to reach the Postgres endpoint.
resource "aws_iam_role_policy_attachment" "can_request_reader_vpc_access" {
  role       = aws_iam_role.can_request_reader.name
  policy_arn = local.vpc_access_policy_arn
}

# Allow reading the app_user credential so the Lambda can connect to Postgres.
# Same wildcard pattern as all other Aurora/Supabase-reading Lambdas.
data "aws_iam_policy_document" "can_request_reader_app_user_credential" {
  statement {
    sid    = "ReadAppUserCredential"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      "${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*",
    ]
  }
}

resource "aws_iam_role_policy" "can_request_reader_app_user_credential" {
  name   = "can-request-reader-app-user-credential"
  role   = aws_iam_role.can_request_reader.name
  policy = data.aws_iam_policy_document.can_request_reader_app_user_credential.json
}

# ===========================================================================
# Role: delete_user_files (story 16.F7.1)
#
# For the knotify-delete-user-files Lambda: the account-deletion step that
# removes every version of a user's files from both photo buckets and the
# identity-document bucket. It only lists versions and deletes them by version
# id, so it needs exactly two S3 actions and nothing else:
#   s3:ListBucketVersions  on each bucket
#   s3:DeleteObjectVersion on the objects of each bucket
# It is NOT granted s3:GetObject / s3:GetObjectVersion / s3:PutObject, so it
# cannot read or write a document. The document bucket's own policy denies
# those three actions to every principal except uploads_writer and does not need
# to change for this role. Deleting a version needs no KMS permission.
#
# OUTSIDE the VPC (S3 only, no database): AWSLambdaBasicExecutionRole is enough,
# same as the other DynamoDB-only deletion steps.
# ===========================================================================

resource "aws_iam_role" "delete_user_files" {
  name               = "knotify-${var.environment}-delete-user-files"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "delete_user_files_basic_execution" {
  role       = aws_iam_role.delete_user_files.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "delete_user_files_s3" {
  statement {
    sid       = "ListVersionsOfUserFileBuckets"
    effect    = "Allow"
    actions   = ["s3:ListBucketVersions"]
    resources = local.delete_user_files_bucket_arns
  }

  statement {
    sid       = "DeleteVersionsOfUserFiles"
    effect    = "Allow"
    actions   = ["s3:DeleteObjectVersion"]
    resources = [for arn in local.delete_user_files_bucket_arns : "${arn}/*"]
  }
}

resource "aws_iam_role_policy" "delete_user_files_s3" {
  name   = "delete-user-files-s3"
  role   = aws_iam_role.delete_user_files.name
  policy = data.aws_iam_policy_document.delete_user_files_s3.json
}

# ===========================================================================
# Role: orphan_photo_sweep (story 16.F7.1)
#
# For the knotify-orphan-photo-sweep Lambda (daily). Reads user_photos to learn
# which photo ids still have a row, lists object versions in the two PHOTO
# buckets and deletes the versions of orphan photo folders. It has no access to
# the identity-document bucket. VPC-attached like every Lambda that opens a
# database connection.
# ===========================================================================

resource "aws_iam_role" "orphan_photo_sweep" {
  name               = "knotify-${var.environment}-orphan-photo-sweep"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
}

resource "aws_iam_role_policy_attachment" "orphan_photo_sweep_vpc_access" {
  role       = aws_iam_role.orphan_photo_sweep.name
  policy_arn = local.vpc_access_policy_arn
}

data "aws_iam_policy_document" "orphan_photo_sweep_app_user_credential" {
  statement {
    sid       = "ReadAppUserCredential"
    effect    = "Allow"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["${local.sm_arn_prefix}:secret:knotify-${var.environment}-app-user-credential-*"]
  }
}

resource "aws_iam_role_policy" "orphan_photo_sweep_app_user_credential" {
  name   = "orphan-photo-sweep-app-user-credential"
  role   = aws_iam_role.orphan_photo_sweep.name
  policy = data.aws_iam_policy_document.orphan_photo_sweep_app_user_credential.json
}

data "aws_iam_policy_document" "orphan_photo_sweep_s3" {
  statement {
    sid       = "ListVersionsOfPhotoBuckets"
    effect    = "Allow"
    actions   = ["s3:ListBucketVersions"]
    resources = local.photo_bucket_arns
  }

  statement {
    sid       = "DeleteVersionsOfOrphanPhotos"
    effect    = "Allow"
    actions   = ["s3:DeleteObjectVersion"]
    resources = [for arn in local.photo_bucket_arns : "${arn}/*"]
  }
}

resource "aws_iam_role_policy" "orphan_photo_sweep_s3" {
  name   = "orphan-photo-sweep-s3"
  role   = aws_iam_role.orphan_photo_sweep.name
  policy = data.aws_iam_policy_document.orphan_photo_sweep_s3.json
}
