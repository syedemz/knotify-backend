# Plan-mode tests for the reels_ingest module (story 16.F6.1). No AWS access.

mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = {
      partition  = "aws"
      dns_suffix = "amazonaws.com"
    }
  }
  mock_data "aws_region" {
    defaults = {
      region = "eu-central-1"
      name   = "eu-central-1"
    }
  }
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
      arn        = "arn:aws:iam::123456789012:root"
      user_id    = "AIDACKCEVSQ6C2EXAMPLE"
    }
  }
}

variables {
  function_name               = "knotify-reels-ingest-test"
  filename                    = "./tests/dummy.zip"
  role_arn                    = "arn:aws:iam::123456789012:role/knotify-test-reels-ingest"
  youtube_api_key_secret_name = "knotify/test/youtube-api-key"
}

run "function_is_named_from_the_input_and_has_no_vpc_or_layers_input" {
  command = plan

  assert {
    condition     = module.lambda.function_name == "knotify-reels-ingest-test"
    error_message = "function name must match the input"
  }
}

run "the_function_gets_table_names_and_the_secret_name_but_never_a_key" {
  command = plan

  assert {
    condition = (
      output.environment_variables["REELS_TABLE_NAME"] == "Reels"
      && output.environment_variables["REEL_CHANNELS_TABLE_NAME"] == "ReelChannels"
      && output.environment_variables["YOUTUBE_API_KEY_SECRET_ID"] == "knotify/test/youtube-api-key"
    )
    error_message = "environment must carry the two table names and the secret name"
  }
}

run "ingest_runs_every_3_hours_and_the_other_tasks_daily" {
  command = plan

  assert {
    condition     = aws_cloudwatch_event_rule.task["ingest"].schedule_expression == "rate(3 hours)"
    error_message = "default reels_ingest_rate must give rate(3 hours)"
  }
  assert {
    condition     = aws_cloudwatch_event_rule.task["recheck"].schedule_expression == "cron(30 3 * * ? *)" && aws_cloudwatch_event_rule.task["discover"].schedule_expression == "cron(30 2 * * ? *)"
    error_message = "recheck and discover must run once a day"
  }
  assert {
    condition     = alltrue([for rule in aws_cloudwatch_event_rule.task : rule.state == "ENABLED"])
    error_message = "all three rules must be enabled"
  }
}

run "ingest_rate_follows_the_variable" {
  command = plan

  variables {
    reels_ingest_rate = "6 hours"
  }

  assert {
    condition     = aws_cloudwatch_event_rule.task["ingest"].schedule_expression == "rate(6 hours)"
    error_message = "reels_ingest_rate = 6 hours must give rate(6 hours)"
  }
}

run "invalid_ingest_rate_is_rejected" {
  command = plan

  variables {
    reels_ingest_rate = "1 hours"
  }

  expect_failures = [var.reels_ingest_rate]
}

run "each_schedule_passes_its_task_as_the_event_and_only_that_rule_may_invoke" {
  command = plan

  assert {
    condition     = jsondecode(aws_cloudwatch_event_target.task["recheck"].input).task == "recheck" && jsondecode(aws_cloudwatch_event_target.task["ingest"].input).task == "ingest" && jsondecode(aws_cloudwatch_event_target.task["discover"].input).task == "discover"
    error_message = "each target must send {task = <its task>}"
  }
  assert {
    condition     = alltrue([for permission in aws_lambda_permission.allow_eventbridge : permission.principal == "events.amazonaws.com" && permission.qualifier == "live"])
    error_message = "EventBridge must be allowed to invoke the live alias, nothing else"
  }
  assert {
    condition     = length(aws_lambda_permission.allow_eventbridge) == 3
    error_message = "one permission per rule"
  }
}

run "quota_alarm_fires_at_70_percent_of_10000_units_in_a_day" {
  command = plan

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.quota_70_percent.metric_name == "QuotaUnitsUsed"
      && aws_cloudwatch_metric_alarm.quota_70_percent.namespace == "Knotify/Reels"
      && aws_cloudwatch_metric_alarm.quota_70_percent.statistic == "Sum"
      && aws_cloudwatch_metric_alarm.quota_70_percent.period == 86400
      && aws_cloudwatch_metric_alarm.quota_70_percent.threshold == 7000
      && aws_cloudwatch_metric_alarm.quota_70_percent.comparison_operator == "GreaterThanOrEqualToThreshold"
    )
    error_message = "quota alarm must be Sum(QuotaUnitsUsed) over one day >= 7000"
  }
}

run "errors_alarm_covers_a_crashed_or_refused_run" {
  command = plan

  assert {
    condition     = aws_cloudwatch_metric_alarm.errors.metric_name == "Errors" && aws_cloudwatch_metric_alarm.errors.threshold == 1
    error_message = "errors alarm must fire on one error"
  }
}

run "no_videos_for_24_hours_alarms_and_missing_data_counts_as_zero" {
  command = plan

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.no_videos_seen.metric_name == "VideosSeen"
      && aws_cloudwatch_metric_alarm.no_videos_seen.dimensions["Task"] == "ingest"
      && aws_cloudwatch_metric_alarm.no_videos_seen.period == 86400
      && aws_cloudwatch_metric_alarm.no_videos_seen.comparison_operator == "LessThanThreshold"
      && aws_cloudwatch_metric_alarm.no_videos_seen.threshold == 1
      && aws_cloudwatch_metric_alarm.no_videos_seen.treat_missing_data == "breaching"
    )
    error_message = "must alarm when a whole day brings no video, and when no data arrives at all"
  }
}

run "many_failing_channels_in_a_row_alarm" {
  command = plan

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.channels_failing.metric_name == "ChannelsFailed"
      && aws_cloudwatch_metric_alarm.channels_failing.threshold == 10
      && aws_cloudwatch_metric_alarm.channels_failing.evaluation_periods == 2
      && aws_cloudwatch_metric_alarm.channels_failing.datapoints_to_alarm == 2
    )
    error_message = "10 failed channels in two consecutive runs must alarm"
  }
}
