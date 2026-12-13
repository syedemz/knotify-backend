# Plan-mode tests for the news_ingest module (story 16.F5.1). No AWS access.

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
  function_name = "knotify-news-ingest-test"
  filename      = "./tests/dummy.zip"
  role_arn      = "arn:aws:iam::123456789012:role/knotify-test-news-ingest"
  feeds_file    = "../../src/functions/news_ingest/news_feeds.json"
}

# The module has no vpc_config input at all, so the function cannot be
# VPC-attached (it needs the internet and uses no database); planning
# successfully without one is the check, as in stale_token_cleanup.
run "lambda_is_named_from_the_input_and_plans_without_a_vpc" {
  command = plan

  assert {
    condition     = module.lambda.function_name == "knotify-news-ingest-test"
    error_message = "function name must match the input"
  }
}

run "schedule_defaults_to_one_hour" {
  command = plan

  assert {
    condition     = aws_cloudwatch_event_rule.refresh.schedule_expression == "rate(1 hour)"
    error_message = "default news_refresh_rate must give rate(1 hour)"
  }
  assert {
    condition     = aws_cloudwatch_event_rule.refresh.state == "ENABLED"
    error_message = "rule must be enabled"
  }
}

run "schedule_follows_news_refresh_rate" {
  command = plan

  variables {
    news_refresh_rate = "6 hours"
  }

  assert {
    condition     = aws_cloudwatch_event_rule.refresh.schedule_expression == "rate(6 hours)"
    error_message = "news_refresh_rate = 6 hours must give rate(6 hours)"
  }
}

run "invalid_refresh_rate_is_rejected" {
  command = plan

  variables {
    news_refresh_rate = "1 hours"
  }

  expect_failures = [var.news_refresh_rate]
}

run "only_eventbridge_rule_may_invoke_the_function" {
  command = plan

  assert {
    condition     = aws_lambda_permission.allow_eventbridge.principal == "events.amazonaws.com" && aws_lambda_permission.allow_eventbridge.qualifier == "live"
    error_message = "EventBridge must be allowed to invoke the live alias"
  }
}

run "every_enabled_feed_has_a_24_hour_alarm_and_disabled_feeds_do_not" {
  command = plan

  assert {
    condition     = contains(output.monitored_feed_names, "Greater Kashmir") && contains(output.monitored_feed_names, "BBC News")
    error_message = "enabled feeds must be monitored"
  }
  assert {
    condition     = !contains(output.monitored_feed_names, "State Times") && !contains(output.monitored_feed_names, "Daily Excelsior")
    error_message = "disabled feeds must not have an alarm"
  }
  assert {
    condition     = length(aws_cloudwatch_metric_alarm.feed_yields_nothing) == length(output.monitored_feed_names)
    error_message = "one alarm per monitored feed"
  }
}

run "feed_alarm_fires_after_24_hourly_zero_or_missing_datapoints" {
  command = plan

  assert {
    condition = alltrue([
      for alarm in aws_cloudwatch_metric_alarm.feed_yields_nothing :
      alarm.metric_name == "ItemsUsable"
      && alarm.namespace == "Knotify/News"
      && alarm.period == 3600
      && alarm.evaluation_periods == 24
      && alarm.datapoints_to_alarm == 24
      && alarm.threshold == 1
      && alarm.comparison_operator == "LessThanThreshold"
      && alarm.treat_missing_data == "breaching"
    ])
    error_message = "every feed alarm must need 24 consecutive hourly sums below 1, with missing data counting as breaching"
  }
  assert {
    condition     = aws_cloudwatch_metric_alarm.feed_yields_nothing["Greater Kashmir"].alarm_name == "knotify-news-ingest-test-feed-greater-kashmir"
    error_message = "alarm names are the lower-case feed name with dashes"
  }
}

run "errors_alarm_covers_a_crashed_run" {
  command = plan

  assert {
    condition     = aws_cloudwatch_metric_alarm.errors.metric_name == "Errors" && aws_cloudwatch_metric_alarm.errors.threshold == 1
    error_message = "errors alarm must fire on one error"
  }
}
