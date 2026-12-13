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
# orphan_photo_sweep Lambda function — story 16.F7.1
#
# Daily sweep that removes photo folders no `user_photos` row refers to and that
# are older than one day (leftovers of a failed upload cleanup or a failed
# deletion). It is DESTRUCTIVE, so:
#   - it runs in dry-run mode unless var.dry_run is set to false (default true)
#   - a run that would delete more than var.max_orphans folders in one bucket
#     deletes nothing and fails, which trips the Errors alarm
#   - it only ever deletes folders of the known <h>/ProfileImages/<uuid>/,
#     <h>/MainProfilePic/<uuid>/ and Incoming/<h>/<uuid>.jpg layout
#
# Placement: INSIDE the VPC when vpc_config is set (it reads user_photos), like
# hard_purge. In prod it reaches the photo buckets through the S3 gateway
# endpoint, whose policy already allows both photo buckets.
#
# Alarms (in the style of photos_gallery): Errors (any failed run, including the
# safety limit) and OrphanFolders (the deletion step is leaving files behind).
# No notification target exists in the project yet; the alarms are visible in
# CloudWatch and can be given an SNS action later.
# ---------------------------------------------------------------------------

locals {
  environment_variables = merge(var.db_env_vars, {
    DB_SECRET_NAME     = var.db_secret_name
    MALE_BUCKET_NAME   = var.male_bucket_name
    FEMALE_BUCKET_NAME = var.female_bucket_name
    DRY_RUN            = var.dry_run ? "true" : "false"
    MAX_ORPHANS        = tostring(var.max_orphans)
  })
}

module "lambda" {
  source = "../lambda"

  function_name         = var.function_name
  handler               = "handler.handler"
  filename              = var.filename
  role_arn              = var.role_arn
  layers                = var.layers
  architectures         = ["arm64"]
  timeout               = 900
  memory_size           = 256
  vpc_config            = var.vpc_config
  environment_variables = local.environment_variables
}

resource "aws_cloudwatch_event_rule" "daily" {
  name                = "${var.function_name}-daily"
  description         = "Daily sweep of photo folders that no user_photos row refers to"
  schedule_expression = "rate(1 day)"
  state               = "ENABLED"
}

resource "aws_cloudwatch_event_target" "lambda" {
  rule = aws_cloudwatch_event_rule.daily.name
  arn  = module.lambda.alias_arn
}

resource "aws_lambda_permission" "allow_eventbridge" {
  statement_id  = "AllowOrphanPhotoSweepEventBridgeInvoke"
  action        = "lambda:InvokeFunction"
  function_name = module.lambda.function_name
  qualifier     = "live"
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.daily.arn
}

resource "aws_cloudwatch_metric_alarm" "errors" {
  alarm_name          = "${var.function_name}-errors"
  alarm_description   = "The orphan photo sweep failed, timed out or refused to delete because it found more orphan folders than MAX_ORPHANS."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = module.lambda.function_name }
  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_metric_alarm" "orphans_found" {
  alarm_name          = "${var.function_name}-orphans-found"
  alarm_description   = "The orphan photo sweep found ${var.orphans_alarm_threshold} or more orphan photo folders in one run. Account deletion or photo delete is leaving files behind."
  namespace           = "Knotify/PhotoSweep"
  metric_name         = "OrphanFolders"
  statistic           = "Maximum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = var.orphans_alarm_threshold
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
}
