# Plan-mode tests for the log_event_alarm module (phase 16 story F1.3).

mock_provider "aws" {}

variables {
  alarm_name        = "knotify-test-db-insert-failed"
  alarm_description = "test"
  log_group_name    = "/aws/lambda/knotify-test"
  log_message       = "db_insert_failed"
  metric_namespace  = "Knotify/Test"
  metric_name       = "DbInsertFailed"
}

run "filter_matches_the_exact_json_message_and_counts_one" {
  command = plan

  assert {
    condition     = aws_cloudwatch_log_metric_filter.this.pattern == "{ $.message = \"db_insert_failed\" }"
    error_message = "pattern must match the structured log message exactly"
  }
  assert {
    condition     = aws_cloudwatch_log_metric_filter.this.metric_transformation[0].value == "1"
    error_message = "each matching line counts as 1"
  }
}

run "alarm_fires_on_the_first_event_and_ignores_silence" {
  command = plan

  assert {
    condition     = aws_cloudwatch_metric_alarm.this.threshold == 1 && aws_cloudwatch_metric_alarm.this.comparison_operator == "GreaterThanOrEqualToThreshold"
    error_message = "one event must alarm"
  }
  assert {
    condition     = aws_cloudwatch_metric_alarm.this.treat_missing_data == "notBreaching"
    error_message = "no data means no failures"
  }
  assert {
    condition     = aws_cloudwatch_metric_alarm.this.metric_name == "DbInsertFailed" && aws_cloudwatch_metric_alarm.this.namespace == "Knotify/Test"
    error_message = "alarm must read the metric the filter publishes"
  }
}
