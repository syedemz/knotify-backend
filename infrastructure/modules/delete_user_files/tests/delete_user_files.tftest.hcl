# delete_user_files module tests — story 16.F7.1 (command = plan, hermetic)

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
  function_name        = "knotify-delete-user-files-test"
  filename             = "./tests/dummy.zip"
  role_arn             = "arn:aws:iam::123456789012:role/knotify-test-delete-user-files"
  male_bucket_name     = "knotify-photos-male-test-aaaa1111"
  female_bucket_name   = "knotify-photos-female-test-bbbb2222"
  document_bucket_name = "knotify-profile-validation-documents-test-cccc3333"
}

run "function_name_is_passed_to_the_lambda_submodule" {
  command = plan

  assert {
    condition     = module.lambda.function_name == "knotify-delete-user-files-test"
    error_message = "function_name must reach the lambda sub-module"
  }
}

run "lambda_arn_output_is_the_live_alias" {
  command = plan

  override_module {
    target = module.lambda
    outputs = {
      alias_arn     = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-delete-user-files-test:live"
      function_name = "knotify-delete-user-files-test"
      invoke_arn    = "arn:aws:apigateway:eu-central-1:lambda:path/2015-03-31/functions/arn:aws:lambda:eu-central-1:123456789012:function:knotify-delete-user-files-test:live/invocations"
    }
  }

  assert {
    condition     = output.lambda_arn == "arn:aws:lambda:eu-central-1:123456789012:function:knotify-delete-user-files-test:live"
    error_message = "lambda_arn must be the live alias ARN so Step Functions invokes the published version"
  }
}
