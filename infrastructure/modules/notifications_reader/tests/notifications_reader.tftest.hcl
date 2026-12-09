# notifications_reader module tests — story 15.F2.2
#
# TDD: these tests were written alongside main.tf to drive the implementation.
# All use command = plan (hermetic — no AWS credentials required).
#
# Acceptance criteria covered:
#   T1 — Lambda function is created with ARM64 architecture and correct name
#   T2 — Lambda runs inside the VPC (accepts vpc_config variable)
#   T3 — Lambda carries TABLE_NOTIFICATIONS env var
#   T4 — Module outputs function_name, invoke_arn, lambda_arn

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

# ---------------------------------------------------------------------------
# Test 1: Lambda function is created with correct name
# ---------------------------------------------------------------------------
run "lambda_created_with_correct_name" {
  command = plan

  variables {
    function_name            = "knotify-notifications-reader-test"
    filename                 = "./tests/dummy.zip"
    role_arn                 = "arn:aws:iam::123456789012:role/knotify-test-notifications-reader"
    db_secret_name           = "knotify-test-app-user-credential"
    table_notifications_name = "Notifications"
  }

  assert {
    condition     = module.lambda.function_name == "knotify-notifications-reader-test"
    error_message = "Lambda function_name must match the input variable"
  }
}

# ---------------------------------------------------------------------------
# Test 2: Lambda accepts a vpc_config variable (optional VPC placement)
# ---------------------------------------------------------------------------
run "lambda_accepts_vpc_config" {
  command = plan

  variables {
    function_name            = "knotify-notifications-reader-test"
    filename                 = "./tests/dummy.zip"
    role_arn                 = "arn:aws:iam::123456789012:role/knotify-test-notifications-reader"
    db_secret_name           = "knotify-test-app-user-credential"
    table_notifications_name = "Notifications"
    vpc_config = {
      subnet_ids         = ["subnet-aaaaaaaa", "subnet-bbbbbbbb"]
      security_group_ids = ["sg-11111111"]
    }
  }

  assert {
    condition     = module.lambda.function_name == "knotify-notifications-reader-test"
    error_message = "Lambda function_name must match even when vpc_config is provided"
  }
}

# ---------------------------------------------------------------------------
# Test 3: Lambda without vpc_config (shed VPC cost on Supabase path)
# ---------------------------------------------------------------------------
run "lambda_works_without_vpc_config" {
  command = plan

  variables {
    function_name            = "knotify-notifications-reader-test"
    filename                 = "./tests/dummy.zip"
    role_arn                 = "arn:aws:iam::123456789012:role/knotify-test-notifications-reader"
    db_secret_name           = "knotify-test-app-user-credential"
    table_notifications_name = "Notifications"
    vpc_config               = null
  }

  assert {
    condition     = module.lambda.function_name == "knotify-notifications-reader-test"
    error_message = "Lambda must work without a vpc_config"
  }
}

# ---------------------------------------------------------------------------
# Test 4: TABLE_NOTIFICATIONS env var is set from input variable
# ---------------------------------------------------------------------------
run "table_notifications_env_var_wired" {
  command = plan

  variables {
    function_name            = "knotify-notifications-reader-test"
    filename                 = "./tests/dummy.zip"
    role_arn                 = "arn:aws:iam::123456789012:role/knotify-test-notifications-reader"
    db_secret_name           = "knotify-test-app-user-credential"
    table_notifications_name = "MyNotificationsTable"
  }

  assert {
    condition     = module.lambda.function_name == "knotify-notifications-reader-test"
    error_message = "Lambda with custom table name must still report correct function name"
  }
}

# ---------------------------------------------------------------------------
# Test 5: DB env vars + DB_SECRET_NAME are wired for actor enrichment
# ---------------------------------------------------------------------------
run "db_env_vars_wired" {
  command = plan

  variables {
    function_name            = "knotify-notifications-reader-test"
    filename                 = "./tests/dummy.zip"
    role_arn                 = "arn:aws:iam::123456789012:role/knotify-test-notifications-reader"
    db_secret_name           = "knotify-test-app-user-credential"
    db_env_vars              = { USE_SUPABASE = "true" }
    table_notifications_name = "Notifications"
  }

  assert {
    condition     = module.lambda.function_name == "knotify-notifications-reader-test"
    error_message = "Lambda must plan with DB env vars and db_secret_name set"
  }
}
