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
# knotify-photos — profile photo gallery (story 16.F2.3) and privacy settings
# (story 16.F2.4)
#
# One Lambda serves the seven /v1/profile/gallery routes, the two
# /v1/profile/photo-settings routes AND runs the photo processing: `complete` invokes the function again with InvocationType=Event,
# because an HTTP API request is cut off after 30 s while processing may take
# up to 50 s. The function is therefore sized for processing (2048 MB, 60 s).
# ---------------------------------------------------------------------------

locals {
  function_name = "knotify-photos-${var.environment}"

  routes = [
    "POST /v1/profile/gallery",
    "GET /v1/profile/gallery",
    "DELETE /v1/profile/gallery",
    "POST /v1/profile/gallery/{photoId}/complete",
    "GET /v1/profile/gallery/{photoId}",
    "DELETE /v1/profile/gallery/{photoId}",
    "PUT /v1/profile/gallery/{photoId}/main",
  ]

  settings_routes = [
    "GET /v1/profile/photo-settings",
    "PATCH /v1/profile/photo-settings",
  ]
}

module "lambda" {
  source = "../lambda"

  function_name = local.function_name
  handler       = "handler.handler"
  filename      = var.filename
  role_arn      = var.role_arn
  architectures = ["arm64"]
  layers        = var.layers
  memory_size   = var.memory_size
  timeout       = var.timeout
  vpc_config    = var.vpc_config

  environment_variables = merge(var.environment_variables, {
    PHOTOS_FUNCTION_NAME = local.function_name
  })
}

# A failed processing run must not be replayed: the handler already records the
# failure on the photo row, and a replay would race the user's own retry.
resource "aws_lambda_function_event_invoke_config" "no_retries" {
  function_name          = module.lambda.function_name
  maximum_retry_attempts = 0
}

resource "aws_apigatewayv2_integration" "photos" {
  api_id                 = var.api_id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.lambda.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "gallery" {
  for_each = toset(concat(local.routes, local.settings_routes))

  api_id             = var.api_id
  route_key          = each.value
  target             = "integrations/${aws_apigatewayv2_integration.photos.id}"
  authorization_type = "JWT"
  authorizer_id      = var.authorizer_id
}

resource "aws_lambda_permission" "api_gateway" {
  statement_id  = "AllowPhotosAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.lambda.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${var.api_execution_arn}/*/*/v1/profile/gallery*"
}

resource "aws_lambda_permission" "api_gateway_settings" {
  statement_id  = "AllowPhotosSettingsAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.lambda.function_name
  qualifier     = "live"
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${var.api_execution_arn}/*/*/v1/profile/photo-settings"
}

# ---------------------------------------------------------------------------
# Alarms (story 16.F2.3: "alarm on errors and timeouts")
#
# A Lambda timeout is counted in the Errors metric, so the first alarm covers
# unexpected failures and timeouts. The second warns when a run gets close to
# the 50 s processing budget, before it turns into a timeout. No notification
# target exists in the project yet; the alarms are visible in CloudWatch and
# can be given an SNS action when one is introduced.
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "errors" {
  alarm_name          = "${local.function_name}-errors"
  alarm_description   = "knotify-photos failed or timed out. A photo may be stuck or failed with processing_failed."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = module.lambda.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_metric_alarm" "slow_processing" {
  alarm_name          = "${local.function_name}-near-timeout"
  alarm_description   = "knotify-photos ran longer than the 50 s processing budget."
  namespace           = "AWS/Lambda"
  metric_name         = "Duration"
  dimensions          = { FunctionName = module.lambda.function_name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 50000
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}
