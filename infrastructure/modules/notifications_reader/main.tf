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
# notifications_reader Lambda function (story 15.F2.2)
#
# Implements two REST endpoints for the in-app notifications bell dropdown:
#
#   GET  /v1/notifications?limit=10
#     Returns the caller's latest notifications ordered newest-first.
#     Limit is clamped to [1, 50] server-side.
#
#   POST /v1/notifications/mark-all-read
#     Sets read_at = now() on every unread row for the caller via
#     the UnreadIndex GSI.  Returns {marked: <count>}.
#
# Auth: Cognito JWT authorizer (enforced by HTTP API GW — same pattern as
#       push_tokens, uploads, and other REST Lambdas).
#
# DynamoDB access: dynamodb:Query + dynamodb:UpdateItem on the existing
#   Notifications table (shipped in phase 8).  The table is schemaless at
#   the non-key level; UpdateItem can add read_at to existing rows with
#   no migration required.
#
# Postgres access: read-only SELECT on users (actor first_name / photo_url) via
#   the app_user credential; failures degrade gracefully in the handler.
#
# VPC: placed in private subnets with the lambda security group so it can
#   reach the DynamoDB VPC endpoint and Postgres (consistent with other REST Lambdas).
#   Shed VPC cost when use_supabase=true via the optional vpc_config var.
#
# Architecture: ARM64 (Graviton2) — consistent with all other Lambdas.
# Timeout: 10s — DynamoDB Query + UpdateItem loop; no Aurora, no HTTP calls.
# ---------------------------------------------------------------------------

module "lambda" {
  source = "../lambda"

  function_name = var.function_name
  handler       = "handler.handler"
  filename      = var.filename
  role_arn      = var.role_arn
  architectures = ["arm64"]
  layers        = var.layers

  vpc_config = var.vpc_config

  environment_variables = merge(var.db_env_vars, {
    # Notifications DynamoDB table name.
    # Default "Notifications" matches the table name in modules/dynamodb/main.tf.
    TABLE_NOTIFICATIONS = var.table_notifications_name
    # Postgres app_user credential � used by GET /v1/notifications to batch-load
    # actor first_name / photo_url from the users table.
    DB_SECRET_NAME = var.db_secret_name
  })
}
