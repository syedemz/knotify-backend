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
# cognito_pre_sign_up Lambda - phase 16 story F1.3
#
# Cognito PreSignUp trigger: safe Google account linking. See the handler
# docstring for the rules and the fail-closed / fail-open policy.
#
# Placement: OUTSIDE the VPC. It only calls the Cognito IDP public endpoint, and
# a VPC cold start (ENI) would eat into the 5 seconds Cognito allows a trigger.
# Timeout 5 s = the Cognito limit. Memory 256 MB: boto3 import is CPU bound.
# No environment variables: the pool id arrives in the event (userPoolId), which
# also avoids a cycle (the pool needs this Lambda's ARN).
# ---------------------------------------------------------------------------

module "lambda" {
  source = "../lambda"

  function_name = var.function_name
  handler       = "handler.handler"
  filename      = var.filename
  role_arn      = var.role_arn
  architectures = ["arm64"]
  timeout       = 5
  memory_size   = 256
  layers        = var.layers
}

# The trigger runs on every sign-up. Fail-closed on the Google path means an
# Errors spike here is a Google sign-up outage, so it alarms.
resource "aws_cloudwatch_metric_alarm" "errors" {
  alarm_name          = "${var.function_name}-errors"
  alarm_description   = "The pre-sign-up trigger raised an error or timed out. Google sign-ups are refused while this lasts (native sign-ups are allowed through)."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = module.lambda.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}
