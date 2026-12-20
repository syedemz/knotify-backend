provider "aws" {
  region = "eu-central-1"

  default_tags {
    tags = {
      Project     = "knotify"
      Environment = var.environment
      ManagedBy   = "terraform"
      Owner       = "knotify-team"
    }
  }
}

# ---------------------------------------------------------------------------
# us-east-1 provider alias — story 5.0
#
# CloudFront-scoped WAF (story 5.4) and CloudFront viewer certificates
# (story 5.2) must reside in us-east-1 regardless of the environment's
# primary region. This alias is the canonical Terraform pattern for that
# constraint. The alias is a no-op until story 5.2 and story 5.4 reference
# it via `providers = { aws.us_east_1 = aws.us_east_1 }` in their module
# calls. Modules that accept the alias declare
# `configuration_aliases = [aws.us_east_1]` in their required_providers block.
# ---------------------------------------------------------------------------

provider "aws" {
  alias  = "us_east_1"
  region = "us-east-1"

  default_tags {
    tags = {
      Project     = "knotify"
      Environment = var.environment
      ManagedBy   = "terraform"
      Owner       = "knotify-team"
    }
  }
}

# ---------------------------------------------------------------------------
# Database-side Lambda inputs — phase 14 (Supabase alternative).
#
# These locals are the single source of truth for every Aurora-using Lambda
# module's env vars and vpc_config. The use_supabase flag picks which branch
# resolves; every Lambda module below reads from these locals instead of
# carrying its own ternary.
#
# INVARIANT: when use_supabase = true, db_vpc_config is null (Lambdas run
# outside the VPC and reach Supabase over the public internet). When false,
# vpc_config is populated from the networking module's outputs.
# ---------------------------------------------------------------------------

locals {
  db_env_vars = var.use_supabase ? {
    USE_SUPABASE    = "true"
    SUPABASE_HOST   = var.supabase_host
    SUPABASE_PORT   = tostring(var.supabase_port)
    SUPABASE_DBNAME = var.supabase_dbname
    DB_SECRET_ARN   = one(module.supabase[*].secret_arn)
    } : {
    USE_SUPABASE  = "false"
    AURORA_HOST   = one(module.aurora[*].cluster_endpoint)
    AURORA_PORT   = tostring(one(module.aurora[*].port))
    AURORA_DBNAME = one(module.aurora[*].database_name)
    DB_SECRET_ARN = one(module.aurora[*].master_user_secret_arn)
  }

  db_vpc_config = var.use_supabase ? null : {
    subnet_ids         = one(module.networking[*].private_subnet_ids)
    security_group_ids = [one(module.networking[*].lambda_security_group_id)]
  }

  # CloudFront signing config for knotify_obs.photo_visibility (story 16.F2.7).
  # Merged into every Lambda that returns display_photo. The role of each of those
  # Lambdas also gets GetSecretValue on exactly the two secrets (iam_roles module).
  photo_signing_env = {
    MALE_CF_DOMAIN               = module.photos_cloudfront.male_cf_domain
    FEMALE_CF_DOMAIN             = module.photos_cloudfront.female_cf_domain
    MALE_CF_KEY_PAIR_ID          = module.photos_cloudfront.male_cf_key_pair_id
    FEMALE_CF_KEY_PAIR_ID        = module.photos_cloudfront.female_cf_key_pair_id
    MALE_CF_SIGNING_KEY_SECRET   = module.photos_cloudfront.male_cf_signing_key_secret_name
    FEMALE_CF_SIGNING_KEY_SECRET = module.photos_cloudfront.female_cf_signing_key_secret_name
  }
}

module "networking" {
  count = var.use_supabase ? 0 : 1

  source      = "../../modules/networking"
  environment = var.environment
}

# ---------------------------------------------------------------------------
# Aurora Serverless v2 cluster — story 2.1 module wired to networking outputs.
# The security group and subnet group are produced by the networking module
# (phase 1 story 1.3) so this module has no direct VPC dependency; it
# receives only the resource references it needs.
# ---------------------------------------------------------------------------

module "aurora" {
  count = var.use_supabase ? 0 : 1

  source = "../../modules/aurora"

  environment        = var.environment
  cluster_identifier = "knotify-${var.environment}-aurora"
  database_name      = "knotify"

  # Networking — supplied by the phase-1 networking module outputs
  aurora_security_group_id = one(module.networking[*].aurora_security_group_id)
  db_subnet_group_name     = one(module.networking[*].db_subnet_group_name)

  # ACU bounds — per dev.tfvars (0.5 / 2.0)
  min_acu = var.aurora_min_acu
  max_acu = var.aurora_max_acu

  # Environment-specific safety flags — all relaxed for dev
  deletion_protection     = var.aurora_deletion_protection
  skip_final_snapshot     = var.aurora_skip_final_snapshot
  apply_immediately       = var.aurora_apply_immediately
  backup_retention_period = var.aurora_backup_retention_period

  # Postgres log retention — dev keeps a short window to limit CloudWatch cost
  postgresql_log_retention_days = var.aurora_postgresql_log_retention_days

  # Data API — enabled in dev so the deletion E2E test (story 9.13) can hit
  # Aurora from outside the VPC. Prod main.tf does NOT set this (stays false).
  enable_data_api = true
}

# ---------------------------------------------------------------------------
# Supabase credential secret — phase 14.
# Deployed only when use_supabase = true. Mutually exclusive with Aurora.
# The module creates exactly one Secrets Manager secret for the Supabase
# pooler credential; the real password is injected post-apply via CLI
# (story 14.12) and never stored in Terraform state (lifecycle.ignore_changes).
# ---------------------------------------------------------------------------

module "supabase" {
  count = var.use_supabase ? 1 : 0

  source = "../../modules/supabase"

  environment = var.environment
  username    = var.supabase_username
}

# ---------------------------------------------------------------------------
# DynamoDB tables — story 2.10–2.13 module.
# No networking dependency; DynamoDB is a regional managed service accessed
# via the VPC endpoint provisioned by the networking module.
# ---------------------------------------------------------------------------

module "dynamodb" {
  source = "../../modules/dynamodb"

  environment  = var.environment
  project_name = "knotify"

  # Safety flags — per dev.tfvars (PITR and deletion protection both off)
  point_in_time_recovery_enabled = var.dynamodb_point_in_time_recovery
  deletion_protection_enabled    = var.dynamodb_deletion_protection
}

# ---------------------------------------------------------------------------
# Shared Lambda layers — story 3.2 (observability) and story 3.3 (db)
# ---------------------------------------------------------------------------

module "observability_layer" {
  source = "../../modules/layers/observability"

  environment = var.environment
  zip_path    = "${path.module}/../../../build/knotify-observability-layer.zip"
}

module "db_layer" {
  source = "../../modules/layers/db"

  environment = var.environment
  zip_path    = "${path.module}/../../../build/knotify-db-layer.zip"
}

module "image_layer" {
  source = "../../modules/layers/image"

  environment = var.environment
  zip_path    = "${path.module}/../../../build/knotify-image-layer.zip"
}

# ---------------------------------------------------------------------------
# IAM roles — story 3.4
# All roles are scaffolded here. Phases 6–9 consume aurora_reader/writer,
# dynamodb_*, and stepfn_task. cognito_trigger and db_migrator are consumed
# by stories 3.6 and 3.7 respectively.
# ---------------------------------------------------------------------------

module "iam_roles" {
  source = "../../modules/iam_roles"

  environment                     = var.environment
  aurora_master_user_secret_arn   = try(one(module.aurora[*].master_user_secret_arn), "")
  supabase_master_user_secret_arn = try(one(module.supabase[*].secret_arn), "")

  # Scopes aurora_writer's cognito-idp:AdminUpdateUserAttributes to this pool
  # only. Sourced from the cognito module output (story 7.0b).
  cognito_user_pool_arn = module.cognito.user_pool_arn

  # Scopes aurora_writer's lambda:InvokeFunction to the refresh Lambda ARN
  # only (story 7.4). Terraform resolves the forward reference from the
  # refresh_deck_view module declared later in this file.
  refresh_lambda_arn = module.refresh_deck_view.function_arn

  # Scope chat_resolver DynamoDB permissions to exact table ARNs (story 8.0).
  # Sourced from the dynamodb module outputs added in story 8.0.

  # Scope appsync_chat_resolver_invoke's lambda:InvokeFunction to the exact
  # chat_resolver Lambda ARN (story 8.1). Forward reference — Terraform
  # resolves this after the chat_resolver module is declared below.
  chat_resolver_lambda_arn = module.chat_resolver.lambda_arn

  # Scope room_state_publisher DynamoDB stream actions to ChatRooms stream ARN
  # (story 8.9a). Stream ARN is now output by the dynamodb module.
  chat_rooms_stream_arn = module.dynamodb.chat_rooms_stream_arn

  # Scope room_state_publisher AppSync publish permissions to the exact
  # publish-mutation field ARNs (story 8.9a). API ARN sourced from appsync module.
  appsync_api_arn = module.appsync.api_arn

  # Scope notifications_publisher DynamoDB stream actions to Notifications stream ARN
  # (story 8.9c). Stream ARN sourced from dynamodb module outputs.tf:61.
  notifications_stream_arn = module.dynamodb.notifications_stream_arn

  # Scope push_fanout DynamoDB stream actions to ChatMessages stream ARN (story 8.10).
  chat_messages_stream_arn = module.dynamodb.chat_messages_stream_arn

  # Scope push_fanout DynamoDB data-plane permissions on PushNotificationTokens (story 8.10).
  push_notification_tokens_table_arn = module.dynamodb.push_notification_tokens_arn

  # Scope the news_ingest role's PutItem and Query to the NewsArticles table (story 16.F5.1).
  news_articles_table_arn = module.dynamodb.news_articles_arn

  # Scope the reels_ingest role to the two reels tables and the YouTube key secret (story 16.F6.1).
  reels_table_arn             = module.dynamodb.reels_arn
  reel_channels_table_arn     = module.dynamodb.reel_channels_arn
  youtube_api_key_secret_name = var.youtube_api_key_secret_name

  # expo_push_secret_arn is intentionally omitted in dev (no Expo prod credential).
  # The IAM policy uses a wildcard fallback pattern that validates but won't match
  # any real secret in the dev account.

  # Scope stepfn_deletion_exec role's lambda:InvokeFunction to all deletion task ARNs
  # and its logs:* to the Step Functions log group (story 9.1).
  # Forward references: Terraform resolves these after the Lambda modules are declared.
  deletion_task_lambda_arns = [
    module.validate_deletion_request.lambda_arn,
    module.cognito_user_state.lambda_arn,
    module.deactivate_chat_rooms.lambda_arn,
    module.soft_delete_aurora.lambda_arn,
    module.delete_dynamodb_personal_data.lambda_arn,
    module.delete_user_files.lambda_arn,
    module.anonymize_chat_messages.lambda_arn,
    module.hard_delete_user_chat_messages.lambda_arn,
    module.hard_purge.lambda_arn,
    module.write_audit_log.lambda_arn,
  ]
  deletion_sfn_log_group_arn = module.step_functions.log_group_arn

  # Scope write_audit_log role's dynamodb:PutItem to account_deletion_audit (story 9.8).
  account_deletion_audit_table_arn = module.dynamodb.account_deletion_audit_arn

  # Scope deletion_initiator role's states:StartExecution/DescribeExecution to
  # the account-deletion state machine ARN (story 9.9).
  deletion_state_machine_arn = module.step_functions.state_machine_arn

  # Scope dynamodb table ARNs for deletion Lambda roles (stories 9.4, 9.6, 9.7).
  chat_rooms_table_arn           = module.dynamodb.chat_rooms_arn
  chat_room_membership_table_arn = module.dynamodb.chat_room_membership_arn
  chat_messages_table_arn        = module.dynamodb.chat_messages_arn
  notifications_table_arn        = module.dynamodb.notifications_arn

  # Scope uploads_writer role's s3:PutObject to the two photo bucket ARNs (story 15.F1.5).
  # Forward references — Terraform resolves these after module "s3" is declared below.
  male_photo_bucket_arn   = module.s3.male_bucket_arn
  female_photo_bucket_arn = module.s3.female_bucket_arn

  # Scope uploads_writer role's secretsmanager:GetSecretValue to the CF signing key
  # secrets (story 15.F1.6). Forward references resolved after module "photos_cloudfront".
  male_cf_signing_key_secret_arn   = module.photos_cloudfront.male_cf_signing_key_secret_arn
  female_cf_signing_key_secret_arn = module.photos_cloudfront.female_cf_signing_key_secret_arn

  # Scope uploads_writer role's access to the identity-document bucket and its KMS
  # key (story 16.F3.1). No other role is given either.
  identity_documents_bucket_arn  = module.identity_documents.bucket_arn
  identity_documents_kms_key_arn = module.identity_documents.kms_key_arn
}

# ---------------------------------------------------------------------------
# db_migrator Lambda — story 3.7
#
# Applies yoyo migrations against the dev Aurora cluster and rotates the
# app_user password in Secrets Manager on every deployment where migrations
# or the Lambda code change (controlled by null_resource.db_migrator_invoke
# triggers below).
#
# memory_size=1024 and timeout=300 allow headroom for the largest migration
# plus the HNSW index build on the users table.
# ---------------------------------------------------------------------------

module "db_migrator" {
  source = "../../modules/lambda"

  function_name = "knotify-db-migrator-${var.environment}"
  handler       = "handler.handler"
  filename      = "${path.module}/../../../build/db_migrator.zip"
  memory_size   = 1024
  timeout       = 300

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  role_arn = module.iam_roles.role_arns["db_migrator"]

  # The VPC config must include the aurora_security_group_id so the Lambda
  # ENI can reach Aurora on port 5432. The Lambda SG is also included so
  # outbound Secrets Manager calls route through the VPC Interface Endpoint.
  # db_migrator needs both SGs (aurora + lambda); local.db_vpc_config only
  # carries lambda_security_group_id (sufficient for app_user Lambdas). An
  # inline ternary is used here to preserve the two-SG requirement.
  vpc_config = var.use_supabase ? null : {
    subnet_ids = one(module.networking[*].private_subnet_ids)
    security_group_ids = [
      one(module.networking[*].lambda_security_group_id),
      one(module.networking[*].aurora_security_group_id),
    ]
  }

  environment_variables = merge(local.db_env_vars, {
    # ARN of the Aurora master credential (Aurora-managed rotation).
    # Fetched via the Interface VPC Endpoint (story 3.0).
    # Kept as AURORA_MASTER_SECRET_ARN (not DB_SECRET_ARN) so the migrator
    # handler reads the correct key without code changes (phase 14 option-a).
    AURORA_MASTER_SECRET_ARN = one(module.aurora[*].master_user_secret_arn)

    # Friendly name of the app_user credential secret to create/update.
    # The migrator writes this secret on first run (CreateSecret) and
    # rotates it on subsequent runs (PutSecretValue).
    APP_USER_SECRET_NAME = "knotify-${var.environment}-app-user-credential"

    # Friendly name of the aurora_refresh credential secret to create/update
    # (story 7.4). Mirrors APP_USER_SECRET_NAME pattern — same create-or-update
    # idempotency; no new abstraction.
    AURORA_REFRESH_SECRET_NAME = "knotify-${var.environment}-aurora-refresh-credential"
  })
}

# ---------------------------------------------------------------------------
# null_resource — invoke db_migrator once per apply when migrations or code
# change.
#
# triggers:
#   migrations_hash  — sha256 of all migration file contents; fires when any
#                      .sql file is added, edited, or deleted.
#   lambda_version   — published Lambda version number; fires when the
#                      function code or configuration changes.
#
# Without triggers the null_resource would fire on every apply.  With them,
# it re-runs only when there is a meaningful change to apply — new migrations
# or a code update.  This avoids spurious password rotations on no-op applies.
#
# The local-exec runs `aws lambda invoke` against the LIVE alias and fails the
# apply when:
#   - the invoke itself errors (non-zero exit from the CLI), or
#   - the CLI's structured response includes a FunctionError (the Lambda
#     raised an unhandled exception). Without this second check the apply
#     reports success even though the migrator returned an error payload —
#     `aws lambda invoke` only signals invocation failures via its exit code,
#     not Lambda-side errors.
# The invocation metadata (StatusCode, FunctionError, ExecutedVersion) is
# captured to invoke_meta.json; the response payload is in out.json. Both are
# catted to the apply log for visibility.
# ---------------------------------------------------------------------------

resource "null_resource" "db_migrator_invoke" {
  # Unconditional — handler is now backend-aware (story 14.13). When
  # use_supabase=true the handler reads DB_SECRET_ARN and connects to
  # Supabase; when false it reads AURORA_MASTER_SECRET_ARN and connects to
  # Aurora. Both paths apply the same yoyo migrations and rotate role
  # passwords. The null_resource fires on every migration-file hash change
  # or Lambda version bump regardless of which backend is active.

  triggers = {
    migrations_hash = sha256(jsonencode([
      for f in sort(fileset("${path.module}/../../../infrastructure/db/migrations", "*.sql")) :
      filesha256("${path.module}/../../../infrastructure/db/migrations/${f}")
    ]))
    lambda_version = module.db_migrator.function_version
  }

  # The invoke is retried up to 6 times with a 45s wait between attempts
  # (~4 min total budget). Two distinct transient failure modes are absorbed
  # here:
  #
  #   1. Post-modify Lambda warm-up — after Terraform Modifies the Lambda +
  #      alias, the first invoke can race against AWS-side ENI/version
  #      propagation: outbound TCP to Aurora black-holes (Connection timed
  #      out at ~16s with no SYN-ACK). Resolves within ~30s.
  #
  #   2. Aurora cold boot after a destroy round-trip — when the cluster is
  #      created from scratch in the same apply, RDS reports "available" as
  #      soon as the instance is provisioned, but cross-VPC DNS propagation
  #      to the Lambda's resolver and PostgreSQL accepting connections both
  #      lag the API status by 2-4 min. The cluster waiter doesn't help —
  #      only actual connection attempts prove reachability. Observed
  #      progression: attempt 1 = DNS NXDOMAIN, attempt 3 = Connection
  #      refused, attempt 4+ = success.
  #
  # Without this retry the apply fails non-deterministically on every code
  # change and reliably on every destroy-then-recreate even though the
  # migrator is healthy.
  provisioner "local-exec" {
    command = <<-EOT
      max_attempts=6
      attempt=1
      while [ $attempt -le $max_attempts ]; do
        echo "=== invoke attempt $attempt of $max_attempts ==="
        aws lambda invoke \
          --cli-read-timeout 0 \
          --cli-connect-timeout 60 \
          --function-name knotify-db-migrator-${var.environment} \
          --qualifier live \
          --payload '{}' \
          out.json > invoke_meta.json
        echo "=== invoke metadata ==="
        cat invoke_meta.json
        echo
        echo "=== response payload ==="
        cat out.json
        echo
        if jq -e '.FunctionError' invoke_meta.json > /dev/null 2>&1; then
          if [ $attempt -lt $max_attempts ]; then
            echo "WARN: db_migrator returned a FunctionError; retrying in 45s (transient ENI/version propagation or Aurora cold boot)" >&2
            sleep 45
            attempt=$((attempt + 1))
            continue
          else
            echo "ERROR: db_migrator Lambda returned a FunctionError on all $max_attempts attempts; failing apply" >&2
            exit 1
          fi
        fi
        echo "=== invoke succeeded on attempt $attempt ==="
        exit 0
      done
    EOT
  }

  depends_on = [module.db_migrator]
}

# ---------------------------------------------------------------------------
# cognito_post_confirmation Lambda — story 3.6
#
# Built and deployed here. The Cognito User Pool trigger wiring and the
# aws_lambda_permission granting cognito-idp.amazonaws.com invoke rights
# live in module.cognito (story 4.3) — see below.
#
# The Lambda connects as app_user using the knotify-dev-app-user-credential
# secret, which is created by the db_migrator Lambda in story 3.7.
# DB_SECRET_NAME uses the friendly Secrets Manager secret name — boto3
# resolves by name (wildcard ARN strings are not accepted by GetSecretValue).
# ---------------------------------------------------------------------------

module "cognito_post_confirmation" {
  source = "../../modules/lambda"

  function_name = "knotify-cognito-post-confirmation-${var.environment}"
  handler       = "handler.handler"
  filename      = "${path.module}/../../../build/cognito_post_confirmation.zip"

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  role_arn = module.iam_roles.role_arns["cognito_trigger"]

  vpc_config = local.db_vpc_config

  environment_variables = merge(local.db_env_vars, {
    # Friendly Secrets Manager secret name for the app_user credential.
    # Created by the db_migrator Lambda in story 3.7.
    # The cognito_trigger IAM role scopes GetSecretValue to
    # arn:...:secret:knotify-<env>-app-user-credential-*
    DB_SECRET_NAME = "knotify-${var.environment}-app-user-credential"
  })
}

# ---------------------------------------------------------------------------
# cognito_pre_token_generation Lambda — story 4.4
#
# Reads profile_complete_verified from Aurora on every token issuance and
# embeds it as custom:profile_complete on both the ID token and the access
# token (brainstorm B1). Uses the shared cognito_trigger IAM role (story 3.4)
# and the same VPC config + layers as cognito_post_confirmation.
#
# DB_SECRET_NAME uses the friendly Secrets Manager secret name — boto3
# resolves by name (wildcard ARN strings are not accepted by GetSecretValue).
# ---------------------------------------------------------------------------

module "cognito_pre_token_generation" {
  source = "../../modules/lambda"

  function_name = "knotify-cognito-pre-token-generation-${var.environment}"
  handler       = "handler.handler"
  filename      = "${path.module}/../../../build/cognito_pre_token_generation.zip"

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  role_arn = module.iam_roles.role_arns["cognito_trigger"]

  vpc_config = local.db_vpc_config

  environment_variables = merge(local.db_env_vars, {
    # Friendly Secrets Manager secret name for the app_user credential.
    # Created by the db_migrator Lambda in story 3.7.
    # The cognito_trigger IAM role scopes GetSecretValue to
    # arn:...:secret:knotify-<env>-app-user-credential-*
    DB_SECRET_NAME = "knotify-${var.environment}-app-user-credential"
  })
}

# ---------------------------------------------------------------------------
# cognito_pre_sign_up Lambda - phase 16 story F1.3
#
# PreSignUp trigger: safe Google account linking (see the handler docstring).
# Outside the VPC, 5 s timeout. Its role's policy needs the pool ARN, but the role
# does not, so there is no cycle with module.cognito.
# ---------------------------------------------------------------------------

module "cognito_pre_sign_up" {
  source = "../../modules/cognito_pre_sign_up"

  function_name = "knotify-cognito-pre-sign-up-${var.environment}"
  filename      = "${path.module}/../../../build/cognito_pre_sign_up.zip"
  role_arn      = module.iam_roles.role_arns["cognito_pre_sign_up"]
  layers        = [module.observability_layer.layer_arn]
}

# cognito_post_confirmation logs db_insert_failed and swallows the error, which
# leaves a login with no profile row. Alarm on the first one.
module "post_confirmation_insert_alarm" {
  source = "../../modules/log_event_alarm"

  alarm_name        = "knotify-cognito-post-confirmation-${var.environment}-db-insert-failed"
  alarm_description = "cognito_post_confirmation could not insert the users row. That person can log in but has no profile. Check the Lambda logs for db_insert_failed and create the row."
  log_group_name    = module.cognito_post_confirmation.log_group_name
  log_message       = "db_insert_failed"
  metric_namespace  = "Knotify/CognitoPostConfirmation"
  metric_name       = "DbInsertFailed"
}

# ---------------------------------------------------------------------------
# Cognito User Pool — story 4.1 / 4.2 / 4.3 / 4.4
#
# module.cognito instantiates the User Pool, both app clients, and wires both
# Lambda triggers (post_confirmation and pre_token_generation) plus their
# aws_lambda_permission resources that grant cognito-idp.amazonaws.com invoke rights.
#
# Both Lambda ARNs use the unqualified function ARN (not the alias ARN) —
# Cognito invokes the function directly without going through an alias.
# ---------------------------------------------------------------------------

module "cognito" {
  source = "../../modules/cognito"

  name        = "knotify-${var.environment}-user-pool"
  environment = var.environment

  # Cognito Advanced Security set to AUDIT minimum to enable V2 PreTokenGeneration
  # (story 4.4 / brainstorm B2). ENFORCED upgrade and MFA enforcement deferred
  # to phase 11. See architecture.md §13 #1.
  advanced_security_mode = var.advanced_security_mode

  # Wire the post-confirmation trigger (story 4.3).
  post_confirmation_lambda_arn = module.cognito_post_confirmation.function_arn

  # Wire the pre-token-generation trigger (story 4.4).
  # V2_0 trigger shape — requires AUDIT Advanced Security Mode (default).
  pre_token_generation_lambda_arn = module.cognito_pre_token_generation.function_arn

  # Wire the pre-sign-up trigger (phase 16 story F1.3).
  pre_sign_up_lambda_arn = module.cognito_pre_sign_up.function_arn

  # Google sign-in (story 16.F1.2) � dev: Google sign-in on (secret knotify/dev/google-oauth must exist).
  # See docs/GOOGLE_SIGN_IN.md.
  enable_google_idp = true
}

output "cognito_domain" {
  description = "Cognito hosted-UI domain for the frontend OAuth config. Empty when Google sign-in is off."
  value       = module.cognito.cognito_domain
}

# ---------------------------------------------------------------------------
# ACM certificate — story 5.2
#
# dev path: domain_name = "" → module produces ZERO resources. The alias
# hand-off is exercised here so the providers block is validated end-to-end
# even though no AWS calls are made. The module will produce real resources
# in prod once prod.tfvars sets domain_name and hosted_zone_id (see
# docs/PROD_CUTOVER.md §4b).
# ---------------------------------------------------------------------------

module "acm" {
  source = "../../modules/acm"

  providers = {
    aws           = aws
    aws.us_east_1 = aws.us_east_1
  }

  domain_name    = var.domain_name
  hosted_zone_id = var.hosted_zone_id
}

# ---------------------------------------------------------------------------
# HTTP API Gateway — story 5.1 module, env wiring deferred to story 5.3
#
# CloudFront (below) needs execute_api_endpoint as its origin, so the API
# Gateway must be instantiated here. See story 5.1 notes: "env-level wiring
# landed in story 5.3 (CloudFront needed an origin)."
#
# Cognito outputs from phase 4 feed the JWT authorizer:
#   user_pool_endpoint       → issuer URL for JWKS validation
#   cognito_audience_client_ids → compact list of both app clients so dev
#                                 integration-test tokens (minted via
#                                 ADMIN_USER_PASSWORD_AUTH) are accepted
# ---------------------------------------------------------------------------

module "api_gateway" {
  source = "../../modules/api_gateway"

  name = "knotify-${var.environment}-api"

  cognito_user_pool_endpoint  = module.cognito.user_pool_endpoint
  cognito_audience_client_ids = compact([module.cognito.app_client_id, module.cognito.integration_test_app_client_id])

  throttling_burst_limit = var.api_gateway_throttling_burst_limit
  throttling_rate_limit  = var.api_gateway_throttling_rate_limit
}

# ---------------------------------------------------------------------------
# WAF web ACL — story 5.4
#
# CLOUDFRONT-scoped WAF must reside in us-east-1 (CloudFront control plane).
# Declared BEFORE the CloudFront distribution so the distribution can attach
# the ACL via its web_acl_id field (WAFv2 AssociateWebACL does not accept
# CloudFront resource ARNs, so the attachment must happen on the distribution
# side, not via aws_wafv2_web_acl_association).
# The ACL ships with:
#   - AWSManagedRulesCommonRuleSet   (count — monitor; flip to none in phase 11)
#   - AWSManagedRulesKnownBadInputsRuleSet (none — enforce from day one)
#   - AWSManagedRulesSQLiRuleSet      (count — observe; flip to none in phase 11)
#   - Rate-based per-IP               (block at 2000 req/5 min)
# ---------------------------------------------------------------------------

module "waf" {
  source = "../../modules/waf"

  providers = {
    aws.us_east_1 = aws.us_east_1
  }

  environment = var.environment
}

# ---------------------------------------------------------------------------
# CloudFront distribution — story 5.3
#
# Sits in front of the HTTP API Gateway.  The origin receives an injected
# x-knotify-edge-secret header so every Lambda can verify the request
# arrived via CloudFront (not via the raw execute-api endpoint).
#
# dev path: domain_name = "" → cloudfront_default_certificate, no aliases.
#   The ACM module returns certificate_arn = "" on the dev path; the
#   CloudFront module ignores it when domain_name is empty.
#
# replace() strips the "https://" scheme — CloudFront's domain_name field
# on an origin block requires a hostname only.
#
# web_acl_id accepts the WAFv2 ARN directly — this is the supported path for
# CloudFront-scoped WAFs.
# ---------------------------------------------------------------------------

module "cloudfront" {
  source = "../../modules/cloudfront"

  api_gateway_domain_name = replace(module.api_gateway.execute_api_endpoint, "https://", "")
  domain_name             = var.domain_name
  acm_certificate_arn     = module.acm.certificate_arn
  web_acl_id              = module.waf.web_acl_arn
}

# ---------------------------------------------------------------------------
# Route 53 A-alias record — story 5.5
#
# dev path: domain_name = "" and hosted_zone_id = "" → module produces ZERO
# resources (count = 0 branch). No Route 53 hosted zone is required in dev;
# the app connects via the auto-generated d*.cloudfront.net hostname.
#
# cloudfront_hosted_zone_id is the CloudFront global hosted zone ID — the
# same well-known constant (Z2FDTNDATAQYW2) in every AWS account.
# ---------------------------------------------------------------------------

module "route53" {
  source = "../../modules/route53"

  domain_name                         = var.domain_name
  hosted_zone_id                      = var.hosted_zone_id
  cloudfront_distribution_domain_name = module.cloudfront.distribution_domain_name
  cloudfront_hosted_zone_id           = "Z2FDTNDATAQYW2"
}

# ---------------------------------------------------------------------------
# Integration test environment file — story 5.6
#
# Writes three Terraform outputs to infrastructure/src/tests/integration/.env.test
# so the phase-5.7 integration tests (and future phase-6 tests) can load
# endpoint URLs and the edge secret without hard-coding them.
#
# The file contains only key=value pairs (no shell export syntax); test code
# uses python-dotenv or a simple parser to read them.
#
# file_permission = "0600" — the file contains the edge secret (a sensitive
# Terraform value). Terraform writes it but the plan/apply output shows
# (sensitive value) for the content field.
#
# path.root resolves to infrastructure/environments/dev; the relative path
# ../../src/tests/integration/.env.test resolves to the correct repo-relative
# path regardless of which directory terraform is invoked from.
# ---------------------------------------------------------------------------

resource "local_file" "integration_test_env" {
  filename        = "${path.root}/../../src/tests/integration/.env.test"
  file_permission = "0600"
  # STATE_MACHINE_ARN added in story 9.9 for test_deletion_initiator_integration.py
  content = join("\n", [
    "EXECUTE_API_ENDPOINT=${module.api_gateway.execute_api_endpoint}",
    "DISTRIBUTION_DOMAIN_NAME=${module.cloudfront.distribution_domain_name}",
    "EDGE_SECRET=${module.cloudfront.edge_secret}",
    "STATE_MACHINE_ARN=${module.step_functions.state_machine_arn}",
    "",
  ])
}

# ---------------------------------------------------------------------------
# knotify-profile Lambda — story 6.1
#
# Handles four routes:
#   GET  /v1/profile/me              — own full profile (RLS own-row exception)
#   PATCH /v1/profile/me             — partial update with immutable-field semantics
#   GET  /v1/profiles?username=...   — case-insensitive username search (deck-view)
#   GET  /v1/profiles/{userId}       — profile by ID (deck-view only)
#
# Uses the aurora_writer IAM role (Aurora rights via app_user credential;
# no DynamoDB access needed for profile operations).
# EDGE_SECRET is injected so the @with_edge_secret decorator can validate
# that all traffic arrived via CloudFront.
# ---------------------------------------------------------------------------

module "profile" {
  source = "../../modules/lambda"

  function_name = "knotify-profile-${var.environment}"
  handler       = "handler.handler"
  filename      = "${path.module}/../../../build/profile.zip"

  # PATCH /v1/profile/me on the false→true profile_complete flip does
  # Aurora UPDATE + Cognito admin_update_user_attributes (3–4s from a VPC
  # Lambda via the cognito-idp interface endpoint) + lambda.invoke of the
  # refresh_deck_view Lambda. Worst case overruns the 10s module default;
  # direct invokes measured ~5s warm, longer on cold start. 30s gives
  # headroom without masking real latency regressions.
  timeout = 30

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  role_arn = module.iam_roles.role_arns["aurora_writer"]

  vpc_config = local.db_vpc_config

  environment_variables = merge(local.db_env_vars, local.photo_signing_env, {
    DB_SECRET_NAME = "knotify-${var.environment}-app-user-credential"
    EDGE_SECRET    = module.cloudfront.edge_secret

    # Cognito User Pool ID — needed by the profile PATCH handler to call
    # admin_update_user_attributes after a profile-completion flip (story 7.0b).
    USER_POOL_ID = module.cognito.user_pool_id

    # ARN of the refresh_deck_view Lambda — async-invoked by the profile PATCH
    # handler when profile_complete_verified flips false→true (story 7.4).
    REFRESH_LAMBDA_ARN = module.refresh_deck_view.function_arn

    # Photo buckets — PATCH /v1/profile/me HeadObject-validates profile_image_keys
    # and selfie_key against the bucket for the user's sex.
    MALE_BUCKET_NAME   = module.s3.male_bucket_name
    FEMALE_BUCKET_NAME = module.s3.female_bucket_name

    # Name of the knotify-photos Lambda — PATCH /v1/profile/me starts the
    # background import of legacy profile_image_keys through it (story 16.F2.4).
    PHOTOS_FUNCTION_NAME = "knotify-photos-${var.environment}"
  })
}

# ---------------------------------------------------------------------------
# API Gateway wiring — story 6.1
#
# One integration + four routes + one Lambda permission.
# All routes use JWT authorization (Cognito User Pool, same authorizer as
# every other route in the HTTP API).
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_integration" "profile" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.profile.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get_profile_me" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/profile/me"
  target             = "integrations/${aws_apigatewayv2_integration.profile.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "patch_profile_me" {
  api_id             = module.api_gateway.api_id
  route_key          = "PATCH /v1/profile/me"
  target             = "integrations/${aws_apigatewayv2_integration.profile.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "get_profiles" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/profiles"
  target             = "integrations/${aws_apigatewayv2_integration.profile.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "get_profiles_by_id" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/profiles/{userId}"
  target             = "integrations/${aws_apigatewayv2_integration.profile.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# story 15.F5.2 — filter preferences endpoints
resource "aws_apigatewayv2_route" "get_profile_filters" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/profile/filters"
  target             = "integrations/${aws_apigatewayv2_integration.profile.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "patch_profile_filters" {
  api_id             = module.api_gateway.api_id
  route_key          = "PATCH /v1/profile/filters"
  target             = "integrations/${aws_apigatewayv2_integration.profile.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Lambda permission — scoped to the six profile routes' source ARNs.
# The wildcard /v1/profile* covers /v1/profile/me, /v1/profile/filters,
# and /v1/profiles/{userId}. The route-level JWT authorizer gates access.
resource "aws_lambda_permission" "profile_api_gateway" {
  statement_id  = "AllowProfileAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.profile.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  # Scoped to all routes on this API — the route-level JWT authorizer already
  # gates access so wildcard source_arn within this API is safe.
  source_arn = "${module.api_gateway.api_execution_arn}/*/*/v1/profile*"
}

# ---------------------------------------------------------------------------
# knotify-blocks Lambda — story 6.4
#
# Handles three routes:
#   GET    /v1/blocks           — list the caller's block list
#   POST   /v1/blocks           — block a current friend (auto-unfriend +
#                                 deactivate chat room)
#   DELETE /v1/blocks/{userId}  — unblock a user (reactivate chat room)
#
# Uses the blocks_writer IAM role (Aurora + DynamoDB:UpdateItem on ChatRooms).
# EDGE_SECRET is injected so the @with_edge_secret decorator validates all
# traffic arrived via CloudFront (not via the raw execute-api endpoint).
# TABLE_CHAT_ROOMS is resolved from the dynamodb module output.
# ---------------------------------------------------------------------------

module "blocks" {
  source = "../../modules/lambda"

  function_name = "knotify-blocks-${var.environment}"
  handler       = "handler.handler"
  filename      = "${path.module}/../../../build/blocks.zip"

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  role_arn = module.iam_roles.role_arns["blocks_writer"]

  vpc_config = local.db_vpc_config

  environment_variables = merge(local.db_env_vars, local.photo_signing_env, {
    DB_SECRET_NAME   = "knotify-${var.environment}-app-user-credential"
    EDGE_SECRET      = module.cloudfront.edge_secret
    TABLE_CHAT_ROOMS = module.dynamodb.chat_rooms_table_name
  })
}

# ---------------------------------------------------------------------------
# API Gateway wiring — story 6.4
#
# One integration + three routes + one Lambda permission.
# All routes use JWT authorization (Cognito User Pool, same authorizer as
# every other route in the HTTP API).
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_integration" "blocks" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.blocks.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get_blocks" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/blocks"
  target             = "integrations/${aws_apigatewayv2_integration.blocks.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "post_blocks" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/blocks"
  target             = "integrations/${aws_apigatewayv2_integration.blocks.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "delete_block" {
  api_id             = module.api_gateway.api_id
  route_key          = "DELETE /v1/blocks/{userId}"
  target             = "integrations/${aws_apigatewayv2_integration.blocks.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Lambda permission — scoped to all blocks routes on this API.
resource "aws_lambda_permission" "blocks_api_gateway" {
  statement_id  = "AllowBlocksAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.blocks.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${module.api_gateway.api_execution_arn}/*/*/v1/blocks*"
}

# ---------------------------------------------------------------------------
# knotify-friends Lambda — story 6.2, extended by story 8.9b
#
# Handles nine routes:
#   GET    /v1/friends                          — block-filtered friend list
#   DELETE /v1/friends/{userId}                 — remove a friendship
#   PUT    /v1/friends/{userId}/photo-access    — grant photo access (16.F2.5)
#   DELETE /v1/friends/{userId}/photo-access    — withdraw photo access (16.F2.5)
#   GET    /v1/friend-requests                  — block-filtered request list
#   POST   /v1/friend-requests                  — send a request (block-aware)
#   POST   /v1/friend-requests/{id}/accept      — accept a pending request
#   POST   /v1/friend-requests/{id}/decline     — decline a pending request
#   DELETE /v1/friend-requests/{id}             — cancel an outgoing request
#
# Uses the friends_writer IAM role (Aurora app_user credential + DynamoDB
# UpdateItem on ChatRooms to maintain friendship_active flag — story 8.9b).
# EDGE_SECRET is injected so the @with_edge_secret decorator validates all
# traffic arrived via CloudFront.
# ---------------------------------------------------------------------------

module "friends" {
  source = "../../modules/lambda"

  function_name = "knotify-friends-${var.environment}"
  handler       = "handler.handler"
  filename      = "${path.module}/../../../build/friends.zip"

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  role_arn = module.iam_roles.role_arns["friends_writer"]

  vpc_config = local.db_vpc_config

  environment_variables = merge(local.db_env_vars, local.photo_signing_env, {
    DB_SECRET_NAME      = "knotify-${var.environment}-app-user-credential"
    EDGE_SECRET         = module.cloudfront.edge_secret
    TABLE_CHAT_ROOMS    = module.dynamodb.chat_rooms_table_name
    TABLE_NOTIFICATIONS = module.dynamodb.notifications_table_name
  })
}

# ---------------------------------------------------------------------------
# API Gateway wiring — story 6.2
#
# One integration + seven routes + one Lambda permission.
# All routes use JWT authorization (Cognito User Pool, same authorizer as
# every other route in the HTTP API).
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_integration" "friends" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.friends.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get_friends" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/friends"
  target             = "integrations/${aws_apigatewayv2_integration.friends.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "delete_friend" {
  api_id             = module.api_gateway.api_id
  route_key          = "DELETE /v1/friends/{userId}"
  target             = "integrations/${aws_apigatewayv2_integration.friends.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Story 16.F2.5 - per-friend photo access (grant / withdraw)
resource "aws_apigatewayv2_route" "put_friend_photo_access" {
  api_id             = module.api_gateway.api_id
  route_key          = "PUT /v1/friends/{userId}/photo-access"
  target             = "integrations/${aws_apigatewayv2_integration.friends.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "delete_friend_photo_access" {
  api_id             = module.api_gateway.api_id
  route_key          = "DELETE /v1/friends/{userId}/photo-access"
  target             = "integrations/${aws_apigatewayv2_integration.friends.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "get_friend_requests" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/friend-requests"
  target             = "integrations/${aws_apigatewayv2_integration.friends.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "post_friend_requests" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/friend-requests"
  target             = "integrations/${aws_apigatewayv2_integration.friends.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "post_friend_requests_accept" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/friend-requests/{id}/accept"
  target             = "integrations/${aws_apigatewayv2_integration.friends.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "post_friend_requests_decline" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/friend-requests/{id}/decline"
  target             = "integrations/${aws_apigatewayv2_integration.friends.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "delete_friend_request" {
  api_id             = module.api_gateway.api_id
  route_key          = "DELETE /v1/friend-requests/{id}"
  target             = "integrations/${aws_apigatewayv2_integration.friends.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Lambda permission — single wildcard covering both /v1/friends* and
# /v1/friend-requests* via the /v1/friend* prefix. This is intentionally
# broad within the friends function boundary; the JWT authorizer gates
# every request before it reaches the Lambda.
resource "aws_lambda_permission" "friends_api_gateway" {
  statement_id  = "AllowFriendsAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.friends.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${module.api_gateway.api_execution_arn}/*/*/v1/friend*"
}

# ---------------------------------------------------------------------------
# knotify-bookmarks Lambda — story 6.3
#
# Handles three routes:
#   GET    /v1/bookmarks            — block-filtered bookmark list
#   POST   /v1/bookmarks            — bookmark a user (idempotent, block-aware)
#   DELETE /v1/bookmarks/{userId}   — remove a bookmark (idempotent)
#
# Uses the aurora_writer IAM role (Aurora-only; no DynamoDB access needed).
# EDGE_SECRET is injected so the @with_edge_secret decorator validates all
# traffic arrived via CloudFront (not via the raw execute-api endpoint).
# ---------------------------------------------------------------------------

module "bookmarks" {
  source = "../../modules/lambda"

  function_name = "knotify-bookmarks-${var.environment}"
  handler       = "handler.handler"
  filename      = "${path.module}/../../../build/bookmarks.zip"

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  role_arn = module.iam_roles.role_arns["aurora_writer"]

  vpc_config = local.db_vpc_config

  environment_variables = merge(local.db_env_vars, local.photo_signing_env, {
    DB_SECRET_NAME = "knotify-${var.environment}-app-user-credential"
    EDGE_SECRET    = module.cloudfront.edge_secret
  })
}

# ---------------------------------------------------------------------------
# API Gateway wiring — story 6.3
#
# One integration + three routes + one Lambda permission.
# All routes use JWT authorization (Cognito User Pool, same authorizer as
# every other route in the HTTP API).
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_integration" "bookmarks" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.bookmarks.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get_bookmarks" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/bookmarks"
  target             = "integrations/${aws_apigatewayv2_integration.bookmarks.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "post_bookmarks" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/bookmarks"
  target             = "integrations/${aws_apigatewayv2_integration.bookmarks.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "delete_bookmark" {
  api_id             = module.api_gateway.api_id
  route_key          = "DELETE /v1/bookmarks/{userId}"
  target             = "integrations/${aws_apigatewayv2_integration.bookmarks.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Lambda permission — scoped to all bookmarks routes on this API.
resource "aws_lambda_permission" "bookmarks_api_gateway" {
  statement_id  = "AllowBookmarksAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.bookmarks.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${module.api_gateway.api_execution_arn}/*/*/v1/bookmarks*"
}

# ---------------------------------------------------------------------------
# knotify-match Lambda — story 7.0 scaffold
#
# Empty dispatcher (returns 404 for all routes until 7.5 wires them).
# Handles two routes registered in story 7.5:
#   POST /v1/match/search   — candidate search with preference-vector ranking
#   GET  /v1/match/deck     — swipe-deck with cursor pagination
#
# Uses the aurora_reader_match IAM role (Aurora read-only via app_user
# credential; no write access, no DynamoDB). EDGE_SECRET is injected so the
# @with_edge_secret decorator validates all traffic arrived via CloudFront.
# Routes are wired in story 7.5 (depends on 7.0b, 7.1, 7.2).
# ---------------------------------------------------------------------------

module "match" {
  source = "../../modules/lambda"

  function_name = "knotify-match-${var.environment}"
  handler       = "handler.handler"
  filename      = "${path.module}/../../../build/match.zip"

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  role_arn = module.iam_roles.role_arns["aurora_reader_match"]

  vpc_config = local.db_vpc_config

  environment_variables = merge(local.db_env_vars, local.photo_signing_env, {
    DB_SECRET_NAME = "knotify-${var.environment}-app-user-credential"
    EDGE_SECRET    = module.cloudfront.edge_secret
  })
}

# ---------------------------------------------------------------------------
# API Gateway wiring — story 7.5
#
# One integration + two routes + one Lambda permission for the match Lambda.
# Both routes require JWT authorization (Cognito User Pool, same authorizer as
# all other routes in the HTTP API) and the @with_edge_secret + @require_profile_complete
# decorator chain enforced at the Lambda layer.
#
# Lambda permission source_arn MUST use api_execution_arn (not default_stage_arn).
# Per hotfix #86: using default_stage_arn causes 5xx with no Lambda invocation
# log entry because it is the management ARN, not the execute-api principal ARN.
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_integration" "match" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.match.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "post_match_search" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/match/search"
  target             = "integrations/${aws_apigatewayv2_integration.match.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "get_match_deck" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/match/deck"
  target             = "integrations/${aws_apigatewayv2_integration.match.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Lambda permission — scoped to all match routes on this API.
# source_arn uses api_execution_arn (execute-api ARN) + wildcard suffix per
# hotfix #86. The /v1/match* prefix covers both /v1/match/search and
# /v1/match/deck while remaining tightly scoped to the match Lambda.
resource "aws_lambda_permission" "match_api_gateway" {
  statement_id  = "AllowMatchAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.match.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${module.api_gateway.api_execution_arn}/*/*/v1/match*"
}

# ---------------------------------------------------------------------------
# knotify-chat-resolver Lambda — story 8.0 scaffold
#
# AppSync Lambda resolver for all chat domain fields (Query, Mutation, and
# Subscription types).  Story 8.0 ships an empty dispatcher; subsequent
# stories (8.3, 8.4, 8.5, 8.7, 8.8) extend handler.py with concrete
# (typeName, fieldName) implementations.
#
# Placement: inside the VPC (private subnets) to reach Aurora on the private
# endpoint. DynamoDB is accessed via the VPC endpoint (networking module).
#
# The module output lambda_arn is consumed by the AppSync module in story 8.1
# to register the Lambda data source.
# ---------------------------------------------------------------------------

module "chat_resolver" {
  source = "../../modules/chat_resolver"

  function_name = "knotify-chat-resolver-${var.environment}"
  filename      = "${path.module}/../../../build/chat_resolver.zip"
  role_arn      = module.iam_roles.role_arns["chat_resolver"]

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  vpc_config     = local.db_vpc_config
  db_env_vars    = local.db_env_vars
  db_secret_name = "knotify-${var.environment}-app-user-credential"
}

# ---------------------------------------------------------------------------
# AppSync GraphQL API — story 8.1
#
# Provisions the knotify chat AppSync API with:
#   - Primary auth: AMAZON_COGNITO_USER_POOLS (Cognito JWT for client access)
#   - Secondary auth: AWS_IAM (backend publisher Lambdas: 8.9a, 8.9c)
#   - Five DynamoDB datasources (five chat domain tables)
#   - One Lambda datasource (chat_resolver_ds → chat_resolver Lambda)
#   - log_config at ALL field-level detail to CloudWatch (7-day retention)
#
# Schema is a placeholder ("type Query { _placeholder: String }") until
# story 8.2 ships the full hand-written SDL. The appsync module's main.tf
# carries a "# Schema body lands in story 8.2" comment marking the swap point.
# ---------------------------------------------------------------------------

module "appsync" {
  source = "../../modules/appsync"

  environment = var.environment

  # Cognito User Pool — primary auth mode
  user_pool_id = module.cognito.user_pool_id

  # IAM roles from iam_roles module (story 8.1)
  appsync_logs_role_arn   = module.iam_roles.role_arns["appsync_logs"]
  appsync_invoke_role_arn = module.iam_roles.role_arns["appsync_chat_resolver_invoke"]

  # chat_resolver Lambda datasource
  chat_resolver_lambda_arn = module.chat_resolver.lambda_arn

  # Five chat domain DynamoDB datasources
  chat_rooms_table_name           = module.dynamodb.chat_rooms_table_name
  chat_room_membership_table_name = module.dynamodb.chat_room_membership_table_name
  chat_messages_table_name        = module.dynamodb.chat_messages_table_name
  message_reads_table_name        = module.dynamodb.message_reads_table_name
  notifications_table_name        = module.dynamodb.notifications_table_name

  # DynamoDB service role — the chat_resolver IAM role already has
  # dynamodb:GetItem / PutItem / Query / etc. on the five chat tables (story 8.0)
  # and is the natural service role for DDB datasources used by pipeline resolvers.
  dynamodb_role_arn = module.iam_roles.role_arns["chat_resolver"]
}

# ---------------------------------------------------------------------------
# knotify-refresh-deck-view Lambda — story 7.4
#
# Dedicated Lambda for refreshing the deck_view materialized view.
# Runs as aurora_refresh (privileged role with EXECUTE on refresh_deck_view())
# rather than app_user, keeping the RLS-bearing app_user surface minimal.
#
# Triggered by:
#   - EventBridge CloudWatch rule every 15 minutes (defined in the module)
#   - Async boto3 lambda.invoke from the profile Lambda on profile_complete
#     false→true flip (InvocationType="Event")
#
# The module exposes function_arn so the profile Lambda can receive it as
# REFRESH_LAMBDA_ARN and the iam_roles module can scope lambda:InvokeFunction.
# ---------------------------------------------------------------------------

module "refresh_deck_view" {
  source = "../../modules/refresh_deck_view"

  environment   = var.environment
  function_name = "knotify-refresh-deck-view-${var.environment}"
  filename      = "${path.module}/../../../build/refresh_deck_view.zip"
  role_arn      = module.iam_roles.role_arns["aurora_refresh_lambda"]

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  vpc_config  = local.db_vpc_config
  db_env_vars = local.db_env_vars

  # The aurora_refresh credential — NOT the app_user credential.
  db_secret_name = "knotify-${var.environment}-aurora-refresh-credential"

  # EventBridge schedule: every 15 minutes (default in module variables.tf).
  # Override here for visibility; changing to rate(5 minutes) in a future
  # phase requires only this field.
  schedule_expression = "rate(15 minutes)"
}

# ---------------------------------------------------------------------------
# room_state_publisher Lambda — story 8.9a
#
# Consumes the ChatRooms DynamoDB Stream (NEW_AND_OLD_IMAGES) and publishes
# AppSync mutations when room status transitions occur:
#   active→deactivated : _publishRoomDeactivated(roomId, payload)
#   deactivated→active : _publishRoomReactivated(roomId, payload)
#
# Placement: OUTSIDE the VPC — AppSync HTTPS is reachable via public DNS.
# No Aurora access — DynamoDB-only (no db layer, no app_user credential needed).
# SigV4 signing handled by botocore at runtime using the Lambda execution role.
# ---------------------------------------------------------------------------

module "room_state_publisher" {
  source = "../../modules/room_state_publisher"

  function_name         = "knotify-room-state-publisher-${var.environment}"
  filename              = "${path.module}/../../../build/room_state_publisher.zip"
  role_arn              = module.iam_roles.role_arns["room_state_publisher"]
  chat_rooms_stream_arn = module.dynamodb.chat_rooms_stream_arn
  appsync_graphql_url   = module.appsync.graphql_url
}

# ---------------------------------------------------------------------------
# notifications_publisher Lambda — story 8.9c
#
# Consumes the Notifications DynamoDB Stream (NEW_IMAGE) and publishes AppSync
# mutations when new notification rows are inserted:
#   Generic types (friend_request_received, bookmark, match, ...)
#       → publishNotification(notification: <payload>) via SigV4 (IAM auth mode)
#   friend_request_accepted
#       → _publishFriendRequestUpdated(payload: <payload>) via SigV4 (IAM auth mode)
#
# Placement: OUTSIDE the VPC — AppSync HTTPS reachable via public DNS.
# No Aurora access — Notifications DynamoDB stream only.
# SigV4 signing handled by botocore at runtime using the Lambda execution role.
#
# CONSUMER LIMIT: with this ESM the Notifications stream has 2 ESM consumers
# (notifications_publisher + push_fanout from 8.10), which is the AWS default
# limit of 2 simultaneous consumers per DynamoDB stream.
# ---------------------------------------------------------------------------

module "notifications_publisher" {
  source = "../../modules/notifications_publisher"

  function_name            = "knotify-notifications-publisher-${var.environment}"
  filename                 = "${path.module}/../../../build/notifications_publisher.zip"
  role_arn                 = module.iam_roles.role_arns["notifications_publisher"]
  notifications_stream_arn = module.dynamodb.notifications_stream_arn
  appsync_graphql_url      = module.appsync.graphql_url
  layers = [
    module.observability_layer.layer_arn,
  ]
}

# ---------------------------------------------------------------------------
# push_fanout Lambda — story 8.10
#
# Receives DynamoDB stream events from BOTH ChatMessages and Notifications and
# fans out push notifications to the Expo Push API.
#
# Placement: OUTSIDE the VPC — only touches DynamoDB and Expo (open internet).
#
# EXPO_AUTH_MODE=none: dev uses unauthenticated Expo push (acceptable for dev
# rate limits). No Expo access token secret is provisioned in dev.
#
# CONSUMER LIMIT: Notifications stream now has 2 ESM consumers
# (notifications_publisher + push_fanout), which is the AWS default limit.
# ---------------------------------------------------------------------------

module "push_fanout" {
  source = "../../modules/push_fanout"

  function_name            = "knotify-push-fanout-${var.environment}"
  filename                 = "${path.module}/../../../build/push_fanout.zip"
  role_arn                 = module.iam_roles.role_arns["push_fanout"]
  chat_messages_stream_arn = module.dynamodb.chat_messages_stream_arn
  notifications_stream_arn = module.dynamodb.notifications_stream_arn
  expo_push_url            = "https://exp.host/--/api/v2/push/send"
  expo_auth_mode           = "none"
  observability_layer_arn  = module.observability_layer.layer_arn
  db_layer_arn             = module.db_layer.layer_arn
  db_secret_name           = "knotify-${var.environment}-app-user-credential"
  db_env_vars              = local.db_env_vars
}

# ---------------------------------------------------------------------------
# knotify-push-tokens Lambda — story 8.11
#
# Handles one route:
#   POST /v1/push-tokens — register or refresh a device push notification token
#
# NOT gated by @require_profile_complete — token registration happens at first
# app launch before onboarding completes.
# JWT authorizer is enforced by the HTTP API Cognito authorizer (API Gateway).
#
# Uses the push_tokens IAM role (dynamodb:PutItem on PushNotificationTokens only).
# Placed in the VPC (private subnets + lambda SG) to reach the DynamoDB VPC
# endpoint, consistent with other REST Lambdas.
# ---------------------------------------------------------------------------

module "push_tokens" {
  source = "../../modules/push_tokens"

  function_name = "knotify-push-tokens-${var.environment}"
  filename      = "${path.module}/../../../build/push_tokens.zip"
  role_arn      = module.iam_roles.role_arns["push_tokens"]

  layers = [
    module.observability_layer.layer_arn,
  ]

  # In VPC solely to reach the DynamoDB VPC endpoint (no Aurora access).
  # Shed VPC cost when use_supabase=true; local.db_vpc_config is null in
  # that case and push_tokens can reach DynamoDB via the public endpoint.
  vpc_config = local.db_vpc_config

  table_push_tokens_name = module.dynamodb.push_tokens_table_name
}

# ---------------------------------------------------------------------------
# API Gateway wiring — story 8.11
#
# One integration + one route + one Lambda permission.
# Route uses JWT authorization (Cognito User Pool, same authorizer as all
# other routes in the HTTP API).
#
# Lambda permission source_arn MUST use api_execution_arn (not default_stage_arn).
# Per hotfix #86: using default_stage_arn causes 5xx with no Lambda invocation
# log entry because it is the management ARN, not the execute-api principal ARN.
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_integration" "push_tokens" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.push_tokens.invoke_arn
  payload_format_version = "2.0"
}

# Sign-out unregisters this device's token (fix 2026-12-20).
resource "aws_apigatewayv2_route" "delete_push_token" {
  api_id             = module.api_gateway.api_id
  route_key          = "DELETE /v1/push-tokens/{device_id}"
  target             = "integrations/${aws_apigatewayv2_integration.push_tokens.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "post_push_tokens" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/push-tokens"
  target             = "integrations/${aws_apigatewayv2_integration.push_tokens.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Lambda permission — scoped to the push-tokens route on this API.
# source_arn uses api_execution_arn (execute-api ARN) per hotfix #86 lesson.
resource "aws_lambda_permission" "push_tokens_api_gateway" {
  statement_id  = "AllowPushTokensAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.push_tokens.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  # Scoped to POST /v1/push-tokens via the execute-api ARN.
  # source_arn = api_execution_arn (NOT default_stage_arn) per hotfix #86.
  source_arn = "${module.api_gateway.api_execution_arn}/*/*/v1/push-tokens"
}

# DELETE /v1/push-tokens/{device_id}: the path carries the device id, so it
# needs its own scoped permission.
resource "aws_lambda_permission" "push_tokens_delete_api_gateway" {
  statement_id  = "AllowPushTokensDeleteAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.push_tokens.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${module.api_gateway.api_execution_arn}/*/*/v1/push-tokens/*"
}

# ---------------------------------------------------------------------------
# stale_token_cleanup Lambda — story 8.12
#
# Daily EventBridge cron: scan PushNotificationTokens, delete rows whose
# last_seen is older than 60 days.
#
# Placement: OUTSIDE the VPC — only touches DynamoDB (no Aurora, no external
# HTTP).  Running outside the VPC avoids the hotfix #106 blackhole trap.
#
# No layers required: this Lambda only needs boto3 (bundled in the runtime).
# It does NOT connect to Aurora and does NOT need knotify_obs or knotify_db.
# ---------------------------------------------------------------------------

module "stale_token_cleanup" {
  source = "../../modules/stale_token_cleanup"

  function_name          = "knotify-stale-token-cleanup-${var.environment}"
  filename               = "${path.module}/../../../build/stale_token_cleanup.zip"
  role_arn               = module.iam_roles.role_arns["stale_token_cleanup"]
  table_push_tokens_name = module.dynamodb.push_tokens_table_name
}

# ---------------------------------------------------------------------------
# hard_purge Lambda — story 9.11
#
# Daily EventBridge cron: DELETE FROM users WHERE deleted_at IS NOT NULL
# AND deleted_at < NOW() - INTERVAL '30 days'. Aurora ON DELETE CASCADE
# removes rows in siblings, friendships, friend_requests, bookmarks, blocks.
#
# Also supports per-user invocation (user_id input) so the purge_immediately
# branch in the Step Functions state machine (story 9.1) can invoke it as
# HardPurgeNow immediately after SoftDeleteAurora, bypassing the 30-day window.
#
# Placement: INSIDE the VPC — Aurora is VPC-private.
# Role: aurora_writer (VPC access + Secrets Manager GetSecretValue).
# ---------------------------------------------------------------------------

module "hard_purge" {
  source = "../../modules/hard_purge"

  function_name  = "knotify-hard-purge-${var.environment}"
  filename       = "${path.module}/../../../build/hard_purge.zip"
  role_arn       = module.iam_roles.role_arns["aurora_writer"]
  layers         = [module.db_layer.layer_arn, module.observability_layer.layer_arn]
  db_secret_name = "knotify-${var.environment}-app-user-credential"
  db_env_vars    = local.db_env_vars
  vpc_config     = local.db_vpc_config
  # hotfix #6: async-refresh deck_view after DELETE to evict the stale row
  # immediately instead of waiting for the 15-minute scheduled refresh.
  refresh_lambda_arn = module.refresh_deck_view.function_arn
}

# ---------------------------------------------------------------------------
# validate_deletion_request Lambda — story 9.2
#
# First step in the account-deletion Step Functions state machine.
# Validates user_id==jwt_sub, checks idempotency against audit table,
# writes deletion_initiated audit record.
# Placement: OUTSIDE the VPC — DynamoDB access only.
# ---------------------------------------------------------------------------

module "validate_deletion_request" {
  source = "../../modules/validate_deletion_request"

  function_name    = "knotify-validate-deletion-request-${var.environment}"
  filename         = "${path.module}/../../../build/validate_deletion_request.zip"
  role_arn         = module.iam_roles.role_arns["validate_deletion_request"]
  audit_table_name = module.dynamodb.account_deletion_audit_table_name
}

# ---------------------------------------------------------------------------
# cognito_user_state Lambda — story 9.3
#
# Handles AdminDisableUser (mode=disable) and AdminDeleteUser (mode=delete).
# Called twice by the state machine: DisableCognitoUser and DeleteCognitoUser.
# Placement: OUTSIDE the VPC — Cognito IDP endpoint only.
# ---------------------------------------------------------------------------

module "cognito_user_state" {
  source = "../../modules/cognito_user_state"

  function_name = "knotify-cognito-user-state-${var.environment}"
  filename      = "${path.module}/../../../build/cognito_user_state.zip"
  role_arn      = module.iam_roles.role_arns["cognito_user_state"]
  user_pool_id  = module.cognito.user_pool_id
  layers        = [module.observability_layer.layer_arn]
}

# ---------------------------------------------------------------------------
# deactivate_chat_rooms Lambda — story 9.4
#
# Deactivates all ChatRooms the deleted user was a member of, deletes their
# ChatRoomMembership rows, and returns {room_ids: [...]} for downstream injection.
# Placement: OUTSIDE the VPC — DynamoDB access only.
# ---------------------------------------------------------------------------

module "deactivate_chat_rooms" {
  source = "../../modules/deactivate_chat_rooms"

  function_name                   = "knotify-deactivate-chat-rooms-${var.environment}"
  filename                        = "${path.module}/../../../build/deactivate_chat_rooms.zip"
  role_arn                        = module.iam_roles.role_arns["deactivate_chat_rooms"]
  chat_rooms_table_name           = module.dynamodb.chat_rooms_table_name
  chat_room_membership_table_name = module.dynamodb.chat_room_membership_table_name
}

# ---------------------------------------------------------------------------
# soft_delete_aurora Lambda — story 9.5
#
# UPDATE users SET deleted_at=NOW(), email=NULL, ... WHERE deleted_at IS NULL.
# Idempotent on re-invocation. Placement: INSIDE the VPC — Aurora access.
# ---------------------------------------------------------------------------

module "soft_delete_aurora" {
  source = "../../modules/soft_delete_aurora"

  function_name  = "knotify-soft-delete-aurora-${var.environment}"
  filename       = "${path.module}/../../../build/soft_delete_aurora.zip"
  role_arn       = module.iam_roles.role_arns["aurora_writer"]
  layers         = [module.db_layer.layer_arn, module.observability_layer.layer_arn]
  db_secret_name = "knotify-${var.environment}-app-user-credential"
  db_env_vars    = local.db_env_vars
  vpc_config     = local.db_vpc_config
  # hotfix #6: async-refresh deck_view after UPDATE to evict the soft-deleted
  # user from the materialised view immediately rather than waiting up to 15
  # minutes for the scheduled refresh.
  refresh_lambda_arn = module.refresh_deck_view.function_arn
}

# ---------------------------------------------------------------------------
# anonymize_chat_messages Lambda — story 9.6
#
# Rewrites sender_id to '[deleted-user]' on all ChatMessages rows the deleted
# user sent across their rooms. Continuation-token contract for Step Functions
# Choice->Task->Choice loop on has_more flag.
# Placement: OUTSIDE the VPC — DynamoDB access only.
# ---------------------------------------------------------------------------

module "anonymize_chat_messages" {
  source = "../../modules/anonymize_chat_messages"

  function_name            = "knotify-anonymize-chat-messages-${var.environment}"
  filename                 = "${path.module}/../../../build/anonymize_chat_messages.zip"
  role_arn                 = module.iam_roles.role_arns["anonymize_chat_messages"]
  chat_messages_table_name = module.dynamodb.chat_messages_table_name
}

# ---------------------------------------------------------------------------
# delete_dynamodb_personal_data Lambda — story 9.7
#
# Deletes all Notifications and PushNotificationTokens rows for the deleted
# user. Idempotent on empty result sets.
# Placement: OUTSIDE the VPC — DynamoDB access only.
# ---------------------------------------------------------------------------

module "delete_dynamodb_personal_data" {
  source = "../../modules/delete_dynamodb_personal_data"

  function_name                       = "knotify-delete-dynamodb-personal-data-${var.environment}"
  filename                            = "${path.module}/../../../build/delete_dynamodb_personal_data.zip"
  role_arn                            = module.iam_roles.role_arns["delete_dynamodb_personal_data"]
  notifications_table_name            = module.dynamodb.notifications_table_name
  push_notification_tokens_table_name = module.dynamodb.push_tokens_table_name
}

# ---------------------------------------------------------------------------
# write_audit_log Lambda — story 9.8
#
# Writes deletion_initiated, deletion_completed, deletion_failed records to
# account_deletion_audit DynamoDB table. Called by the Step Functions state
# machine at each branch terminal and from the global Catch handler.
# Placement: OUTSIDE the VPC — DynamoDB access only.
# ---------------------------------------------------------------------------

module "write_audit_log" {
  source = "../../modules/write_audit_log"

  function_name    = "knotify-write-audit-log-${var.environment}"
  filename         = "${path.module}/../../../build/write_audit_log.zip"
  role_arn         = module.iam_roles.role_arns["write_audit_log"]
  audit_table_name = module.dynamodb.account_deletion_audit_table_name
}

# ---------------------------------------------------------------------------
# hard_delete_user_chat_messages Lambda — story 9.12
#
# Hard-deletes all ChatMessages rows sent by the deleted user across their
# rooms. Called from the purge_immediately branch of the account-deletion
# Step Functions state machine inside PurgeImmediately_ParallelCleanup
# (after DeactivateChatRooms has already deleted the user's ChatRoomMembership).
# Replaces AnonymizeChatMessages in the purge_immediately branch.
#
# Continuation-token contract for Step Functions Choice->Task->Choice loop
# on has_more flag.
# Placement: OUTSIDE the VPC — DynamoDB access only.
# ---------------------------------------------------------------------------

module "hard_delete_user_chat_messages" {
  source = "../../modules/hard_delete_user_chat_messages"

  function_name            = "knotify-hard-delete-user-chat-messages-${var.environment}"
  filename                 = "${path.module}/../../../build/hard_delete_user_chat_messages.zip"
  role_arn                 = module.iam_roles.role_arns["hard_delete_user_chat_messages"]
  chat_messages_table_name = module.dynamodb.chat_messages_table_name
}

# ---------------------------------------------------------------------------
# delete_user_files Lambda - story 16.F7.1
#
# Deletes every version of the user's files (folders <h>/ and Incoming/<h>/) in
# both photo buckets and the identity-document bucket. Called from both
# branches of the account-deletion state machine.
# Placement: OUTSIDE the VPC - S3 only, no database.
# ---------------------------------------------------------------------------

module "delete_user_files" {
  source = "../../modules/delete_user_files"

  function_name        = "knotify-delete-user-files-${var.environment}"
  filename             = "${path.module}/../../../build/delete_user_files.zip"
  role_arn             = module.iam_roles.role_arns["delete_user_files"]
  male_bucket_name     = module.s3.male_bucket_name
  female_bucket_name   = module.s3.female_bucket_name
  document_bucket_name = module.identity_documents.bucket_name
}

# ---------------------------------------------------------------------------
# orphan_photo_sweep Lambda - story 16.F7.1
#
# Daily sweep of photo folders that no user_photos row refers to and that are
# older than a day. DRY RUN by default: it only logs counts until dry_run is set
# to false here, after the owner has read a dry run's counts on this environment.
# Placement: INSIDE the VPC when Aurora is used (reads user_photos).
# ---------------------------------------------------------------------------

module "orphan_photo_sweep" {
  source = "../../modules/orphan_photo_sweep"

  function_name      = "knotify-orphan-photo-sweep-${var.environment}"
  filename           = "${path.module}/../../../build/orphan_photo_sweep.zip"
  role_arn           = module.iam_roles.role_arns["orphan_photo_sweep"]
  layers             = [module.db_layer.layer_arn, module.observability_layer.layer_arn]
  db_secret_name     = "knotify-${var.environment}-app-user-credential"
  db_env_vars        = local.db_env_vars
  vpc_config         = local.db_vpc_config
  male_bucket_name   = module.s3.male_bucket_name
  female_bucket_name = module.s3.female_bucket_name
  dry_run            = true
}

# ---------------------------------------------------------------------------
# step_functions — account-deletion state machine — story 9.1
#
# STANDARD state machine orchestrating the full account-deletion workflow.
# ---------------------------------------------------------------------------

module "step_functions" {
  source = "../../modules/step_functions"

  environment        = var.environment
  execution_role_arn = module.iam_roles.role_arns["stepfn_deletion_exec"]

  lambda_arns = {
    validate_deletion_request  = module.validate_deletion_request.lambda_arn
    cognito_user_state         = module.cognito_user_state.lambda_arn
    deactivate_chat_rooms      = module.deactivate_chat_rooms.lambda_arn
    soft_delete_aurora         = module.soft_delete_aurora.lambda_arn
    delete_dynamodb_personal   = module.delete_dynamodb_personal_data.lambda_arn
    delete_user_files          = module.delete_user_files.lambda_arn
    anonymize_chat_messages    = module.anonymize_chat_messages.lambda_arn
    hard_purge_now             = module.hard_purge.lambda_arn
    hard_delete_user_chat_msgs = module.hard_delete_user_chat_messages.lambda_arn
    write_audit_log            = module.write_audit_log.lambda_arn
  }
}

# ---------------------------------------------------------------------------
# deletion_initiator Lambda — story 9.9
#
# Handles two HTTP API routes:
#   DELETE /v1/profile/me              — initiate account deletion
#   GET    /v1/profile/me/deletion-status — query status (stub, 9.10)
#
# Placement: OUTSIDE the VPC — Step Functions HTTPS endpoint only.
# No Aurora, no DynamoDB access.
# ---------------------------------------------------------------------------

module "deletion_initiator" {
  source = "../../modules/deletion_initiator"

  function_name     = "knotify-deletion-initiator-${var.environment}"
  filename          = "${path.module}/../../../build/deletion_initiator.zip"
  role_arn          = module.iam_roles.role_arns["deletion_initiator"]
  state_machine_arn = module.step_functions.state_machine_arn
  edge_secret       = module.cloudfront.edge_secret

  layers = [
    module.observability_layer.layer_arn,
  ]
}

# ---------------------------------------------------------------------------
# API Gateway wiring — story 9.9
#
# Adds DELETE /v1/profile/me and GET /v1/profile/me/deletion-status routes
# on the existing HTTP API, each backed by the deletion_initiator Lambda.
# The existing profile Lambda (GET/PATCH /v1/profile/me) uses a separate
# integration and is unaffected.
#
# source_arn uses api_execution_arn (execute-api ARN) per hotfix #86 lesson:
# using default_stage_arn causes 5xx with no Lambda invocation log entry.
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_integration" "deletion_initiator" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.deletion_initiator.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "delete_profile_me" {
  api_id             = module.api_gateway.api_id
  route_key          = "DELETE /v1/profile/me"
  target             = "integrations/${aws_apigatewayv2_integration.deletion_initiator.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "get_profile_me_deletion_status" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/profile/me/deletion-status"
  target             = "integrations/${aws_apigatewayv2_integration.deletion_initiator.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Lambda permission — allow API Gateway to invoke deletion_initiator on all
# routes served by this Lambda (DELETE /v1/profile/me and GET deletion-status).
# Wildcard over /v1/profile/me* scopes tightly to this Lambda.
# source_arn = api_execution_arn (NOT default_stage_arn) per hotfix #86.
resource "aws_lambda_permission" "deletion_initiator_api_gateway" {
  statement_id  = "AllowDeletionInitiatorAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.deletion_initiator.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${module.api_gateway.api_execution_arn}/*/*/v1/profile/me*"
}

# ---------------------------------------------------------------------------
# S3 photo buckets — story 15.F1.4
#
# Two sex-partitioned buckets for user photo uploads (profile images and
# selfies).  Sex partitioning is an architectural hard-cut: male users can
# only presign into the male bucket; female users can only presign into the
# female bucket.  Cross-sex S3 access is architecturally impossible because
# the bucket selection is hard-coded in the uploads Lambda (story 15.F1.5).
#
# When use_supabase = true, the networking module is not deployed (no VPC).
# In that case vpc_id and private_route_table_ids are left empty and the
# S3 VPC Gateway endpoint is skipped — the buckets themselves are always
# created.  When use_supabase = false (Aurora path, networking active), the
# VPC Gateway endpoint and route table associations are created so that
# VPC-resident Lambdas reach S3 without a NAT gateway.
# ---------------------------------------------------------------------------

module "s3" {
  source = "../../modules/s3"

  environment = var.environment

  # Wire VPC networking only when Aurora path is active.  The uploads Lambda
  # (story 15.F1.5) will also be VPC-resident when use_supabase=false, so
  # the endpoint is required for it to reach S3.  With use_supabase=true the
  # Lambda runs outside the VPC and reaches S3 over the public internet —
  # the VPC endpoint is simply not needed.
  #
  # Use ternary on use_supabase rather than try(one(...), "") because
  # one([]) returns null (not an error), so try() does not substitute the
  # fallback — the s3 module would receive null, which Terraform evaluates
  # as not-equal-to-"" and instantiates the endpoint with vpc_id=null.
  vpc_id                  = var.use_supabase ? "" : one(module.networking[*].vpc_id)
  private_route_table_ids = var.use_supabase ? [] : one(module.networking[*].private_route_table_ids)

  # Story 16.F7.1: let VPC-attached Lambdas reach the identity-document bucket
  # through the gateway endpoint (no effect while use_supabase = true).
  identity_documents_bucket_arn = module.identity_documents.bucket_arn
}

# ---------------------------------------------------------------------------
# Identity-document bucket — story 16.F3.1
#
# One bucket for the ID documents of both sexes, kept apart from the photo
# buckets: own KMS key, no CloudFront, only the uploads Lambda role can write or
# read objects. The bucket name is passed to the uploads Lambda below.
# ---------------------------------------------------------------------------

module "identity_documents" {
  source = "../../modules/identity_documents"

  environment = var.environment
}

# ---------------------------------------------------------------------------
# knotify-uploads Lambda — story 15.F1.5
#
# Implements two routes:
#   POST /v1/profile/photos  — presigned S3 PutObject URL for a profile image
#   POST /v1/profile/selfie  — presigned S3 PutObject URL for a selfie
#
# The Lambda reads users.sex from Aurora (via the app_user credential) on each
# request to pick which sex-partitioned bucket to presign against.  The
# sex→bucket mapping is hard-coded in the handler; there is no bucket
# parameter in the request body — cross-sex access is architecturally
# impossible.
#
# Uses the uploads_writer IAM role (app_user credential + s3:PutObject on
# both photo buckets).
# EDGE_SECRET is injected so the @with_edge_secret decorator can validate
# that all traffic arrived via CloudFront.
# ---------------------------------------------------------------------------

module "uploads" {
  source = "../../modules/lambda"

  function_name = "knotify-uploads-${var.environment}"
  handler       = "handler.handler"
  filename      = "${path.module}/../../../build/uploads.zip"

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  role_arn = module.iam_roles.role_arns["uploads_writer"]

  vpc_config = local.db_vpc_config

  environment_variables = merge(local.db_env_vars, {
    DB_SECRET_NAME     = "knotify-${var.environment}-app-user-credential"
    EDGE_SECRET        = module.cloudfront.edge_secret
    MALE_BUCKET_NAME   = module.s3.male_bucket_name
    FEMALE_BUCKET_NAME = module.s3.female_bucket_name
    # Identity-document bucket — story 16.F3.1
    DOCUMENT_BUCKET_NAME = module.identity_documents.bucket_name
    # Selfie gate � story 16.F3.2. "true" makes POST /v1/profile/selfie answer
    # 409 document_required until the user has an uploaded identity document.
    REQUIRE_IDENTITY_DOCUMENT = tostring(var.require_identity_document)
    # CloudFront signed-URL config — story 15.F1.6
    MALE_CF_DOMAIN               = module.photos_cloudfront.male_cf_domain
    FEMALE_CF_DOMAIN             = module.photos_cloudfront.female_cf_domain
    MALE_CF_KEY_PAIR_ID          = module.photos_cloudfront.male_cf_key_pair_id
    FEMALE_CF_KEY_PAIR_ID        = module.photos_cloudfront.female_cf_key_pair_id
    MALE_CF_SIGNING_KEY_SECRET   = module.photos_cloudfront.male_cf_signing_key_secret_name
    FEMALE_CF_SIGNING_KEY_SECRET = module.photos_cloudfront.female_cf_signing_key_secret_name
  })
}

# ---------------------------------------------------------------------------
# API Gateway wiring — story 15.F1.5
#
# One integration + two routes + one Lambda permission.
# Both routes use JWT authorization (Cognito User Pool, same authorizer as
# every other route in the HTTP API).
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_integration" "uploads" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.uploads.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "post_profile_photos" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/profile/photos"
  target             = "integrations/${aws_apigatewayv2_integration.uploads.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "post_profile_selfie" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/profile/selfie"
  target             = "integrations/${aws_apigatewayv2_integration.uploads.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Identity documents (story 16.F3.2): same uploads Lambda; the permission below
# already covers /v1/profile* so it needs no change.
resource "aws_apigatewayv2_route" "post_identity_document" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/profile/identity-document"
  target             = "integrations/${aws_apigatewayv2_integration.uploads.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "get_identity_document" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/profile/identity-document"
  target             = "integrations/${aws_apigatewayv2_integration.uploads.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "post_identity_document_complete" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/profile/identity-document/{documentId}/complete"
  target             = "integrations/${aws_apigatewayv2_integration.uploads.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_lambda_permission" "uploads_api_gateway" {
  statement_id  = "AllowUploadsAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.uploads.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  # Scoped to all routes on this API under /v1/profile/* — the route-level JWT
  # authorizer already gates access so wildcard source_arn within this API is safe.
  source_arn = "${module.api_gateway.api_execution_arn}/*/*/v1/profile*"
}

# ---------------------------------------------------------------------------
# knotify-photos Lambda — story 16.F2.3
#
# Photo gallery: POST/GET/DELETE /v1/profile/gallery and the per-photo
# complete / status / delete / set-main routes. The same function processes
# uploaded photos in the background (asynchronous self-invoke).
#
# The legacy POST /v1/profile/photos route above stays on the uploads Lambda
# until story 16.F7.3.
# ---------------------------------------------------------------------------

module "photos" {
  source = "../../modules/photos_gallery"

  environment = var.environment
  filename    = "${path.module}/../../../build/photos.zip"
  role_arn    = module.iam_roles.role_arns["photos_writer"]

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
    module.image_layer.layer_arn,
  ]

  vpc_config = local.db_vpc_config

  environment_variables = merge(local.db_env_vars, {
    DB_SECRET_NAME     = "knotify-${var.environment}-app-user-credential"
    EDGE_SECRET        = module.cloudfront.edge_secret
    MALE_BUCKET_NAME   = module.s3.male_bucket_name
    FEMALE_BUCKET_NAME = module.s3.female_bucket_name
    # CloudFront signed-URL config (same as the uploads Lambda)
    MALE_CF_DOMAIN               = module.photos_cloudfront.male_cf_domain
    FEMALE_CF_DOMAIN             = module.photos_cloudfront.female_cf_domain
    MALE_CF_KEY_PAIR_ID          = module.photos_cloudfront.male_cf_key_pair_id
    FEMALE_CF_KEY_PAIR_ID        = module.photos_cloudfront.female_cf_key_pair_id
    MALE_CF_SIGNING_KEY_SECRET   = module.photos_cloudfront.male_cf_signing_key_secret_name
    FEMALE_CF_SIGNING_KEY_SECRET = module.photos_cloudfront.female_cf_signing_key_secret_name
  })

  api_id            = module.api_gateway.api_id
  api_execution_arn = module.api_gateway.api_execution_arn
  authorizer_id     = module.api_gateway.authorizer_id
}

# ---------------------------------------------------------------------------
# news_ingest Lambda — story 16.F5.1
#
# Hourly (var.news_refresh_rate) EventBridge schedule: reads the reviewed feed
# list news_feeds.json, takes the newest items of each enabled feed and stores
# the new ones in the NewsArticles table. One alarm per enabled feed fires when
# it yields nothing usable for 24 hours.
#
# Placement: OUTSIDE the VPC — needs the internet, uses no database. No layers.
# ---------------------------------------------------------------------------

module "news_ingest" {
  source = "../../modules/news_ingest"

  function_name     = "knotify-news-ingest-${var.environment}"
  filename          = "${path.module}/../../../build/news_ingest.zip"
  role_arn          = module.iam_roles.role_arns["news_ingest"]
  table_name        = module.dynamodb.news_articles_table_name
  feeds_file        = "${path.module}/../../src/functions/news_ingest/news_feeds.json"
  news_refresh_rate = var.news_refresh_rate
}

# ---------------------------------------------------------------------------
# reels_ingest Lambda - story 16.F6.1
#
# Reads the active channels of the ReelChannels table every
# var.reels_ingest_rate (default 3 hours) and stores new YouTube Shorts in the
# Reels table; a daily task rechecks every stored video and a daily task finds
# new channel candidates. The YouTube API key lives in Secrets Manager under
# var.youtube_api_key_secret_name and is created by the owner, not by Terraform.
# Channels are managed with scripts/manage_channels.py, no deploy needed.
#
# Placement: OUTSIDE the VPC - needs the internet, uses no database. No layers.
# ---------------------------------------------------------------------------

module "reels_ingest" {
  source = "../../modules/reels_ingest"

  function_name               = "knotify-reels-ingest-${var.environment}"
  filename                    = "${path.module}/../../../build/reels_ingest.zip"
  role_arn                    = module.iam_roles.role_arns["reels_ingest"]
  reels_table_name            = module.dynamodb.reels_table_name
  reel_channels_table_name    = module.dynamodb.reel_channels_table_name
  youtube_api_key_secret_name = var.youtube_api_key_secret_name
  reels_ingest_rate           = var.reels_ingest_rate
}

# ---------------------------------------------------------------------------
# news_reader Lambda - story 16.F5.2
#
# One route: GET /v1/news (JWT authorizer). Reads the NewsArticles table with
# dynamodb:Query only (news_reader role). Placed in the VPC like push_tokens,
# to reach the DynamoDB endpoint; local.db_vpc_config is null with Supabase.
# No layers.
# ---------------------------------------------------------------------------

module "news_reader" {
  source = "../../modules/news_reader"

  function_name = "knotify-news-reader-${var.environment}"
  filename      = "${path.module}/../../../build/news_reader.zip"
  role_arn      = module.iam_roles.role_arns["news_reader"]
  table_name    = module.dynamodb.news_articles_table_name
  vpc_config    = local.db_vpc_config
}

resource "aws_apigatewayv2_integration" "news_reader" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.news_reader.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get_news" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/news"
  target             = "integrations/${aws_apigatewayv2_integration.news_reader.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# source_arn uses api_execution_arn (NOT default_stage_arn) per hotfix #86.
resource "aws_lambda_permission" "news_reader_api_gateway" {
  statement_id  = "AllowNewsReaderAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.news_reader.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${module.api_gateway.api_execution_arn}/*/*/v1/news"
}

# ---------------------------------------------------------------------------
# reels_reader Lambda - story 16.F6.2
#
# One route: GET /v1/reels (JWT authorizer). Reads the Reels table with
# dynamodb:Query only (reels_reader role). Placed in the VPC like push_tokens,
# to reach the DynamoDB endpoint; local.db_vpc_config is null with Supabase.
# No layers.
# ---------------------------------------------------------------------------

module "reels_reader" {
  source = "../../modules/reels_reader"

  function_name   = "knotify-reels-reader-${var.environment}"
  filename        = "${path.module}/../../../build/reels_reader.zip"
  role_arn        = module.iam_roles.role_arns["reels_reader"]
  table_name      = module.dynamodb.reels_table_name
  enabled_sources = var.reels_enabled_sources
  vpc_config      = local.db_vpc_config
}

resource "aws_apigatewayv2_integration" "reels_reader" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.reels_reader.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get_reels" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/reels"
  target             = "integrations/${aws_apigatewayv2_integration.reels_reader.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# source_arn uses api_execution_arn (NOT default_stage_arn) per hotfix #86.
resource "aws_lambda_permission" "reels_reader_api_gateway" {
  statement_id  = "AllowReelsReaderAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.reels_reader.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${module.api_gateway.api_execution_arn}/*/*/v1/reels"
}

# ---------------------------------------------------------------------------
# knotify-notifications Lambda — story 15.F2.2
#
# Handles two routes:
#   GET  /v1/notifications?limit=N      — newest rows for the caller (limit [1,50])
#   POST /v1/notifications/mark-all-read — bulk set read_at on unread rows
#
# Reads from the existing DynamoDB Notifications table (phase 8).
# No Postgres access, no CloudFront, no S3 — DynamoDB only.
#
# Uses the notifications_reader IAM role (dynamodb:Query + dynamodb:UpdateItem
# on the Notifications table and its UnreadIndex GSI).
#
# Placed in the VPC (private subnets + lambda SG) to reach the DynamoDB VPC
# endpoint, consistent with push_tokens and other REST Lambdas.
# Shed VPC cost when use_supabase=true; local.db_vpc_config is null in that
# case and the Lambda reaches DynamoDB via the public endpoint.
# ---------------------------------------------------------------------------

module "notifications_reader" {
  source = "../../modules/notifications_reader"

  function_name = "knotify-notifications-${var.environment}"
  filename      = "${path.module}/../../../build/notifications.zip"
  role_arn      = module.iam_roles.role_arns["notifications_reader"]

  db_secret_name = "knotify-${var.environment}-app-user-credential"
  db_env_vars    = merge(local.db_env_vars, local.photo_signing_env)

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  # In VPC solely to reach the DynamoDB VPC endpoint (no Aurora access).
  # Shed VPC cost when use_supabase=true; local.db_vpc_config is null in
  # that case and notifications can reach DynamoDB via the public endpoint.
  vpc_config = local.db_vpc_config

  table_notifications_name = module.dynamodb.notifications_table_name
}

# ---------------------------------------------------------------------------
# API Gateway wiring — story 15.F2.2
#
# One integration + two routes + one Lambda permission.
# Routes use JWT authorization (Cognito User Pool, same authorizer as all
# other routes in the HTTP API).
#
# Lambda permission source_arn MUST use api_execution_arn (not default_stage_arn).
# Per hotfix #86: using default_stage_arn causes 5xx with no Lambda invocation
# log entry because it is the management ARN, not the execute-api principal ARN.
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_integration" "notifications_reader" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.notifications_reader.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get_notifications" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/notifications"
  target             = "integrations/${aws_apigatewayv2_integration.notifications_reader.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

resource "aws_apigatewayv2_route" "post_notifications_mark_all_read" {
  api_id             = module.api_gateway.api_id
  route_key          = "POST /v1/notifications/mark-all-read"
  target             = "integrations/${aws_apigatewayv2_integration.notifications_reader.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Lambda permission — scoped to notifications routes on this API.
# source_arn uses api_execution_arn (execute-api ARN) per hotfix #86 lesson.
resource "aws_lambda_permission" "notifications_reader_api_gateway" {
  statement_id  = "AllowNotificationsReaderAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.notifications_reader.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  # Scoped to all routes on this API under /v1/notifications*.
  # The route-level JWT authorizer already gates access so wildcard
  # source_arn within this API is safe.
  source_arn = "${module.api_gateway.api_execution_arn}/*/*/v1/notifications*"
}

# ---------------------------------------------------------------------------
# Photos CloudFront distributions — story 15.F1.6
#
# Two CloudFront distributions, one per sex-partitioned photo bucket.
# Each distribution:
#   - Restricts GET access via OAC (bucket policy grants only this distribution).
#   - Requires signed URLs using RSA-2048 keypairs (key group per distribution).
#   - Stores the RSA private key in Secrets Manager for use by sign_photo_url.
#
# The uploads Lambda (story 15.F1.5) already writes to these buckets; this
# story adds the read path via CloudFront signed URLs.
#
# Note: the photos_cloudfront module also creates aws_s3_bucket_policy resources
# on the two photo buckets.  These policies replace any prior public-access
# policies and restrict GetObject to the CloudFront distribution only.
# ---------------------------------------------------------------------------

module "photos_cloudfront" {
  source = "../../modules/photos_cloudfront"

  environment = var.environment

  male_bucket_name     = module.s3.male_bucket_name
  male_bucket_arn      = module.s3.male_bucket_arn
  male_bucket_domain   = module.s3.male_bucket_regional_domain_name
  female_bucket_name   = module.s3.female_bucket_name
  female_bucket_arn    = module.s3.female_bucket_arn
  female_bucket_domain = module.s3.female_bucket_regional_domain_name
}

# ---------------------------------------------------------------------------
# knotify-can-request Lambda — story 15.F4.3
#
#   GET /v1/users/{userId}/can-request
#     Preflight check the frontend calls before sending a friend request.
#     Runs the five-step check ladder (blocked, criteria_not_met,
#     already_friends, request_pending, can_request: true).
#
# Auth: Cognito JWT authorizer (same as all other REST Lambdas).
# DB: read-only Postgres queries via app_user credential (knotify_db layer).
#
# Uses the can_request_reader IAM role (story 15.F4.3: Secrets Manager
# GetSecretValue on app_user credential only; VPC execution policy).
#
# Placed in the VPC (private subnets + lambda SG) to reach the Postgres
# endpoint (Supabase pooler in dev).  Shed VPC cost when use_supabase=true
# via local.db_vpc_config (null → no VPC attachment, public endpoint).
# ---------------------------------------------------------------------------

module "can_request" {
  source = "../../modules/can_request"

  function_name  = "knotify-can-request-${var.environment}"
  filename       = "${path.module}/../../../build/can_request.zip"
  role_arn       = module.iam_roles.role_arns["can_request_reader"]
  db_secret_name = "knotify-${var.environment}-app-user-credential"
  edge_secret    = module.cloudfront.edge_secret
  db_env_vars    = local.db_env_vars

  layers = [
    module.observability_layer.layer_arn,
    module.db_layer.layer_arn,
  ]

  # In VPC to reach the Postgres endpoint (Supabase pooler in dev).
  # Shed VPC cost when use_supabase=true; local.db_vpc_config is null
  # in that case and the Lambda connects via the public Supabase endpoint.
  vpc_config = local.db_vpc_config
}

# ---------------------------------------------------------------------------
# API Gateway wiring — story 15.F4.3
#
# One integration + one route + one Lambda permission.
# Route uses JWT authorization (Cognito User Pool, same authorizer as all
# other routes in the HTTP API).
# ---------------------------------------------------------------------------

resource "aws_apigatewayv2_integration" "can_request" {
  api_id                 = module.api_gateway.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.can_request.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "get_can_request" {
  api_id             = module.api_gateway.api_id
  route_key          = "GET /v1/users/{userId}/can-request"
  target             = "integrations/${aws_apigatewayv2_integration.can_request.id}"
  authorization_type = "JWT"
  authorizer_id      = module.api_gateway.authorizer_id
}

# Lambda permission — scoped to the can-request route on this API.
# source_arn uses api_execution_arn (execute-api ARN) per hotfix #86 lesson.
resource "aws_lambda_permission" "can_request_api_gateway" {
  statement_id  = "AllowCanRequestAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.can_request.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${module.api_gateway.api_execution_arn}/*/*/v1/users/*/can-request"
}
