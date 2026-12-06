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
# can_request Lambda function (story 15.F4.3)
#
# Implements the read-only preflight check:
#   GET /v1/users/{userId}/can-request
#
# The endpoint runs the five-step check ladder:
#   1. blocked (is_blocked — either direction)
#   2. criteria_not_met (recipient inbound profession filter)
#   3. already_friends
#   4. request_pending (either direction)
#   5. can_request: true
#
# Auth: Cognito JWT authorizer (enforced by HTTP API GW — same pattern as
#       all other REST Lambdas).
#
# DB access: read-only SELECT on users, friendships, friend_requests, blocks.
#   Uses the Postgres app_user credential from Secrets Manager so RLS GUCs
#   can be set (required for the users SELECT to return any rows under the
#   RLS policy on the users table).
#
# VPC: placed in private subnets with the lambda security group so it can
#   reach the Postgres endpoint (Supabase pooler in dev, Aurora in prod) —
#   consistent with all other Aurora-reading Lambdas.
#   Shed VPC cost when use_supabase=true via the optional vpc_config var.
#
# Architecture: ARM64 (Graviton2) — consistent with all other Lambdas.
# Timeout: 10s — three sequential Postgres SELECTs; no long-running queries.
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
    # Postgres app_user credential (Supabase in dev, Aurora in prod).
    DB_SECRET_NAME = var.db_secret_name
    # CloudFront→origin shared secret. Handler is wrapped in @with_edge_secret,
    # which raises EdgeSecretRequired("EDGE_SECRET env var is not configured")
    # when this is unset — surfacing as a silent 403 to the client.
    EDGE_SECRET = var.edge_secret
  })
}
