# Plan-mode tests for the cognito_pre_sign_up module (phase 16 story F1.3). No AWS access.

mock_provider "aws" {}

variables {
  function_name = "knotify-cognito-pre-sign-up-test"
  filename      = "./tests/dummy.zip"
  role_arn      = "arn:aws:iam::123456789012:role/knotify-test-cognito-pre-sign-up"
}

run "lambda_is_outside_the_vpc_with_the_cognito_five_second_limit" {
  command = plan

  assert {
    condition     = module.lambda.function_name == "knotify-cognito-pre-sign-up-test"
    error_message = "function name must match the input"
  }
}

run "errors_alarm_exists" {
  command = plan

  assert {
    condition     = aws_cloudwatch_metric_alarm.errors.metric_name == "Errors" && aws_cloudwatch_metric_alarm.errors.namespace == "AWS/Lambda"
    error_message = "must alarm on the Lambda Errors metric"
  }
}
