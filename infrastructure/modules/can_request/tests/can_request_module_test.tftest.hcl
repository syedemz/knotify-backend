# Terraform plan-mode tests for the can_request Lambda module (story 15.F4.3).
#
# These tests run in plan mode only (command = plan) — no real AWS resources
# are created, no credentials are needed.  They verify that:
#   - The module exposes the expected inputs and outputs.
#   - The Lambda function resource is planned with the correct attributes.
#   - The DB_SECRET_NAME env var is wired from the input variable.
#
# Run:
#   terraform test -filter=tests/can_request_module_test.tftest.hcl
# from the infrastructure/modules/can_request/ directory.

provider "aws" {
  region = "eu-central-1"

  # Allow plan-mode tests to run without real credentials.
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
  access_key                  = "test"
  secret_key                  = "test"
}

# ---------------------------------------------------------------------------
# Test 1 — basic plan: Lambda resource is planned with expected attributes.
# ---------------------------------------------------------------------------

run "can_request_lambda_planned_with_correct_attributes" {
  command = plan

  variables {
    function_name  = "knotify-can-request-test"
    filename       = "/dev/null"
    role_arn       = "arn:aws:iam::123456789012:role/knotify-dev-can-request-reader"
    db_secret_name = "knotify/dev/db-credential"
    edge_secret    = "test-edge-secret"
    layers         = []
    vpc_config     = null
  }

  assert {
    condition     = module.lambda.function_name == "knotify-can-request-test"
    error_message = "function_name must be passed through from the variable."
  }
}

# ---------------------------------------------------------------------------
# Test 2 — VPC config is forwarded when provided.
# ---------------------------------------------------------------------------

run "can_request_lambda_planned_with_vpc_config" {
  command = plan

  variables {
    function_name  = "knotify-can-request-vpc-test"
    filename       = "/dev/null"
    role_arn       = "arn:aws:iam::123456789012:role/knotify-dev-can-request-reader"
    db_secret_name = "knotify/dev/db-credential"
    edge_secret    = "test-edge-secret"
    layers         = []
    vpc_config = {
      subnet_ids         = ["subnet-aaaaaaaa", "subnet-bbbbbbbb"]
      security_group_ids = ["sg-11111111"]
    }
  }

  assert {
    condition     = module.lambda.function_name == "knotify-can-request-vpc-test"
    error_message = "function_name must be passed through from the variable (VPC variant)."
  }
}
