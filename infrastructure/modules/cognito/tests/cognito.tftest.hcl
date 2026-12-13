# Cognito module tests — all use command = plan (hermetic, no AWS credentials required)
# Tests are designed so `terraform test` exits 0 from infrastructure/modules/cognito/
#
# TDD note: this file was authored BEFORE main.tf/variables.tf/outputs.tf to drive
# the implementation shape via acceptance criteria.
#
# mock_provider overrides supply deterministic values for the data sources used
# to construct the user_pool_endpoint output:
#   data.aws_region.current.region → "eu-central-1"
#   data.aws_cognito_user_pool.this.id → supplied via override_resource
#
# Tests covered (acceptance criteria mapping):
#   Test 1  — password policy fields (AC 1)
#   Test 2  — username_attributes = ["email"] and auto_verified_attributes = ["email"] (AC 1)
#   Test 3  — mfa_configuration = "OPTIONAL" (AC 1)
#   Test 4  — account_recovery email-only, no SMS (AC 1)
#   Test 5  — schema attributes: given_name, family_name, gender, birthdate present + properties (AC 2)
#   Test 6  — preferred_username absent from schema (AC 3)
#   Test 7  — advanced_security_mode wired to variable, default "AUDIT" (AC 4)
#   Test 8  — token_validity_units: access=hours, id=hours, refresh=days (AC 5)
#   Test 9  — outputs user_pool_id, user_pool_arn, user_pool_endpoint resolve (AC 6)

mock_provider "aws" {
  mock_data "aws_region" {
    defaults = {
      region = "eu-central-1"
      name   = "eu-central-1"
    }
  }

  # Fixture only; the real values live in Secrets Manager and are never in the repo.
  mock_data "aws_secretsmanager_secret_version" {
    defaults = {
      secret_string = "{\"client_id\":\"fixture-client-id\",\"client_secret\":\"fixture-client-secret\"}"
    }
  }
}

# ---------------------------------------------------------------------------
# File-level variable defaults
#
# post_confirmation_lambda_arn: supplied as a sentinel ARN so all run blocks
# that don't exercise trigger wiring don't need to set it individually.
# Run blocks for story 4.3 tests override this with the exact ARN being
# asserted to keep those assertions precise.
# ---------------------------------------------------------------------------

variables {
  post_confirmation_lambda_arn    = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-post-confirmation-sentinel"
  pre_token_generation_lambda_arn = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-token-generation-sentinel"
  pre_sign_up_lambda_arn          = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-sign-up-sentinel"
}

# ---------------------------------------------------------------------------
# Test 1: Password policy meets all requirements
#
# Satisfies AC 1: password_policy minimum_length=12, require_uppercase=true,
# require_lowercase=true, require_numbers=true, require_symbols=true.
# ---------------------------------------------------------------------------
run "password_policy_meets_requirements" {
  command = plan

  variables {
    name        = "knotify-test-user-pool"
    environment = "test"
  }

  assert {
    condition     = aws_cognito_user_pool.this.password_policy[0].minimum_length == 12
    error_message = "password_policy minimum_length must be 12"
  }

  assert {
    condition     = aws_cognito_user_pool.this.password_policy[0].require_uppercase == true
    error_message = "password_policy require_uppercase must be true"
  }

  assert {
    condition     = aws_cognito_user_pool.this.password_policy[0].require_lowercase == true
    error_message = "password_policy require_lowercase must be true"
  }

  assert {
    condition     = aws_cognito_user_pool.this.password_policy[0].require_numbers == true
    error_message = "password_policy require_numbers must be true"
  }

  assert {
    condition     = aws_cognito_user_pool.this.password_policy[0].require_symbols == true
    error_message = "password_policy require_symbols must be true"
  }
}

# ---------------------------------------------------------------------------
# Test 2: username_attributes and auto_verified_attributes are email-only
#
# Satisfies AC 1: username_attributes=["email"],
# auto_verified_attributes=["email"].
# ---------------------------------------------------------------------------
run "email_as_username_and_auto_verified" {
  command = plan

  variables {
    name        = "knotify-test-user-pool"
    environment = "test"
  }

  assert {
    condition     = contains(tolist(aws_cognito_user_pool.this.username_attributes), "email") && length(aws_cognito_user_pool.this.username_attributes) == 1
    error_message = "username_attributes must be [email] only"
  }

  assert {
    condition     = contains(tolist(aws_cognito_user_pool.this.auto_verified_attributes), "email") && length(aws_cognito_user_pool.this.auto_verified_attributes) == 1
    error_message = "auto_verified_attributes must be [email] only"
  }
}

# ---------------------------------------------------------------------------
# Test 3: mfa_configuration is "OPTIONAL"
#
# Satisfies AC 1: mfa_configuration="OPTIONAL".
# MFA enforcement is deferred to phase 11 hardening; OPTIONAL means users
# can opt in but are not forced to enroll.
# ---------------------------------------------------------------------------
run "mfa_configuration_is_optional" {
  command = plan

  variables {
    name        = "knotify-test-user-pool"
    environment = "test"
  }

  assert {
    condition     = aws_cognito_user_pool.this.mfa_configuration == "OPTIONAL"
    error_message = "mfa_configuration must be OPTIONAL"
  }
}

# ---------------------------------------------------------------------------
# Test 4: account_recovery uses email only — no SMS mechanism
#
# Satisfies AC 1: account_recovery_setting with email as the only recovery
# mechanism. SMS is explicitly excluded.
# ---------------------------------------------------------------------------
run "account_recovery_email_only_no_sms" {
  command = plan

  variables {
    name        = "knotify-test-user-pool"
    environment = "test"
  }

  assert {
    condition     = length(aws_cognito_user_pool.this.account_recovery_setting[0].recovery_mechanism) == 1
    error_message = "account_recovery_setting must have exactly one recovery mechanism"
  }

  assert {
    condition = anytrue([
      for m in aws_cognito_user_pool.this.account_recovery_setting[0].recovery_mechanism : m.name == "verified_email"
    ])
    error_message = "account_recovery mechanism must be verified_email"
  }

  assert {
    condition = anytrue([
      for m in aws_cognito_user_pool.this.account_recovery_setting[0].recovery_mechanism : m.priority == 1 && m.name == "verified_email"
    ])
    error_message = "verified_email recovery mechanism must have priority 1"
  }
}

# ---------------------------------------------------------------------------
# Test 5: Schema attributes — given_name, family_name, gender, birthdate
#         all present with correct mutability and required=false
#
# Satisfies AC 2: all four attrs declared for forward-compatibility with
# social IDP federation (schema is immutable post-creation).
# All are mutable=true, required=false (optional in v1 email-only signup).
# ---------------------------------------------------------------------------
run "schema_attributes_present_with_correct_properties" {
  command = plan

  variables {
    name        = "knotify-test-user-pool"
    environment = "test"
  }

  # given_name
  assert {
    condition = anytrue([
      for s in aws_cognito_user_pool.this.schema : s.name == "given_name"
    ])
    error_message = "schema must include given_name attribute"
  }

  assert {
    condition = alltrue([
      for s in aws_cognito_user_pool.this.schema : s.mutable == true if s.name == "given_name"
    ])
    error_message = "given_name must be mutable=true"
  }

  assert {
    condition = alltrue([
      for s in aws_cognito_user_pool.this.schema : s.required == false if s.name == "given_name"
    ])
    error_message = "given_name must be required=false"
  }

  # family_name
  assert {
    condition = anytrue([
      for s in aws_cognito_user_pool.this.schema : s.name == "family_name"
    ])
    error_message = "schema must include family_name attribute"
  }

  assert {
    condition = alltrue([
      for s in aws_cognito_user_pool.this.schema : s.mutable == true if s.name == "family_name"
    ])
    error_message = "family_name must be mutable=true"
  }

  assert {
    condition = alltrue([
      for s in aws_cognito_user_pool.this.schema : s.required == false if s.name == "family_name"
    ])
    error_message = "family_name must be required=false"
  }

  # gender
  assert {
    condition = anytrue([
      for s in aws_cognito_user_pool.this.schema : s.name == "gender"
    ])
    error_message = "schema must include gender attribute"
  }

  assert {
    condition = alltrue([
      for s in aws_cognito_user_pool.this.schema : s.mutable == true if s.name == "gender"
    ])
    error_message = "gender must be mutable=true"
  }

  assert {
    condition = alltrue([
      for s in aws_cognito_user_pool.this.schema : s.required == false if s.name == "gender"
    ])
    error_message = "gender must be required=false"
  }

  # birthdate
  assert {
    condition = anytrue([
      for s in aws_cognito_user_pool.this.schema : s.name == "birthdate"
    ])
    error_message = "schema must include birthdate attribute"
  }

  assert {
    condition = alltrue([
      for s in aws_cognito_user_pool.this.schema : s.mutable == true if s.name == "birthdate"
    ])
    error_message = "birthdate must be mutable=true"
  }

  assert {
    condition = alltrue([
      for s in aws_cognito_user_pool.this.schema : s.required == false if s.name == "birthdate"
    ])
    error_message = "birthdate must be required=false"
  }
}

# ---------------------------------------------------------------------------
# Test 6: preferred_username is NOT in the schema
#
# Satisfies AC 3: preferred_username must not appear as a schema attribute,
# sign-in alias, or auto-verified attribute. The display handle is stored
# in users.username (Aurora) and is set at profile completion (phase 6).
# ---------------------------------------------------------------------------
run "preferred_username_absent_from_schema" {
  command = plan

  variables {
    name        = "knotify-test-user-pool"
    environment = "test"
  }

  assert {
    condition = !anytrue([
      for s in aws_cognito_user_pool.this.schema : s.name == "preferred_username"
    ])
    error_message = "preferred_username must NOT appear in the schema"
  }
}

# ---------------------------------------------------------------------------
# Test 7: advanced_security_mode flows through from variable, default "AUDIT"
#
# Satisfies AC 4: user_pool_add_ons.advanced_security_mode wired to the
# variable from story 4.5; default is "AUDIT" (required by V2 PreTokenGeneration
# per AWS docs — brainstorm B2 resolution).
# ---------------------------------------------------------------------------
run "advanced_security_mode_default_is_audit" {
  command = plan

  variables {
    name        = "knotify-test-user-pool"
    environment = "test"
    # advanced_security_mode intentionally omitted — testing default
  }

  assert {
    condition     = aws_cognito_user_pool.this.user_pool_add_ons[0].advanced_security_mode == "AUDIT"
    error_message = "advanced_security_mode must default to AUDIT"
  }
}

run "advanced_security_mode_override_accepted" {
  command = plan

  variables {
    name                   = "knotify-test-user-pool"
    environment            = "test"
    advanced_security_mode = "ENFORCED"
  }

  assert {
    condition     = aws_cognito_user_pool.this.user_pool_add_ons[0].advanced_security_mode == "ENFORCED"
    error_message = "advanced_security_mode override ENFORCED must be accepted"
  }
}

# ---------------------------------------------------------------------------
# Test 8: Token validity defaults — asserted on the app client resource
#
# AC 5 (access=1h, id=1h, refresh=30d) is enforced directly on
# aws_cognito_user_pool_client.app in tests 11+ (story 4.2). The original
# 4.1-era assertions on `local.*_token_unit` and `var.*_token_validity`
# were removed when story 4.2 hardcoded the literals on the resource
# instead of consuming the inputs — keeping unused vars/locals tripped
# tflint terraform_unused_declarations and blocked the dev deploy.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Test 9: Outputs — user_pool_id, user_pool_arn, user_pool_endpoint resolve
#
# Satisfies AC 6: all three outputs must be present and correctly wired.
# user_pool_id and user_pool_arn are computed (unknown at plan time), so we
# override aws_cognito_user_pool.this to supply deterministic values and then
# assert the outputs equal those values.
# user_pool_endpoint must be the constructed issuer URL containing the region
# and user pool id.
# ---------------------------------------------------------------------------
run "outputs_user_pool_id_arn_endpoint_resolve" {
  command = plan

  variables {
    name        = "knotify-test-user-pool"
    environment = "test"
  }

  override_resource {
    target = aws_cognito_user_pool.this
    values = {
      id  = "eu-central-1_TestPoolId"
      arn = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TestPoolId"
    }
    override_during = plan
  }

  assert {
    condition     = output.user_pool_id == "eu-central-1_TestPoolId"
    error_message = "user_pool_id output must be wired to aws_cognito_user_pool.this.id"
  }

  assert {
    condition     = output.user_pool_arn == "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TestPoolId"
    error_message = "user_pool_arn output must be wired to aws_cognito_user_pool.this.arn"
  }

  assert {
    condition     = output.user_pool_endpoint == "https://cognito-idp.eu-central-1.amazonaws.com/eu-central-1_TestPoolId"
    error_message = "user_pool_endpoint must be https://cognito-idp.<region>.amazonaws.com/<user_pool_id>"
  }
}

# ---------------------------------------------------------------------------
# Story 4.3 tests
#
# Tests 14–15 cover post-confirmation trigger wiring added in story 4.3.
# All use command = plan (hermetic — no AWS credentials required).
#
# Test 14: lambda_config.post_confirmation equals the input ARN.
# Test 15: aws_lambda_permission grants cognito-idp.amazonaws.com invoke rights
#          with the User Pool ARN as source_arn.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Test 14: lambda_config.post_confirmation is wired to the input variable ARN
#
# Satisfies AC 1 (story 4.3): the lambda_config nested block on
# aws_cognito_user_pool.this sets post_confirmation to the ARN passed in via
# var.post_confirmation_lambda_arn. Wiring lives in the block on the pool
# itself — no standalone aws_cognito_user_pool_lambda_config resource exists.
# ---------------------------------------------------------------------------
run "lambda_config_post_confirmation_equals_input_arn" {
  command = plan

  variables {
    name                         = "knotify-test-user-pool"
    environment                  = "test"
    post_confirmation_lambda_arn = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-post-confirmation-dev"
  }

  assert {
    condition     = aws_cognito_user_pool.this.lambda_config[0].post_confirmation == "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-post-confirmation-dev"
    error_message = "lambda_config.post_confirmation must equal var.post_confirmation_lambda_arn"
  }
}

# ---------------------------------------------------------------------------
# Test 15: aws_lambda_permission grants cognito-idp.amazonaws.com invoke rights
#          with the User Pool ARN as source_arn
#
# Satisfies AC 2 (story 4.3): aws_lambda_permission grants the Cognito service
# principal permission to invoke the post-confirmation Lambda, scoped to the
# specific User Pool ARN (source_arn) to prevent confused-deputy escalation.
# ---------------------------------------------------------------------------
run "lambda_permission_cognito_principal_and_user_pool_source_arn" {
  command = plan

  variables {
    name                         = "knotify-test-user-pool"
    environment                  = "test"
    post_confirmation_lambda_arn = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-post-confirmation-dev"
  }

  override_resource {
    target = aws_cognito_user_pool.this
    values = {
      arn = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TestPoolId"
    }
    override_during = plan
  }

  assert {
    condition     = aws_lambda_permission.cognito_post_confirmation_invoke.principal == "cognito-idp.amazonaws.com"
    error_message = "aws_lambda_permission principal must be cognito-idp.amazonaws.com"
  }

  assert {
    condition     = aws_lambda_permission.cognito_post_confirmation_invoke.action == "lambda:InvokeFunction"
    error_message = "aws_lambda_permission action must be lambda:InvokeFunction"
  }

  assert {
    condition     = aws_lambda_permission.cognito_post_confirmation_invoke.source_arn == "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TestPoolId"
    error_message = "aws_lambda_permission source_arn must be the User Pool ARN"
  }
}

# ---------------------------------------------------------------------------
# Story 4.4 tests
#
# Tests 16–17 cover pre-token-generation trigger wiring added in story 4.4.
# All use command = plan (hermetic — no AWS credentials required).
#
# Test 16: lambda_config.pre_token_generation_config has lambda_version="V2_0"
#          and lambda_arn equals the input variable ARN.
# Test 17: aws_lambda_permission grants cognito-idp.amazonaws.com invoke rights
#          with the User Pool ARN as source_arn for the pre-token-generation Lambda.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Test 16: pre_token_generation_config has V2_0 version and correct lambda_arn
#
# Satisfies AC 4 (story 4.4): the lambda_config nested block on
# aws_cognito_user_pool.this contains a pre_token_generation_config block with
# lambda_version = "V2_0" and lambda_arn wired to the input variable ARN.
# The V1 pre_token_generation field is EXPLICITLY FORBIDDEN — this test
# asserts the V2_0 version string locks in the V2 trigger shape (brainstorm B2).
# ---------------------------------------------------------------------------
run "pre_token_generation_config_v2_version_and_lambda_arn" {
  command = plan

  variables {
    name                            = "knotify-test-user-pool"
    environment                     = "test"
    pre_token_generation_lambda_arn = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-token-generation-dev"
  }

  assert {
    condition     = aws_cognito_user_pool.this.lambda_config[0].pre_token_generation_config[0].lambda_version == "V2_0"
    error_message = "pre_token_generation_config lambda_version must be V2_0"
  }

  assert {
    condition     = aws_cognito_user_pool.this.lambda_config[0].pre_token_generation_config[0].lambda_arn == "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-token-generation-dev"
    error_message = "pre_token_generation_config lambda_arn must equal var.pre_token_generation_lambda_arn"
  }
}

# ---------------------------------------------------------------------------
# Test 17: aws_lambda_permission for pre-token-generation grants correct rights
#
# Satisfies AC 4 (story 4.4): aws_lambda_permission grants the Cognito service
# principal permission to invoke the pre-token-generation Lambda, scoped to the
# specific User Pool ARN (source_arn) to prevent confused-deputy escalation.
# ---------------------------------------------------------------------------
run "lambda_permission_pre_token_generation_cognito_principal_and_user_pool_arn" {
  command = plan

  variables {
    name                            = "knotify-test-user-pool"
    environment                     = "test"
    pre_token_generation_lambda_arn = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-token-generation-dev"
  }

  override_resource {
    target = aws_cognito_user_pool.this
    values = {
      arn = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TestPoolId"
    }
    override_during = plan
  }

  assert {
    condition     = aws_lambda_permission.cognito_pre_token_generation_invoke.principal == "cognito-idp.amazonaws.com"
    error_message = "pre-token-generation aws_lambda_permission principal must be cognito-idp.amazonaws.com"
  }

  assert {
    condition     = aws_lambda_permission.cognito_pre_token_generation_invoke.action == "lambda:InvokeFunction"
    error_message = "pre-token-generation aws_lambda_permission action must be lambda:InvokeFunction"
  }

  assert {
    condition     = aws_lambda_permission.cognito_pre_token_generation_invoke.source_arn == "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TestPoolId"
    error_message = "pre-token-generation aws_lambda_permission source_arn must be the User Pool ARN"
  }
}

# ---------------------------------------------------------------------------
# Story 4.2 tests
#
# Tests 10–13 cover the two app client resources added in story 4.2.
# All use command = plan (hermetic — no AWS credentials required).
#
# Tests 10–11: dev environment — both clients created, correct auth flows,
#              outputs populated.
# Tests 12–13: prod environment — only prod client created (count=0 for
#              integration-test), integration_test_app_client_id == "".
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Test 10: dev env — production app client has SRP-only auth flows
#
# Satisfies AC 1: generate_secret=false, explicit_auth_flows contains
# ALLOW_USER_SRP_AUTH and ALLOW_REFRESH_TOKEN_AUTH, no ADMIN_USER_PASSWORD_AUTH,
# prevent_user_existence_errors="ENABLED".
# Also covers token validity and units (AC 2).
# ---------------------------------------------------------------------------
run "dev_prod_app_client_srp_only_flows_and_token_validity" {
  command = plan

  variables {
    name        = "knotify-dev-user-pool"
    environment = "dev"
  }

  # generate_secret must be false (public client)
  assert {
    condition     = aws_cognito_user_pool_client.app.generate_secret == false
    error_message = "production app client generate_secret must be false"
  }

  # SRP auth flow present
  assert {
    condition     = contains(aws_cognito_user_pool_client.app.explicit_auth_flows, "ALLOW_USER_SRP_AUTH")
    error_message = "production app client must include ALLOW_USER_SRP_AUTH"
  }

  # Refresh token flow present
  assert {
    condition     = contains(aws_cognito_user_pool_client.app.explicit_auth_flows, "ALLOW_REFRESH_TOKEN_AUTH")
    error_message = "production app client must include ALLOW_REFRESH_TOKEN_AUTH"
  }

  # ADMIN_USER_PASSWORD_AUTH must NOT be present on production client
  assert {
    condition     = !contains(aws_cognito_user_pool_client.app.explicit_auth_flows, "ALLOW_ADMIN_USER_PASSWORD_AUTH")
    error_message = "production app client must NOT include ALLOW_ADMIN_USER_PASSWORD_AUTH"
  }

  # USER_PASSWORD_AUTH must NOT be present on production client
  assert {
    condition     = !contains(aws_cognito_user_pool_client.app.explicit_auth_flows, "ALLOW_USER_PASSWORD_AUTH")
    error_message = "production app client must NOT include ALLOW_USER_PASSWORD_AUTH"
  }

  # prevent_user_existence_errors must be ENABLED
  assert {
    condition     = aws_cognito_user_pool_client.app.prevent_user_existence_errors == "ENABLED"
    error_message = "production app client prevent_user_existence_errors must be ENABLED"
  }

  # refresh_token_validity must be 30
  assert {
    condition     = aws_cognito_user_pool_client.app.refresh_token_validity == 30
    error_message = "production app client refresh_token_validity must be 30"
  }

  # access_token_validity must be 60
  assert {
    condition     = aws_cognito_user_pool_client.app.access_token_validity == 60
    error_message = "production app client access_token_validity must be 60"
  }

  # id_token_validity must be 60
  assert {
    condition     = aws_cognito_user_pool_client.app.id_token_validity == 60
    error_message = "production app client id_token_validity must be 60"
  }

  # token_validity_units: access_token=minutes
  assert {
    condition     = aws_cognito_user_pool_client.app.token_validity_units[0].access_token == "minutes"
    error_message = "production app client access_token unit must be minutes"
  }

  # token_validity_units: id_token=minutes
  assert {
    condition     = aws_cognito_user_pool_client.app.token_validity_units[0].id_token == "minutes"
    error_message = "production app client id_token unit must be minutes"
  }

  # token_validity_units: refresh_token=days
  assert {
    condition     = aws_cognito_user_pool_client.app.token_validity_units[0].refresh_token == "days"
    error_message = "production app client refresh_token unit must be days"
  }
}

# ---------------------------------------------------------------------------
# Test 11: dev env — integration-test app client created with correct flows
#          and outputs are correctly populated
#
# Satisfies AC 3: second client exists when environment == "dev",
# has ALLOW_ADMIN_USER_PASSWORD_AUTH, no SRP, generate_secret=false.
# Satisfies AC 4: count = 1 in dev.
# Satisfies AC 5: app_client_id non-empty, integration_test_app_client_id non-empty.
# ---------------------------------------------------------------------------
run "dev_integration_test_client_exists_with_admin_password_auth" {
  command = plan

  variables {
    name        = "knotify-dev-user-pool"
    environment = "dev"
  }

  override_resource {
    target = aws_cognito_user_pool_client.app
    values = {
      id = "dev-app-client-id"
    }
    override_during = plan
  }

  override_resource {
    target = aws_cognito_user_pool_client.integration_test[0]
    values = {
      id = "dev-integration-test-client-id"
    }
    override_during = plan
  }

  # Count must be 1 in dev
  assert {
    condition     = length(aws_cognito_user_pool_client.integration_test) == 1
    error_message = "integration_test client must be created (count=1) in dev environment"
  }

  # generate_secret must be false
  assert {
    condition     = aws_cognito_user_pool_client.integration_test[0].generate_secret == false
    error_message = "integration_test client generate_secret must be false"
  }

  # ADMIN_USER_PASSWORD_AUTH must be present
  assert {
    condition     = contains(aws_cognito_user_pool_client.integration_test[0].explicit_auth_flows, "ALLOW_ADMIN_USER_PASSWORD_AUTH")
    error_message = "integration_test client must include ALLOW_ADMIN_USER_PASSWORD_AUTH"
  }

  # ALLOW_REFRESH_TOKEN_AUTH must be present
  assert {
    condition     = contains(aws_cognito_user_pool_client.integration_test[0].explicit_auth_flows, "ALLOW_REFRESH_TOKEN_AUTH")
    error_message = "integration_test client must include ALLOW_REFRESH_TOKEN_AUTH"
  }

  # SRP must NOT be present on integration-test client
  assert {
    condition     = !contains(aws_cognito_user_pool_client.integration_test[0].explicit_auth_flows, "ALLOW_USER_SRP_AUTH")
    error_message = "integration_test client must NOT include ALLOW_USER_SRP_AUTH"
  }

  # app_client_id output must be non-empty (references prod client)
  assert {
    condition     = output.app_client_id != ""
    error_message = "app_client_id output must be non-empty in dev"
  }

  # integration_test_app_client_id output must be non-empty in dev
  assert {
    condition     = output.integration_test_app_client_id != ""
    error_message = "integration_test_app_client_id output must be non-empty in dev"
  }
}

# ---------------------------------------------------------------------------
# Test 12: prod env — integration-test client NOT created (count=0)
#          and integration_test_app_client_id output is empty string
#
# Satisfies AC 4: count = 0 in prod.
# Satisfies AC 5: integration_test_app_client_id == "" in prod.
# ---------------------------------------------------------------------------
run "prod_integration_test_client_absent_output_empty" {
  command = plan

  variables {
    name        = "knotify-prod-user-pool"
    environment = "prod"
  }

  override_resource {
    target = aws_cognito_user_pool_client.app
    values = {
      id = "prod-app-client-id"
    }
    override_during = plan
  }

  # integration_test resource must not exist in prod
  assert {
    condition     = length(aws_cognito_user_pool_client.integration_test) == 0
    error_message = "integration_test client must NOT be created (count=0) in prod environment"
  }

  # app_client_id output must be non-empty in prod
  assert {
    condition     = output.app_client_id != ""
    error_message = "app_client_id output must be non-empty in prod"
  }

  # integration_test_app_client_id output must be empty string in prod
  assert {
    condition     = output.integration_test_app_client_id == ""
    error_message = "integration_test_app_client_id output must be empty string in prod"
  }
}

# ---------------------------------------------------------------------------
# Story 16.F1.2 � Google identity provider, domain and OAuth app client
# ---------------------------------------------------------------------------
run "google_disabled_creates_nothing" {
  command = plan

  variables {
    name        = "knotify-prod-user-pool"
    environment = "prod"
  }

  assert {
    condition     = length(aws_cognito_identity_provider.google) == 0 && length(aws_cognito_user_pool_domain.this) == 0 && length(data.aws_secretsmanager_secret_version.google_oauth) == 0
    error_message = "domain, identity provider and secret read must be absent when enable_google_idp is false"
  }

  assert {
    condition     = output.cognito_domain == ""
    error_message = "cognito_domain output must be empty when enable_google_idp is false"
  }
}

run "google_enabled_identity_provider_maps_only_email_and_sub" {
  command = plan

  variables {
    name              = "knotify-dev-user-pool"
    environment       = "dev"
    enable_google_idp = true
  }

  assert {
    condition     = aws_cognito_identity_provider.google[0].provider_name == "Google" && aws_cognito_identity_provider.google[0].provider_type == "Google"
    error_message = "identity provider must be named and typed Google"
  }

  assert {
    condition     = aws_cognito_identity_provider.google[0].provider_details["authorize_scopes"] == "openid email profile"
    error_message = "Google scopes must be exactly 'openid email profile'"
  }

  assert {
    condition     = aws_cognito_identity_provider.google[0].provider_details["client_id"] == "fixture-client-id"
    error_message = "client id must come from the Secrets Manager secret"
  }

  assert {
    condition     = aws_cognito_identity_provider.google[0].attribute_mapping == tomap({ email = "email", email_verified = "email_verified", username = "sub" })
    error_message = "attribute mapping must be exactly email, email_verified and username=sub (never names, gender, birthdate or picture)"
  }

  assert {
    condition     = data.aws_secretsmanager_secret_version.google_oauth[0].secret_id == "knotify/dev/google-oauth"
    error_message = "secret id must be knotify/<env>/google-oauth"
  }
}

run "google_enabled_domain_prefix_and_output" {
  command = plan

  variables {
    name              = "knotify-dev-user-pool"
    environment       = "dev"
    enable_google_idp = true
  }

  assert {
    condition     = aws_cognito_user_pool_domain.this[0].domain == "knotify-dev"
    error_message = "default domain prefix must be knotify-<env>"
  }

  assert {
    condition     = output.cognito_domain == "knotify-dev.auth.eu-central-1.amazoncognito.com"
    error_message = "cognito_domain output must be the full hosted domain without scheme"
  }
}

run "google_enabled_domain_prefix_is_overridable" {
  command = plan

  variables {
    name                  = "knotify-dev-user-pool"
    environment           = "dev"
    enable_google_idp     = true
    cognito_domain_prefix = "knotify-dev-2"
  }

  assert {
    condition     = aws_cognito_user_pool_domain.this[0].domain == "knotify-dev-2"
    error_message = "cognito_domain_prefix variable must override the default prefix"
  }
}

run "google_enabled_app_client_oauth_settings" {
  command = plan

  variables {
    name              = "knotify-dev-user-pool"
    environment       = "dev"
    enable_google_idp = true
  }

  assert {
    condition     = toset(aws_cognito_user_pool_client.app.supported_identity_providers) == toset(["COGNITO", "Google"])
    error_message = "app client must support COGNITO and Google"
  }

  assert {
    condition     = aws_cognito_user_pool_client.app.allowed_oauth_flows_user_pool_client == true && toset(aws_cognito_user_pool_client.app.allowed_oauth_flows) == toset(["code"])
    error_message = "app client must use the authorization-code flow only"
  }

  assert {
    condition     = toset(aws_cognito_user_pool_client.app.allowed_oauth_scopes) == toset(["openid", "email", "profile", "aws.cognito.signin.user.admin"])
    error_message = "app client scopes must be openid email profile aws.cognito.signin.user.admin"
  }

  assert {
    condition     = toset(aws_cognito_user_pool_client.app.callback_urls) == toset(["knotify://callback/"]) && toset(aws_cognito_user_pool_client.app.logout_urls) == toset(["knotify://signout/"])
    error_message = "callback and logout URLs must be the knotify:// deep links"
  }

  assert {
    condition     = aws_cognito_user_pool_client.app.generate_secret == false
    error_message = "app client must stay a public client (no secret)"
  }

  assert {
    condition     = toset(aws_cognito_user_pool_client.app.explicit_auth_flows) == toset(["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"])
    error_message = "existing SRP login flows must be unchanged"
  }
}

# ---------------------------------------------------------------------------
# Phase 16 F1.3: pre_sign_up trigger
# ---------------------------------------------------------------------------
run "lambda_config_has_pre_sign_up_and_keeps_the_existing_triggers" {
  command = plan

  variables {
    name                            = "knotify-test-user-pool"
    environment                     = "test"
    post_confirmation_lambda_arn    = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-post-confirmation-dev"
    pre_token_generation_lambda_arn = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-token-generation-dev"
    pre_sign_up_lambda_arn          = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-sign-up-dev"
  }

  assert {
    condition     = aws_cognito_user_pool.this.lambda_config[0].pre_sign_up == "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-sign-up-dev"
    error_message = "lambda_config.pre_sign_up must equal var.pre_sign_up_lambda_arn"
  }
  assert {
    condition     = aws_cognito_user_pool.this.lambda_config[0].post_confirmation == "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-post-confirmation-dev"
    error_message = "post_confirmation trigger must stay wired"
  }
  assert {
    condition     = aws_cognito_user_pool.this.lambda_config[0].pre_token_generation_config[0].lambda_arn == "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-token-generation-dev" && aws_cognito_user_pool.this.lambda_config[0].pre_token_generation_config[0].lambda_version == "V2_0"
    error_message = "pre_token_generation V2_0 trigger must stay wired"
  }
}

run "lambda_permission_pre_sign_up_cognito_principal_and_pool_source_arn" {
  command = plan

  variables {
    name                   = "knotify-test-user-pool"
    environment            = "test"
    pre_sign_up_lambda_arn = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-sign-up-dev"
  }

  override_resource {
    target          = aws_cognito_user_pool.this
    override_during = plan
    values = {
      arn = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TestPoolId"
    }
  }

  assert {
    condition     = aws_lambda_permission.cognito_pre_sign_up_invoke.principal == "cognito-idp.amazonaws.com"
    error_message = "principal must be cognito-idp.amazonaws.com"
  }
  assert {
    condition     = aws_lambda_permission.cognito_pre_sign_up_invoke.action == "lambda:InvokeFunction"
    error_message = "action must be lambda:InvokeFunction"
  }
  assert {
    condition     = aws_lambda_permission.cognito_pre_sign_up_invoke.function_name == "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-pre-sign-up-dev"
    error_message = "permission must target the pre-sign-up Lambda"
  }
  assert {
    condition     = aws_lambda_permission.cognito_pre_sign_up_invoke.source_arn == "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TestPoolId"
    error_message = "source_arn must be scoped to the user pool"
  }
}
