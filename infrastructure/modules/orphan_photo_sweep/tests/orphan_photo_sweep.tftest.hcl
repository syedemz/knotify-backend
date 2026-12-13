# orphan_photo_sweep module tests — story 16.F7.1 (command = plan, hermetic)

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
  function_name      = "knotify-orphan-photo-sweep-test"
  filename           = "./tests/dummy.zip"
  role_arn           = "arn:aws:iam::123456789012:role/knotify-test-orphan-photo-sweep"
  db_secret_name     = "knotify-test-app-user-credential"
  male_bucket_name   = "knotify-photos-male-test-aaaa1111"
  female_bucket_name = "knotify-photos-female-test-bbbb2222"
  db_env_vars = {
    USE_SUPABASE = "false"
    AURORA_HOST  = "knotify-test.cluster.eu-central-1.rds.amazonaws.com"
  }
  vpc_config = {
    subnet_ids         = ["subnet-0000000000000001"]
    security_group_ids = ["sg-0000000000000001"]
  }
}

run "dry_run_is_the_default" {
  command = plan

  assert {
    condition     = output.environment_variables["DRY_RUN"] == "true"
    error_message = "the sweep must be a dry run unless dry_run is explicitly set to false"
  }
}

run "dry_run_false_is_passed_through_only_when_asked" {
  command = plan

  variables {
    dry_run = false
  }

  assert {
    condition     = output.environment_variables["DRY_RUN"] == "false"
    error_message = "dry_run = false must reach the function"
  }
}

run "safety_limit_and_buckets_reach_the_function_and_only_photo_buckets_are_named" {
  command = plan

  assert {
    condition = (
      output.environment_variables["MAX_ORPHANS"] == "500"
      && output.environment_variables["MALE_BUCKET_NAME"] == "knotify-photos-male-test-aaaa1111"
      && output.environment_variables["FEMALE_BUCKET_NAME"] == "knotify-photos-female-test-bbbb2222"
      && output.environment_variables["DB_SECRET_NAME"] == "knotify-test-app-user-credential"
      && !contains(keys(output.environment_variables), "DOCUMENT_BUCKET_NAME")
    )
    error_message = "the sweep must know the two photo buckets and the limit, and never the document bucket"
  }
}

run "schedule_is_daily_and_enabled" {
  command = plan

  assert {
    condition     = aws_cloudwatch_event_rule.daily.schedule_expression == "rate(1 day)" && aws_cloudwatch_event_rule.daily.state == "ENABLED"
    error_message = "the sweep runs once a day"
  }
}

run "eventbridge_target_and_permission_point_at_the_live_alias" {
  command = plan

  override_module {
    target = module.lambda
    outputs = {
      alias_arn     = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-orphan-photo-sweep-test:live"
      function_name = "knotify-orphan-photo-sweep-test"
      invoke_arn    = "arn:aws:apigateway:eu-central-1:lambda:path/2015-03-31/functions/arn:aws:lambda:eu-central-1:123456789012:function:knotify-orphan-photo-sweep-test:live/invocations"
    }
  }

  assert {
    condition = (
      aws_cloudwatch_event_target.lambda.arn == "arn:aws:lambda:eu-central-1:123456789012:function:knotify-orphan-photo-sweep-test:live"
      && aws_lambda_permission.allow_eventbridge.principal == "events.amazonaws.com"
      && aws_lambda_permission.allow_eventbridge.qualifier == "live"
    )
    error_message = "EventBridge must invoke the live alias"
  }
}

run "errors_alarm_covers_failures_and_the_safety_limit" {
  command = plan

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.errors.metric_name == "Errors"
      && aws_cloudwatch_metric_alarm.errors.namespace == "AWS/Lambda"
      && aws_cloudwatch_metric_alarm.errors.threshold == 1
      && aws_cloudwatch_metric_alarm.errors.treat_missing_data == "notBreaching"
    )
    error_message = "one failed run must raise the Errors alarm"
  }
}

run "orphans_alarm_reads_the_sweep_metric" {
  command = plan

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.orphans_found.namespace == "Knotify/PhotoSweep"
      && aws_cloudwatch_metric_alarm.orphans_found.metric_name == "OrphanFolders"
      && aws_cloudwatch_metric_alarm.orphans_found.threshold == 20
    )
    error_message = "the OrphanFolders alarm must read the metric the handler emits"
  }
}
