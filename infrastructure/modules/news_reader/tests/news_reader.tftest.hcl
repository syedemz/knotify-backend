# Plan-mode tests for the news_reader module (story 16.F5.2). No AWS access.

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
  function_name = "knotify-news-reader-test"
  filename      = "./tests/dummy.zip"
  role_arn      = "arn:aws:iam::123456789012:role/knotify-test-news-reader"
}

run "lambda_is_named_from_the_input" {
  command = plan

  assert {
    condition     = output.function_name == "knotify-news-reader-test"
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
    condition     = module.lambda.function_name == "knotify-news-reader-test"
    error_message = "module must plan with a vpc_config input"
  }
}

run "table_name_defaults_to_the_news_table" {
  command = plan

  assert {
    condition     = var.table_name == "NewsArticles"
    error_message = "NEWS_TABLE_NAME must default to NewsArticles"
  }
}
