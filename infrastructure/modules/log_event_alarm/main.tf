terraform {
  required_version = ">= 1.9.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.20"
    }
  }
}

# Counts structured log lines whose `message` equals var.log_message and alarms
# on the first one in a 5-minute window. For events a Lambda logs but swallows
# (so the Errors metric never sees them).

resource "aws_cloudwatch_log_metric_filter" "this" {
  name           = var.alarm_name
  log_group_name = var.log_group_name
  pattern        = "{ $.message = \"${var.log_message}\" }"

  metric_transformation {
    name      = var.metric_name
    namespace = var.metric_namespace
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "this" {
  alarm_name          = var.alarm_name
  alarm_description   = var.alarm_description
  namespace           = var.metric_namespace
  metric_name         = var.metric_name
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  depends_on = [aws_cloudwatch_log_metric_filter.this]
}
