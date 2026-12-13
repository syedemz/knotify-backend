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
# reels_reader Lambda (story 16.F6.2)
#
# GET /v1/reels: reads the Reels table, orders the reels (age group, seeded
# shuffle, no neighbours from one channel) and returns one page.
#
# Why a new small Lambda and not an existing one: its role needs dynamodb:Query
# on one table and nothing else, and it keeps a 5-minute in-memory cache of the
# table rows. Adding the route to another function would widen that function's
# role (same reasoning as news_reader).
#
# enabled_sources is the list of sources that are served. Removing one here and
# applying switches that source off for every app version, no release needed.
#
# VPC: optional vpc_config, like news_reader. In the VPC it reaches DynamoDB
# through the gateway endpoint; with Supabase (no VPC) it uses the public
# DynamoDB endpoint. No layers: standard library and boto3 only.
#
# 10 s timeout and 256 MB: one cold read is a paged Query of at most about a
# thousand small rows (100 channels x 10 Shorts, plus hand-picked reels).
# ---------------------------------------------------------------------------

module "lambda" {
  source = "../lambda"

  function_name = var.function_name
  handler       = "reels_reader_handler.handler"
  filename      = var.filename
  role_arn      = var.role_arn
  architectures = ["arm64"]
  memory_size   = 256

  vpc_config = var.vpc_config

  environment_variables = {
    REELS_TABLE_NAME      = var.table_name
    REELS_ENABLED_SOURCES = join(",", var.enabled_sources)
  }
}
