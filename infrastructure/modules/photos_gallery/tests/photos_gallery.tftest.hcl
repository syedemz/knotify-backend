# Plan-mode tests for the photos_gallery module (story 16.F2.3). No AWS access.

provider "aws" {
  region                      = "eu-central-1"
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
  access_key                  = "test"
  secret_key                  = "test"
}

variables {
  environment       = "test"
  filename          = "../lambda/tests/fixtures/dummy.zip"
  role_arn          = "arn:aws:iam::123456789012:role/knotify-test-photos-writer"
  layers            = ["arn:aws:lambda:eu-central-1:123456789012:layer:obs:1"]
  api_id            = "abc123"
  api_execution_arn = "arn:aws:execute-api:eu-central-1:123456789012:abc123"
  authorizer_id     = "auth1"
}

run "function_is_sized_for_processing" {
  command = plan

  assert {
    condition     = module.lambda.function_name == "knotify-photos-test"
    error_message = "function must be named knotify-photos-<environment> (the IAM role grants self-invoke on that name)"
  }
  assert {
    condition     = var.timeout == 60 && var.memory_size == 2048
    error_message = "defaults must be 60 s and 2048 MB"
  }
}

run "all_gallery_and_settings_routes_are_jwt_protected" {
  command = plan

  assert {
    condition     = length(aws_apigatewayv2_route.gallery) == 9
    error_message = "seven gallery routes and two photo-settings routes expected"
  }
  assert {
    condition     = alltrue([for r in aws_apigatewayv2_route.gallery : r.authorization_type == "JWT"])
    error_message = "every route must use the JWT authorizer"
  }
  assert {
    condition     = contains(output.route_keys, "GET /v1/profile/photo-settings") && contains(output.route_keys, "PATCH /v1/profile/photo-settings")
    error_message = "photo-settings GET and PATCH routes must exist (story 16.F2.4)"
  }
  assert {
    condition     = endswith(aws_lambda_permission.api_gateway_settings.source_arn, "/v1/profile/photo-settings")
    error_message = "API Gateway may invoke the function for the photo-settings path only"
  }
  assert {
    condition     = contains(output.route_keys, "PUT /v1/profile/gallery/{photoId}/main") && contains(output.route_keys, "POST /v1/profile/gallery/{photoId}/complete")
    error_message = "complete and set-main routes must exist"
  }
}

run "failed_processing_is_never_retried" {
  command = plan

  assert {
    condition     = aws_lambda_function_event_invoke_config.no_retries.maximum_retry_attempts == 0
    error_message = "async invoke retries must be 0"
  }
}

run "alarms_cover_errors_and_the_50_second_budget" {
  command = plan

  assert {
    condition     = aws_cloudwatch_metric_alarm.errors.metric_name == "Errors" && aws_cloudwatch_metric_alarm.errors.threshold == 1
    error_message = "errors alarm must fire on one error"
  }
  assert {
    condition     = aws_cloudwatch_metric_alarm.slow_processing.metric_name == "Duration" && aws_cloudwatch_metric_alarm.slow_processing.threshold == 50000
    error_message = "duration alarm must fire at the 50 s budget"
  }
}
