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
# news_ingest Lambda (story 16.F5.1)
#
# Reads the reviewed feed list on a schedule (default hourly), takes the newest
# items of each enabled feed and stores the new ones in the NewsArticles table.
#
# Placement: OUTSIDE the VPC. It needs the public internet (feeds and article
# pages) and uses no database, so a VPC would only add a NAT gateway.
#
# 300 s: feeds are read eight at a time and the first run after a deploy also
# fetches article pages for images. The function stops fetching pages 20 s
# before the limit. 256 MB is plenty for parsing feeds of at most 2 MB.
# No layers: standard library and boto3 only.
# ---------------------------------------------------------------------------

locals {
  feeds = jsondecode(file(var.feeds_file))

  # One alarm per enabled feed, keyed by the feed name.
  monitored_feeds = { for feed in local.feeds : feed.name => feed if feed.enabled }
}

module "lambda" {
  source = "../lambda"

  function_name = var.function_name
  handler       = "handler.handler"
  filename      = var.filename
  role_arn      = var.role_arn
  architectures = ["arm64"]
  timeout       = 300
  memory_size   = 256

  environment_variables = {
    NEWS_TABLE_NAME = var.table_name
  }
}

# ---------------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_event_rule" "refresh" {
  name                = "${var.function_name}-refresh"
  description         = "Reads the news feeds every ${var.news_refresh_rate}"
  schedule_expression = "rate(${var.news_refresh_rate})"
  state               = "ENABLED"
}

resource "aws_cloudwatch_event_target" "lambda" {
  rule = aws_cloudwatch_event_rule.refresh.name
  arn  = module.lambda.alias_arn
}

resource "aws_lambda_permission" "allow_eventbridge" {
  statement_id  = "AllowNewsIngestEventBridgeInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.lambda.function_name
  qualifier     = "live"
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.refresh.arn
}

# ---------------------------------------------------------------------------
# Alarms (style of modules/photos_gallery; no notification target exists in the
# project yet, the alarms are visible in CloudWatch)
#
# errors: the run itself crashed. A single broken feed does NOT fail the run;
#   it shows up in its own feed alarm below.
#
# feed_yields_nothing: the function writes an ItemsUsable metric per feed and
#   run (Embedded Metric Format, namespace Knotify/News): how many of the feed's
#   10 newest items were at most 7 days old. A feed that stays at zero for 24
#   hourly runs in a row is dead, blocked or abandoned (CNN's feed still answers
#   but has had no item since 2023-09, which is why this exists). A missing
#   datapoint counts as zero, so a function that stopped running alarms too.
#   Only enabled feeds are monitored.
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "errors" {
  alarm_name          = "${var.function_name}-errors"
  alarm_description   = "knotify news_ingest crashed or timed out. No new articles are being stored."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = module.lambda.function_name }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_metric_alarm" "feed_yields_nothing" {
  for_each = local.monitored_feeds

  alarm_name          = "${var.function_name}-feed-${trim(replace(lower(each.key), "/[^a-z0-9]+/", "-"), "-")}"
  alarm_description   = "News feed '${each.key}' produced no usable article (none within 7 days) for 24 hours. Check the feed address, whether the publisher blocks us, or disable it in news_feeds.json."
  namespace           = "Knotify/News"
  metric_name         = "ItemsUsable"
  dimensions          = { FeedName = each.key }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 24
  datapoints_to_alarm = 24
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
}
