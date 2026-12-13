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
# reels_ingest Lambda (story 16.F6.1)
#
# One function, three jobs chosen by the event's `task`, each on its own
# EventBridge schedule:
#   ingest    every var.reels_ingest_rate (default 3 hours): read the active
#             channels of the ReelChannels table, store new YouTube Shorts
#   recheck   daily: remove stored videos that no longer qualify
#   discover  daily: keyword searches; new channels become `candidate` rows
#
# The channel list is read from the table on every run, so adding or removing a
# channel needs no deploy (scripts/manage_channels.py).
#
# Placement: OUTSIDE the VPC. It needs the public internet (YouTube) and uses
# only DynamoDB and Secrets Manager, so a VPC would only add a NAT gateway.
#
# 300 s: about 100 sequential playlist reads plus video lookups take well under
# a minute; discovery's 40 searches take about as long. 256 MB is plenty.
# No layers: standard library and boto3 only (safe_fetch.py is packed in from
# src/shared).
# ---------------------------------------------------------------------------

locals {
  # The API key itself is never an environment variable: only the name of its secret is.
  environment_variables = {
    REELS_TABLE_NAME          = var.reels_table_name
    REEL_CHANNELS_TABLE_NAME  = var.reel_channels_table_name
    YOUTUBE_API_KEY_SECRET_ID = var.youtube_api_key_secret_name
  }

  # EventBridge input for each task.
  tasks = {
    ingest   = { schedule = "rate(${var.reels_ingest_rate})", description = "Reads the active YouTube channels every ${var.reels_ingest_rate}" }
    recheck  = { schedule = var.recheck_schedule, description = "Rechecks every stored YouTube video once a day" }
    discover = { schedule = var.discovery_schedule, description = "Searches YouTube for new channel candidates once a day" }
  }
}

module "lambda" {
  source = "../lambda"

  function_name = var.function_name
  handler       = "reels_handler.handler"
  filename      = var.filename
  role_arn      = var.role_arn
  architectures = ["arm64"]
  timeout       = 300
  memory_size   = 256

  environment_variables = local.environment_variables
}

# ---------------------------------------------------------------------------
# Schedules
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_event_rule" "task" {
  for_each = local.tasks

  name                = "${var.function_name}-${each.key}"
  description         = each.value.description
  schedule_expression = each.value.schedule
  state               = "ENABLED"
}

resource "aws_cloudwatch_event_target" "task" {
  for_each = local.tasks

  rule  = aws_cloudwatch_event_rule.task[each.key].name
  arn   = module.lambda.alias_arn
  input = jsonencode({ task = each.key })
}

resource "aws_lambda_permission" "allow_eventbridge" {
  for_each = local.tasks

  statement_id  = "AllowReelsIngest${title(each.key)}EventBridgeInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.lambda.function_name
  qualifier     = "live"
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.task[each.key].arn
}

# ---------------------------------------------------------------------------
# Alarms (style of news_ingest; no notification target exists in the project
# yet, the alarms are visible in CloudWatch)
#
# errors: a run crashed or timed out. This includes a refused key or a spent
#   quota (the function raises when YouTube answers 403 so it stops spending).
#
# quota_70_percent: YouTube gives no way to read the remaining quota, so every
#   run writes the units it spent (QuotaUnitsUsed, namespace Knotify/Reels, no
#   dimension so all tasks add up). 7,000 of the 10,000 free daily units in one
#   UTC day. YouTube resets at midnight Pacific time, so the alarm's day and
#   YouTube's day are shifted by 7-8 hours; treat it as a warning, not a ledger.
#
# no_videos_seen: the ingest saw no video at all in any playlist for 24 hours
#   (VideosSeen = entries read from all channels, new or known). A missing
#   datapoint counts as zero, so a function that stopped running alarms too.
#
# channels_failing: 10 or more channels failed in one ingest run, twice in a
#   row. One dead channel is normal and is shown in its row's last_error; ten
#   at once means YouTube changed something.
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "errors" {
  alarm_name          = "${var.function_name}-errors"
  alarm_description   = "knotify reels_ingest crashed, timed out, or YouTube refused the key or quota. Check the logs and the quota alarm."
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

resource "aws_cloudwatch_metric_alarm" "quota_70_percent" {
  alarm_name          = "${var.function_name}-quota-70-percent"
  alarm_description   = "knotify reels_ingest has spent 7,000 of YouTube's 10,000 daily quota units today. Reduce the discovery search list or the ingest frequency, or ask Google for more quota."
  namespace           = "Knotify/Reels"
  metric_name         = "QuotaUnitsUsed"
  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = 7000
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_metric_alarm" "no_videos_seen" {
  alarm_name          = "${var.function_name}-no-videos-seen"
  alarm_description   = "knotify reels_ingest has seen no video in any channel's playlist for 24 hours. The ingest may have stopped, the key may be invalid, or the channel table may be empty."
  namespace           = "Knotify/Reels"
  metric_name         = "VideosSeen"
  dimensions          = { Task = "ingest" }
  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
}

resource "aws_cloudwatch_metric_alarm" "channels_failing" {
  alarm_name          = "${var.function_name}-channels-failing"
  alarm_description   = "10 or more channels failed in one ingest run, two runs in a row. Look at last_error on the rows (scripts/manage_channels.py list)."
  namespace           = "Knotify/Reels"
  metric_name         = "ChannelsFailed"
  dimensions          = { Task = "ingest" }
  statistic           = "Maximum"
  period              = 10800
  evaluation_periods  = 2
  datapoints_to_alarm = 2
  threshold           = 10
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}
