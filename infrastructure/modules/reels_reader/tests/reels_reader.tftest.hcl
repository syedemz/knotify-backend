# Plan-mode tests for the reels_reader module (story 16.F6.2). No AWS access.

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
  function_name = "knotify-reels-reader-test"
  filename      = "./tests/dummy.zip"
  role_arn      = "arn:aws:iam::123456789012:role/knotify-test-reels-reader"
}

run "lambda_is_named_from_the_input" {
  command = plan

  assert {
    condition     = output.function_name == "knotify-reels-reader-test"
    error_message = "function name must match the input"
  }
}

run "lambda_plans_inside_a_vpc_when_given_a_vpc_config" {
  command = plan

  variables {
    vpc_config = {
      subnet_ids         = ["subnet-aaa111"]
      security_group_ids = ["sg-bbb222"]
    }
  }

  assert {
    condition     = module.lambda.function_name == "knotify-reels-reader-test"
    error_message = "module must plan with a vpc_config input"
  }
}

run "table_name_defaults_to_the_reels_table" {
  command = plan

  assert {
    condition     = var.table_name == "Reels"
    error_message = "REELS_TABLE_NAME must default to Reels"
  }
}

run "both_sources_are_served_by_default" {
  command = plan

  assert {
    condition     = toset(var.enabled_sources) == toset(["youtube", "instagram"])
    error_message = "both sources must be enabled by default"
  }
}

run "one_source_can_be_switched_off" {
  command = plan

  variables {
    enabled_sources = ["youtube"]
  }

  assert {
    condition     = module.lambda.function_name == "knotify-reels-reader-test"
    error_message = "a single enabled source must plan"
  }
}

run "no_sources_is_refused" {
  command = plan

  variables {
    enabled_sources = []
  }

  expect_failures = [var.enabled_sources]
}

run "an_unknown_source_is_refused" {
  command = plan

  variables {
    enabled_sources = ["youtube", "tiktok"]
  }

  expect_failures = [var.enabled_sources]
}
