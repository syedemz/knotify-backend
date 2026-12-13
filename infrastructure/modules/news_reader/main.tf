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
# news_reader Lambda (story 16.F5.2)
#
# GET /v1/news: reads the NewsArticles table, orders the articles (age group,
# seeded shuffle, no neighbours from one source) and returns one page.
#
# Why a new small Lambda and not an existing one: it shares no code, role or
# dependency with any other function. The role needs dynamodb:Query on one
# table and nothing else; adding the route to another function would widen that
# function's role. The Lambda keeps a 5-minute in-memory cache of the table
# rows, which is a good reason to keep the function small and its memory
# separate.
#
# VPC: optional vpc_config, like push_tokens. In the VPC it reaches DynamoDB
# through the gateway endpoint; with Supabase (no VPC) it uses the public
# DynamoDB endpoint. No layers: standard library and boto3 only.
#
# 10 s timeout: one cold read is a paged Query of at most a few hundred small
# rows. 256 MB: the rows of one category fit in a few MB; the extra memory
# mostly buys CPU for the ordering of a few hundred articles.
# ---------------------------------------------------------------------------

module "lambda" {
  source = "../lambda"

  function_name = var.function_name
  handler       = "handler.handler"
  filename      = var.filename
  role_arn      = var.role_arn
  architectures = ["arm64"]
  memory_size   = 256

  vpc_config = var.vpc_config

  environment_variables = {
    NEWS_TABLE_NAME = var.table_name
  }
}
