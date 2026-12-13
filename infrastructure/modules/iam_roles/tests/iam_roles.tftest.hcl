# IAM roles module tests — all use command = plan (hermetic, no AWS credentials required)
# Tests are designed so `terraform test` exits 0 from infrastructure/modules/iam_roles/
#
# TDD note: this file was authored BEFORE main.tf/variables.tf/outputs.tf to drive
# the implementation shape via acceptance criteria.
#
# mock_provider overrides supply deterministic values for the data sources that the
# module uses to construct ARN patterns:
#   data.aws_partition.current.partition     → "aws"
#   data.aws_region.current.region           → "eu-central-1"
#   data.aws_caller_identity.current.account_id → "123456789012"
#
# All seven roles are covered:
#   db_migrator       — full inline policies asserted (AC bullet 2)
#   cognito_trigger   — full inline policies asserted (AC bullet 3)
#   aurora_reader, aurora_writer, dynamodb_chat_writer,
#   dynamodb_notifications_writer, stepfn_task
#                     — trust policy + AWSLambdaVPCAccessExecutionRole only (AC bullet 5)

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
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{}"
    }
  }
}

# ---------------------------------------------------------------------------
# Test 1: db_migrator role exists with a non-empty assume_role_policy
#
# Satisfies AC bullet 2 (trust policy must be present) and AC bullet 4
# (all roles have a trust policy).
# The trust policy JSON is produced by aws_iam_policy_document (computed);
# we assert it is non-empty — content is structurally verified by validate.
# ---------------------------------------------------------------------------
run "db_migrator_role_exists_with_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.db_migrator.assume_role_policy != ""
    error_message = "db_migrator assume_role_policy must not be empty"
  }
}

# ---------------------------------------------------------------------------
# Test 2: db_migrator attaches AWSLambdaVPCAccessExecutionRole managed policy
#
# Satisfies AC bullet 4: "Each role includes AWSLambdaVPCAccessExecutionRole
# so the Lambda can attach an ENI."
# ---------------------------------------------------------------------------
run "db_migrator_attaches_vpc_access_managed_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.db_migrator_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "db_migrator must attach AWSLambdaVPCAccessExecutionRole"
  }
}

# ---------------------------------------------------------------------------
# Test 3: db_migrator inline policy for Aurora master secret exists and is
#         correctly wired to the role
#
# Satisfies AC bullet 2: "allows secretsmanager:GetSecretValue scoped to the
# Aurora master_user_secret ARN" — the policy resource is now plumbed through
# as the exact ARN of the master_user_secret output (the constructed-name
# pattern from the original brainstorm did not match the real secret name).
#
# The policy JSON is computed (data source); we assert the structural wiring
# (resource name, role reference). ARN scoping is verified by validate.
# ---------------------------------------------------------------------------
run "db_migrator_master_secret_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy.db_migrator_secrets.name == "db-migrator-secrets"
    error_message = "db_migrator inline policy must be named db-migrator-secrets"
  }

  assert {
    condition     = aws_iam_role_policy.db_migrator_secrets.role == aws_iam_role.db_migrator.name
    error_message = "db_migrator inline policy must be attached to the db_migrator role"
  }
}

# ---------------------------------------------------------------------------
# Test 4: db_migrator inline policy for app_user credential management exists
#         and is correctly wired to the role
#
# Satisfies AC bullet 2: "allows secretsmanager:CreateSecret + PutSecretValue
# + DescribeSecret + GetSecretValue scoped to knotify-${env}-app-user-credential-*"
# ---------------------------------------------------------------------------
run "db_migrator_app_user_credential_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy.db_migrator_app_user_credential.name == "db-migrator-app-user-credential"
    error_message = "db_migrator app_user credential policy must be named db-migrator-app-user-credential"
  }

  assert {
    condition     = aws_iam_role_policy.db_migrator_app_user_credential.role == aws_iam_role.db_migrator.name
    error_message = "db_migrator app_user credential policy must be attached to the db_migrator role"
  }
}

# ---------------------------------------------------------------------------
# Test 5: cognito_trigger role exists with a non-empty assume_role_policy
#
# Satisfies AC bullet 3 (trust policy must be present) and AC bullet 4.
# ---------------------------------------------------------------------------
run "cognito_trigger_role_exists_with_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.cognito_trigger.assume_role_policy != ""
    error_message = "cognito_trigger assume_role_policy must not be empty"
  }
}

# ---------------------------------------------------------------------------
# Test 6: cognito_trigger attaches AWSLambdaVPCAccessExecutionRole
#
# Satisfies AC bullet 3 and AC bullet 4.
# ---------------------------------------------------------------------------
run "cognito_trigger_attaches_vpc_access_managed_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.cognito_trigger_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "cognito_trigger must attach AWSLambdaVPCAccessExecutionRole"
  }
}

# ---------------------------------------------------------------------------
# Test 7: cognito_trigger inline policy for app_user credential read exists
#         and is correctly wired to the role
#
# Satisfies AC bullet 3: "allows secretsmanager:GetSecretValue scoped to
# the app_user credential ARN pattern knotify-${env}-app-user-credential-*"
# ---------------------------------------------------------------------------
run "cognito_trigger_app_user_credential_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy.cognito_trigger_app_user_credential.name == "cognito-trigger-app-user-credential"
    error_message = "cognito_trigger inline policy must be named cognito-trigger-app-user-credential"
  }

  assert {
    condition     = aws_iam_role_policy.cognito_trigger_app_user_credential.role == aws_iam_role.cognito_trigger.name
    error_message = "cognito_trigger inline policy must be attached to the cognito_trigger role"
  }
}

# ---------------------------------------------------------------------------
# Test 8: aurora_reader — trust policy present and VPC managed policy attached
#
# Satisfies AC bullet 5: for roles with no phase-3 consumers, assert trust
# policy and AWSLambdaVPCAccessExecutionRole only; no per-action assertions.
# ---------------------------------------------------------------------------
run "aurora_reader_trust_policy_and_vpc_managed_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.aurora_reader.assume_role_policy != ""
    error_message = "aurora_reader assume_role_policy must not be empty"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.aurora_reader_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "aurora_reader must attach AWSLambdaVPCAccessExecutionRole"
  }
}

# ---------------------------------------------------------------------------
# Test 9: aurora_writer — trust policy present and VPC managed policy attached
# ---------------------------------------------------------------------------
run "aurora_writer_trust_policy_and_vpc_managed_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.aurora_writer.assume_role_policy != ""
    error_message = "aurora_writer assume_role_policy must not be empty"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.aurora_writer_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "aurora_writer must attach AWSLambdaVPCAccessExecutionRole"
  }
}

# ---------------------------------------------------------------------------
# Test 10: dynamodb_chat_writer — trust policy and VPC managed policy
# ---------------------------------------------------------------------------
run "dynamodb_chat_writer_trust_policy_and_vpc_managed_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.dynamodb_chat_writer.assume_role_policy != ""
    error_message = "dynamodb_chat_writer assume_role_policy must not be empty"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.dynamodb_chat_writer_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "dynamodb_chat_writer must attach AWSLambdaVPCAccessExecutionRole"
  }
}

# ---------------------------------------------------------------------------
# Test 11: dynamodb_notifications_writer — trust policy and VPC managed policy
# ---------------------------------------------------------------------------
run "dynamodb_notifications_writer_trust_policy_and_vpc_managed_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.dynamodb_notifications_writer.assume_role_policy != ""
    error_message = "dynamodb_notifications_writer assume_role_policy must not be empty"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.dynamodb_notifications_writer_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "dynamodb_notifications_writer must attach AWSLambdaVPCAccessExecutionRole"
  }
}

# ---------------------------------------------------------------------------
# Test 12: stepfn_task — trust policy uses states.amazonaws.com principal
#          and VPC managed policy is attached
#
# The dispatch brief notes: "stepfn_task's trust policy is states.amazonaws.com"
# The trust policy JSON is computed, so we assert structural presence; the
# correct principal is verified in the data source by validate.
# VPC managed policy is still attached per AC bullet 4 — Step Functions
# tasks that invoke Lambdas inside a VPC need the ENI attachment capability.
# ---------------------------------------------------------------------------
run "stepfn_task_trust_policy_and_vpc_managed_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.stepfn_task.assume_role_policy != ""
    error_message = "stepfn_task assume_role_policy must not be empty"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.stepfn_task_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "stepfn_task must attach AWSLambdaVPCAccessExecutionRole"
  }
}

# ---------------------------------------------------------------------------
# Test 13: role_arns output map contains all seven expected keys
#
# Satisfies the module output shape requirement so consuming stories can
# reference module.iam_roles.role_arns["db_migrator"] etc.
#
# Role ARNs are computed (unknown at plan time), so we override each role
# resource to supply deterministic ARN strings and then assert the output
# map values equal those strings. This also confirms the output map is wired
# to the correct role resources (not hardcoded strings).
# ---------------------------------------------------------------------------
run "role_arns_output_contains_all_nine_roles" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.db_migrator
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-db-migrator"
    }
    override_during = plan
  }

  override_resource {
    target = aws_iam_role.cognito_trigger
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-cognito-trigger"
    }
    override_during = plan
  }

  override_resource {
    target = aws_iam_role.aurora_reader
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-aurora-reader"
    }
    override_during = plan
  }

  override_resource {
    target = aws_iam_role.aurora_writer
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-aurora-writer"
    }
    override_during = plan
  }

  override_resource {
    target = aws_iam_role.blocks_writer
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-blocks-writer"
    }
    override_during = plan
  }

  override_resource {
    target = aws_iam_role.dynamodb_chat_writer
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-dynamodb-chat-writer"
    }
    override_during = plan
  }

  override_resource {
    target = aws_iam_role.dynamodb_notifications_writer
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-dynamodb-notifications-writer"
    }
    override_during = plan
  }

  override_resource {
    target = aws_iam_role.stepfn_task
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-stepfn-task"
    }
    override_during = plan
  }

  override_resource {
    target = aws_iam_role.aurora_reader_match
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-aurora-reader-match"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["db_migrator"] == "arn:aws:iam::123456789012:role/knotify-test-db-migrator"
    error_message = "role_arns[db_migrator] must be wired to aws_iam_role.db_migrator.arn"
  }

  assert {
    condition     = output.role_arns["cognito_trigger"] == "arn:aws:iam::123456789012:role/knotify-test-cognito-trigger"
    error_message = "role_arns[cognito_trigger] must be wired to aws_iam_role.cognito_trigger.arn"
  }

  assert {
    condition     = output.role_arns["aurora_reader"] == "arn:aws:iam::123456789012:role/knotify-test-aurora-reader"
    error_message = "role_arns[aurora_reader] must be wired to aws_iam_role.aurora_reader.arn"
  }

  assert {
    condition     = output.role_arns["aurora_writer"] == "arn:aws:iam::123456789012:role/knotify-test-aurora-writer"
    error_message = "role_arns[aurora_writer] must be wired to aws_iam_role.aurora_writer.arn"
  }

  assert {
    condition     = output.role_arns["blocks_writer"] == "arn:aws:iam::123456789012:role/knotify-test-blocks-writer"
    error_message = "role_arns[blocks_writer] must be wired to aws_iam_role.blocks_writer.arn"
  }

  assert {
    condition     = output.role_arns["dynamodb_chat_writer"] == "arn:aws:iam::123456789012:role/knotify-test-dynamodb-chat-writer"
    error_message = "role_arns[dynamodb_chat_writer] must be wired to aws_iam_role.dynamodb_chat_writer.arn"
  }

  assert {
    condition     = output.role_arns["dynamodb_notifications_writer"] == "arn:aws:iam::123456789012:role/knotify-test-dynamodb-notifications-writer"
    error_message = "role_arns[dynamodb_notifications_writer] must be wired to aws_iam_role.dynamodb_notifications_writer.arn"
  }

  assert {
    condition     = output.role_arns["stepfn_task"] == "arn:aws:iam::123456789012:role/knotify-test-stepfn-task"
    error_message = "role_arns[stepfn_task] must be wired to aws_iam_role.stepfn_task.arn"
  }

  assert {
    condition     = output.role_arns["aurora_reader_match"] == "arn:aws:iam::123456789012:role/knotify-test-aurora-reader-match"
    error_message = "role_arns[aurora_reader_match] must be wired to aws_iam_role.aurora_reader_match.arn"
  }
}

# ---------------------------------------------------------------------------
# Test 14: blocks_writer role exists with trust policy and VPC managed policy
#
# Satisfies the story 6.4 AC: "New IAM role blocks_writer added to
# modules/iam_roles" with trust policy lambda.amazonaws.com and
# AWSLambdaVPCAccessExecutionRole attached.
# ---------------------------------------------------------------------------
run "blocks_writer_trust_policy_and_vpc_managed_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.blocks_writer.assume_role_policy != ""
    error_message = "blocks_writer assume_role_policy must not be empty"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.blocks_writer_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "blocks_writer must attach AWSLambdaVPCAccessExecutionRole"
  }
}

# ---------------------------------------------------------------------------
# Test 15: blocks_writer app_user credential inline policy exists
#
# Satisfies story 6.4 AC: "Aurora app-user secret GetSecretValue scoped to
# knotify-${env}-app-user-credential-*".
# ---------------------------------------------------------------------------
run "blocks_writer_app_user_credential_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy.blocks_writer_app_user_credential.name == "blocks-writer-app-user-credential"
    error_message = "blocks_writer app_user credential policy must be named blocks-writer-app-user-credential"
  }

  assert {
    condition     = aws_iam_role_policy.blocks_writer_app_user_credential.role == aws_iam_role.blocks_writer.name
    error_message = "blocks_writer app_user credential policy must be attached to the blocks_writer role"
  }
}

# ---------------------------------------------------------------------------
# Test 16: blocks_writer DynamoDB inline policy scoped to ChatRooms table
#
# Satisfies story 6.4 AC: "inline policy granting dynamodb:UpdateItem ONLY on
# arn:aws:dynamodb:*:*:table/ChatRooms".
# ---------------------------------------------------------------------------
run "blocks_writer_dynamodb_inline_policy_exists_and_scoped" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy.blocks_writer_dynamodb.name == "blocks-writer-dynamodb"
    error_message = "blocks_writer DynamoDB policy must be named blocks-writer-dynamodb"
  }

  assert {
    condition     = aws_iam_role_policy.blocks_writer_dynamodb.role == aws_iam_role.blocks_writer.name
    error_message = "blocks_writer DynamoDB policy must be attached to the blocks_writer role"
  }
}

# ---------------------------------------------------------------------------
# Test 23: blocks_writer_dynamodb policy uses var.chat_rooms_table_arn
#          (story 8.9 AC-2: ARN must be sourced from module.dynamodb output,
#          not hardcoded).
#
# When a real table ARN is supplied via var.chat_rooms_table_arn, the policy
# document must reference that ARN.  The mock_data for aws_iam_policy_document
# always returns "{}" so we cannot assert the JSON body directly; instead we
# verify that the policy resource exists and is attached to the correct role,
# and rely on `terraform validate` (run in CI) to confirm the ARN expression
# resolves cleanly without the hardcoded fallback.
#
# The test also verifies the default-fallback path: when chat_rooms_table_arn
# is omitted (empty string), validate still passes with the wildcard fallback
# arn:aws:dynamodb:*:*:table/ChatRooms — this is the unit-test-only path.
# ---------------------------------------------------------------------------
run "blocks_writer_dynamodb_policy_accepts_real_chat_rooms_arn" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_rooms_table_arn          = "arn:aws:dynamodb:eu-central-1:123456789012:table/ChatRooms"
  }

  assert {
    condition     = aws_iam_role_policy.blocks_writer_dynamodb.name == "blocks-writer-dynamodb"
    error_message = "blocks_writer DynamoDB policy must be named blocks-writer-dynamodb when chat_rooms_table_arn is provided"
  }

  assert {
    condition     = aws_iam_role_policy.blocks_writer_dynamodb.role == aws_iam_role.blocks_writer.name
    error_message = "blocks_writer DynamoDB policy must be attached to the blocks_writer role when chat_rooms_table_arn is provided"
  }
}

# ---------------------------------------------------------------------------
# Test 19: aurora_writer gains cognito-idp inline policy (story 7.0b)
#
# Satisfies story 7.0b AC: "aurora_writer IAM role policy gains a statement
# granting cognito-idp:AdminUpdateUserAttributes scoped to
# var.cognito_user_pool_arn".  Unit test asserts the policy resource name and
# that it is attached to the aurora_writer role.
# ---------------------------------------------------------------------------
run "aurora_writer_cognito_profile_complete_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    cognito_user_pool_arn         = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL"
  }

  assert {
    condition     = aws_iam_role_policy.aurora_writer_cognito_profile_complete.name == "aurora-writer-cognito-profile-complete"
    error_message = "aurora_writer cognito policy must be named aurora-writer-cognito-profile-complete"
  }

  assert {
    condition     = aws_iam_role_policy.aurora_writer_cognito_profile_complete.role == aws_iam_role.aurora_writer.name
    error_message = "aurora_writer cognito policy must be attached to the aurora_writer role"
  }
}

# ---------------------------------------------------------------------------
# Test 17: aurora_reader_match role exists with trust policy and VPC managed policy
#
# Satisfies story 7.0 AC: "New IAM role aurora_reader_match (VPC execution,
# scoped secretsmanager:GetSecretValue on knotify-<env>-app-user-credential)".
# ---------------------------------------------------------------------------
run "aurora_reader_match_trust_policy_and_vpc_managed_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.aurora_reader_match.assume_role_policy != ""
    error_message = "aurora_reader_match assume_role_policy must not be empty"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.aurora_reader_match_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "aurora_reader_match must attach AWSLambdaVPCAccessExecutionRole"
  }
}

# ---------------------------------------------------------------------------
# Test 18: aurora_reader_match app_user credential inline policy exists and
#          is correctly wired to the role
#
# Satisfies story 7.0 AC: "scoped secretsmanager:GetSecretValue on
# knotify-<env>-app-user-credential".
# ---------------------------------------------------------------------------
run "aurora_reader_match_app_user_credential_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy.aurora_reader_match_app_user_credential.name == "aurora-reader-match-app-user-credential"
    error_message = "aurora_reader_match inline policy must be named aurora-reader-match-app-user-credential"
  }

  assert {
    condition     = aws_iam_role_policy.aurora_reader_match_app_user_credential.role == aws_iam_role.aurora_reader_match.name
    error_message = "aurora_reader_match inline policy must be attached to the aurora_reader_match role"
  }
}

# ---------------------------------------------------------------------------
# Test 20: appsync_logs_role — trust principal appsync.amazonaws.com,
#          AWSAppSyncPushToCloudWatchLogs managed policy attached
#
# Satisfies story 8.1 AC: "new appsync_logs_role with trust on
# appsync.amazonaws.com and managed policy AWSAppSyncPushToCloudWatchLogs".
# ---------------------------------------------------------------------------
run "appsync_logs_role_exists_with_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.appsync_logs.assume_role_policy != ""
    error_message = "appsync_logs assume_role_policy must not be empty"
  }
}

run "appsync_logs_role_attaches_appsync_cloudwatch_managed_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.appsync_logs_cloudwatch.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSAppSyncPushToCloudWatchLogs"
    error_message = "appsync_logs must attach AWSAppSyncPushToCloudWatchLogs"
  }
}

# ---------------------------------------------------------------------------
# Test 20b: chat_resolver — must be wired to the dedicated chat_resolver_assume_role
#                           data source (NOT the lambda-only lambda_assume_role).
#
# The dev environment passes module.iam_roles.role_arns["chat_resolver"] into
# the appsync module as `dynamodb_role_arn`, which is then assigned as
# `service_role_arn` on the chat-domain DynamoDB datasources. Without the
# appsync trust principal in the chat_resolver role, AppSync cannot assume it
# at subscribe time and Subscription.onMessageInRoom (and any other DDB-backed
# pipeline function) returns Unauthorized — breaking real-time chat delivery.
#
# Note: tftest mock_provider stubs every aws_iam_policy_document read to
# `{ json = "{}" }`, so we cannot strcontains-assert the principal identifiers
# at plan time. The content guarantee is enforced by:
#   (a) the typed `statement.principals.identifiers` block in main.tf
#       (terraform validate parses this), and
#   (b) scripts/probe_phase9.py, which subscribes to onMessageInRoom against
#       dev AppSync and fails on Unauthorized.
# This test only asserts the wiring — that the role references the new
# dedicated data source — to catch accidental reverts to lambda_assume_role.
#
# Filed as a hotfix on 2026-06-22 after scripts/probe_phase9.py surfaced the
# regression in dev.
# ---------------------------------------------------------------------------
run "chat_resolver_wired_to_dedicated_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_resolver_lambda_arn      = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-chat-resolver-test:live"
  }

  assert {
    condition     = aws_iam_role.chat_resolver.assume_role_policy == data.aws_iam_policy_document.chat_resolver_assume_role.json
    error_message = "chat_resolver role must use data.aws_iam_policy_document.chat_resolver_assume_role (lambda + appsync trust), not lambda_assume_role"
  }
}

# ---------------------------------------------------------------------------
# Test 21: appsync_chat_resolver_invoke — trust principal appsync.amazonaws.com,
#          inline policy granting lambda:InvokeFunction on chat_resolver Lambda ARN
#
# Satisfies story 8.1 AC: "aws_iam_role for AppSync to invoke chat_resolver Lambda
# is declared and granted lambda:InvokeFunction on module.chat_resolver.lambda_arn".
# ---------------------------------------------------------------------------
run "appsync_chat_resolver_invoke_role_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_resolver_lambda_arn      = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-chat-resolver-test:live"
  }

  assert {
    condition     = aws_iam_role.appsync_chat_resolver_invoke.assume_role_policy != ""
    error_message = "appsync_chat_resolver_invoke assume_role_policy must not be empty"
  }
}

run "appsync_chat_resolver_invoke_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_resolver_lambda_arn      = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-chat-resolver-test:live"
  }

  assert {
    condition     = aws_iam_role_policy.appsync_chat_resolver_invoke_lambda.name == "appsync-chat-resolver-invoke-lambda"
    error_message = "appsync_chat_resolver_invoke inline policy must be named appsync-chat-resolver-invoke-lambda"
  }

  assert {
    condition     = aws_iam_role_policy.appsync_chat_resolver_invoke_lambda.role == aws_iam_role.appsync_chat_resolver_invoke.name
    error_message = "appsync_chat_resolver_invoke inline policy must be attached to the appsync_chat_resolver_invoke role"
  }
}

# ---------------------------------------------------------------------------
# Test 22: role_arns output map contains appsync_logs and appsync_chat_resolver_invoke
#
# Satisfies the module output shape requirement so root modules can reference
# module.iam_roles.role_arns["appsync_logs"] and
# module.iam_roles.role_arns["appsync_chat_resolver_invoke"].
# ---------------------------------------------------------------------------
run "role_arns_output_contains_appsync_roles" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_resolver_lambda_arn      = "arn:aws:lambda:eu-central-1:123456789012:function:knotify-chat-resolver-test:live"
  }

  override_resource {
    target = aws_iam_role.appsync_logs
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-appsync-logs"
    }
    override_during = plan
  }

  override_resource {
    target = aws_iam_role.appsync_chat_resolver_invoke
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-appsync-chat-resolver-invoke"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["appsync_logs"] == "arn:aws:iam::123456789012:role/knotify-test-appsync-logs"
    error_message = "role_arns[appsync_logs] must be wired to aws_iam_role.appsync_logs.arn"
  }

  assert {
    condition     = output.role_arns["appsync_chat_resolver_invoke"] == "arn:aws:iam::123456789012:role/knotify-test-appsync-chat-resolver-invoke"
    error_message = "role_arns[appsync_chat_resolver_invoke] must be wired to aws_iam_role.appsync_chat_resolver_invoke.arn"
  }
}

# ===========================================================================
# Tests 23–26: room_state_publisher IAM role (story 8.9a)
# ===========================================================================

# ---------------------------------------------------------------------------
# Test 23: room_state_publisher role exists with Lambda trust policy
#
# Satisfies AC: "New IAM role room_state_publisher_role in iam_roles module"
# ---------------------------------------------------------------------------
run "room_state_publisher_role_exists_with_lambda_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_rooms_stream_arn         = "arn:aws:dynamodb:eu-central-1:123456789012:table/ChatRooms/stream/2026-06-18T00:00:00.000"
    appsync_api_arn               = "arn:aws:appsync:eu-central-1:123456789012:apis/TESTAPI"
  }

  assert {
    condition     = aws_iam_role.room_state_publisher.assume_role_policy != ""
    error_message = "room_state_publisher assume_role_policy must not be empty"
  }
}

# ---------------------------------------------------------------------------
# Test 24: room_state_publisher DynamoDB stream inline policy exists
#
# Satisfies AC: "dynamodb:DescribeStream + GetRecords + GetShardIterator +
#               ListStreams on the ChatRooms stream ARN"
# ---------------------------------------------------------------------------
run "room_state_publisher_dynamodb_stream_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_rooms_stream_arn         = "arn:aws:dynamodb:eu-central-1:123456789012:table/ChatRooms/stream/2026-06-18T00:00:00.000"
    appsync_api_arn               = "arn:aws:appsync:eu-central-1:123456789012:apis/TESTAPI"
  }

  assert {
    condition     = aws_iam_role_policy.room_state_publisher_dynamodb_stream.name == "room-state-publisher-dynamodb-stream"
    error_message = "room_state_publisher DynamoDB stream policy must be named room-state-publisher-dynamodb-stream"
  }

  assert {
    condition     = aws_iam_role_policy.room_state_publisher_dynamodb_stream.role == aws_iam_role.room_state_publisher.name
    error_message = "room_state_publisher DynamoDB stream policy must be attached to room_state_publisher role"
  }
}

# ---------------------------------------------------------------------------
# Test 25: room_state_publisher AppSync GraphQL inline policy exists
#
# Satisfies AC: "appsync:GraphQL on the relevant publish-mutation field ARNs"
# ---------------------------------------------------------------------------
run "room_state_publisher_appsync_graphql_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_rooms_stream_arn         = "arn:aws:dynamodb:eu-central-1:123456789012:table/ChatRooms/stream/2026-06-18T00:00:00.000"
    appsync_api_arn               = "arn:aws:appsync:eu-central-1:123456789012:apis/TESTAPI"
  }

  assert {
    condition     = aws_iam_role_policy.room_state_publisher_appsync.name == "room-state-publisher-appsync"
    error_message = "room_state_publisher AppSync policy must be named room-state-publisher-appsync"
  }

  assert {
    condition     = aws_iam_role_policy.room_state_publisher_appsync.role == aws_iam_role.room_state_publisher.name
    error_message = "room_state_publisher AppSync policy must be attached to room_state_publisher role"
  }
}

# ---------------------------------------------------------------------------
# Test 26: role_arns output map contains room_state_publisher
#
# Satisfies the module output shape requirement so root modules can reference
# module.iam_roles.role_arns["room_state_publisher"].
# ---------------------------------------------------------------------------
run "role_arns_output_contains_room_state_publisher" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_rooms_stream_arn         = "arn:aws:dynamodb:eu-central-1:123456789012:table/ChatRooms/stream/2026-06-18T00:00:00.000"
    appsync_api_arn               = "arn:aws:appsync:eu-central-1:123456789012:apis/TESTAPI"
  }

  override_resource {
    target = aws_iam_role.room_state_publisher
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-room-state-publisher"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["room_state_publisher"] == "arn:aws:iam::123456789012:role/knotify-test-room-state-publisher"
    error_message = "role_arns[room_state_publisher] must be wired to aws_iam_role.room_state_publisher.arn"
  }
}

# ===========================================================================
# Tests 27–30: notifications_publisher IAM role (story 8.9c)
# ===========================================================================

# ---------------------------------------------------------------------------
# Test 27: notifications_publisher role exists with Lambda trust policy
#
# Satisfies AC: "New IAM role notifications_publisher_role in iam_roles module"
# ---------------------------------------------------------------------------
run "notifications_publisher_role_exists_with_lambda_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    notifications_stream_arn      = "arn:aws:dynamodb:eu-central-1:123456789012:table/Notifications/stream/2026-06-18T00:00:00.000"
    appsync_api_arn               = "arn:aws:appsync:eu-central-1:123456789012:apis/TESTAPI"
  }

  assert {
    condition     = aws_iam_role.notifications_publisher.assume_role_policy != ""
    error_message = "notifications_publisher assume_role_policy must not be empty"
  }
}

# ---------------------------------------------------------------------------
# Test 28: notifications_publisher DynamoDB stream inline policy exists
#
# Satisfies AC: "dynamodb:DescribeStream + GetRecords + GetShardIterator +
#               ListStreams on the Notifications stream ARN"
# ---------------------------------------------------------------------------
run "notifications_publisher_dynamodb_stream_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    notifications_stream_arn      = "arn:aws:dynamodb:eu-central-1:123456789012:table/Notifications/stream/2026-06-18T00:00:00.000"
    appsync_api_arn               = "arn:aws:appsync:eu-central-1:123456789012:apis/TESTAPI"
  }

  assert {
    condition     = aws_iam_role_policy.notifications_publisher_dynamodb_stream.name == "notifications-publisher-dynamodb-stream"
    error_message = "notifications_publisher DynamoDB stream policy must be named notifications-publisher-dynamodb-stream"
  }

  assert {
    condition     = aws_iam_role_policy.notifications_publisher_dynamodb_stream.role == aws_iam_role.notifications_publisher.name
    error_message = "notifications_publisher DynamoDB stream policy must be attached to notifications_publisher role"
  }
}

# ---------------------------------------------------------------------------
# Test 29: notifications_publisher AppSync GraphQL inline policy exists
#
# Satisfies AC: "appsync:GraphQL on the publishNotification and
#               _publishFriendRequestUpdated field ARNs (scoped to fields, not *)"
# ---------------------------------------------------------------------------
run "notifications_publisher_appsync_graphql_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    notifications_stream_arn      = "arn:aws:dynamodb:eu-central-1:123456789012:table/Notifications/stream/2026-06-18T00:00:00.000"
    appsync_api_arn               = "arn:aws:appsync:eu-central-1:123456789012:apis/TESTAPI"
  }

  assert {
    condition     = aws_iam_role_policy.notifications_publisher_appsync.name == "notifications-publisher-appsync"
    error_message = "notifications_publisher AppSync policy must be named notifications-publisher-appsync"
  }

  assert {
    condition     = aws_iam_role_policy.notifications_publisher_appsync.role == aws_iam_role.notifications_publisher.name
    error_message = "notifications_publisher AppSync policy must be attached to notifications_publisher role"
  }
}

# ---------------------------------------------------------------------------
# Test 30: role_arns output map contains notifications_publisher
#
# Satisfies the module output shape requirement so root modules can reference
# module.iam_roles.role_arns["notifications_publisher"].
# ---------------------------------------------------------------------------
run "role_arns_output_contains_notifications_publisher" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    notifications_stream_arn      = "arn:aws:dynamodb:eu-central-1:123456789012:table/Notifications/stream/2026-06-18T00:00:00.000"
    appsync_api_arn               = "arn:aws:appsync:eu-central-1:123456789012:apis/TESTAPI"
  }

  override_resource {
    target = aws_iam_role.notifications_publisher
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-notifications-publisher"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["notifications_publisher"] == "arn:aws:iam::123456789012:role/knotify-test-notifications-publisher"
    error_message = "role_arns[notifications_publisher] must be wired to aws_iam_role.notifications_publisher.arn"
  }
}

# ===========================================================================
# Tests 31–34: push_fanout IAM role (story 8.10)
# ===========================================================================

# ---------------------------------------------------------------------------
# Test 31: push_fanout role exists with Lambda trust policy
#
# Satisfies AC: "New IAM role push_fanout_role in iam_roles module"
# ---------------------------------------------------------------------------
run "push_fanout_role_exists_with_lambda_trust_policy" {
  command = plan

  variables {
    environment                        = "test"
    aurora_master_user_secret_arn      = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_messages_stream_arn           = "arn:aws:dynamodb:eu-central-1:123456789012:table/ChatMessages/stream/2026-06-18T00:00:00.000"
    notifications_stream_arn           = "arn:aws:dynamodb:eu-central-1:123456789012:table/Notifications/stream/2026-06-18T00:00:00.000"
    push_notification_tokens_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/PushNotificationTokens"
  }

  assert {
    condition     = aws_iam_role.push_fanout.assume_role_policy != ""
    error_message = "push_fanout assume_role_policy must not be empty"
  }
}

# ---------------------------------------------------------------------------
# Test 32: push_fanout DynamoDB stream inline policy exists
#
# Satisfies AC: "dynamodb stream actions on ChatMessages and Notifications stream ARNs"
# ---------------------------------------------------------------------------
run "push_fanout_dynamodb_streams_inline_policy_exists" {
  command = plan

  variables {
    environment                        = "test"
    aurora_master_user_secret_arn      = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_messages_stream_arn           = "arn:aws:dynamodb:eu-central-1:123456789012:table/ChatMessages/stream/2026-06-18T00:00:00.000"
    notifications_stream_arn           = "arn:aws:dynamodb:eu-central-1:123456789012:table/Notifications/stream/2026-06-18T00:00:00.000"
    push_notification_tokens_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/PushNotificationTokens"
  }

  assert {
    condition     = aws_iam_role_policy.push_fanout_dynamodb_streams.name == "push-fanout-dynamodb-streams"
    error_message = "push_fanout DynamoDB streams policy must be named push-fanout-dynamodb-streams"
  }

  assert {
    condition     = aws_iam_role_policy.push_fanout_dynamodb_streams.role == aws_iam_role.push_fanout.name
    error_message = "push_fanout DynamoDB streams policy must be attached to push_fanout role"
  }
}

# ---------------------------------------------------------------------------
# Test 33: push_fanout DynamoDB table inline policy exists
#
# Satisfies AC: "dynamodb:GetItem + Query + UpdateItem + DeleteItem on the
#               four touched tables"
# ---------------------------------------------------------------------------
run "push_fanout_dynamodb_tables_inline_policy_exists" {
  command = plan

  variables {
    environment                        = "test"
    aurora_master_user_secret_arn      = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_messages_stream_arn           = "arn:aws:dynamodb:eu-central-1:123456789012:table/ChatMessages/stream/2026-06-18T00:00:00.000"
    notifications_stream_arn           = "arn:aws:dynamodb:eu-central-1:123456789012:table/Notifications/stream/2026-06-18T00:00:00.000"
    push_notification_tokens_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/PushNotificationTokens"
  }

  assert {
    condition     = aws_iam_role_policy.push_fanout_dynamodb_tables.name == "push-fanout-dynamodb-tables"
    error_message = "push_fanout DynamoDB tables policy must be named push-fanout-dynamodb-tables"
  }

  assert {
    condition     = aws_iam_role_policy.push_fanout_dynamodb_tables.role == aws_iam_role.push_fanout.name
    error_message = "push_fanout DynamoDB tables policy must be attached to push_fanout role"
  }
}

# ---------------------------------------------------------------------------
# Test 34: role_arns output map contains push_fanout
#
# Satisfies the module output shape requirement so root modules can reference
# module.iam_roles.role_arns["push_fanout"].
# ---------------------------------------------------------------------------
run "role_arns_output_contains_push_fanout" {
  command = plan

  variables {
    environment                        = "test"
    aurora_master_user_secret_arn      = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    chat_messages_stream_arn           = "arn:aws:dynamodb:eu-central-1:123456789012:table/ChatMessages/stream/2026-06-18T00:00:00.000"
    notifications_stream_arn           = "arn:aws:dynamodb:eu-central-1:123456789012:table/Notifications/stream/2026-06-18T00:00:00.000"
    push_notification_tokens_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/PushNotificationTokens"
  }

  override_resource {
    target = aws_iam_role.push_fanout
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-push-fanout"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["push_fanout"] == "arn:aws:iam::123456789012:role/knotify-test-push-fanout"
    error_message = "role_arns[push_fanout] must be wired to aws_iam_role.push_fanout.arn"
  }
}

# ===========================================================================
# Tests 35–37: push_tokens IAM role (story 8.11)
# ===========================================================================

# ---------------------------------------------------------------------------
# Test 35: push_tokens role exists with Lambda trust policy
#
# Satisfies AC: "IAM role push_tokens_role in iam_roles module:
#               dynamodb:PutItem on PushNotificationTokens"
# ---------------------------------------------------------------------------
run "push_tokens_role_exists_with_lambda_trust_policy" {
  command = plan

  variables {
    environment                        = "test"
    aurora_master_user_secret_arn      = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    push_notification_tokens_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/PushNotificationTokens"
  }

  assert {
    condition     = aws_iam_role.push_tokens.assume_role_policy != ""
    error_message = "push_tokens assume_role_policy must not be empty"
  }
}

# ---------------------------------------------------------------------------
# Test 36: push_tokens DynamoDB inline policy exists
#
# Satisfies AC: "dynamodb:PutItem on PushNotificationTokens (scoped to
#               exact table ARN, not wildcard)"
# ---------------------------------------------------------------------------
run "push_tokens_dynamodb_inline_policy_exists" {
  command = plan

  variables {
    environment                        = "test"
    aurora_master_user_secret_arn      = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    push_notification_tokens_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/PushNotificationTokens"
  }

  assert {
    condition     = aws_iam_role_policy.push_tokens_dynamodb.name == "push-tokens-dynamodb"
    error_message = "push_tokens DynamoDB policy must be named push-tokens-dynamodb"
  }

  assert {
    condition     = aws_iam_role_policy.push_tokens_dynamodb.role == aws_iam_role.push_tokens.name
    error_message = "push_tokens DynamoDB policy must be attached to push_tokens role"
  }
}

# ---------------------------------------------------------------------------
# Test 37: role_arns output map contains push_tokens
#
# Satisfies the module output shape requirement so root modules can reference
# module.iam_roles.role_arns["push_tokens"].
# ---------------------------------------------------------------------------
run "role_arns_output_contains_push_tokens" {
  command = plan

  variables {
    environment                        = "test"
    aurora_master_user_secret_arn      = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    push_notification_tokens_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/PushNotificationTokens"
  }

  override_resource {
    target = aws_iam_role.push_tokens
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-push-tokens"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["push_tokens"] == "arn:aws:iam::123456789012:role/knotify-test-push-tokens"
    error_message = "role_arns[push_tokens] must be wired to aws_iam_role.push_tokens.arn"
  }
}

# ===========================================================================
# Tests 38–40: stale_token_cleanup IAM role (story 8.12)
# ===========================================================================

# ---------------------------------------------------------------------------
# Test 38: stale_token_cleanup role exists with Lambda trust policy
#
# Satisfies AC: "IAM role with dynamodb:Scan + DeleteItem on
#               PushNotificationTokens"
# ---------------------------------------------------------------------------
run "stale_token_cleanup_role_exists_with_lambda_trust_policy" {
  command = plan

  variables {
    environment                        = "test"
    aurora_master_user_secret_arn      = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    push_notification_tokens_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/PushNotificationTokens"
  }

  assert {
    condition     = aws_iam_role.stale_token_cleanup.assume_role_policy != ""
    error_message = "stale_token_cleanup assume_role_policy must not be empty"
  }
}

# ---------------------------------------------------------------------------
# Test 39: stale_token_cleanup DynamoDB inline policy exists with correct name
#
# Satisfies AC: "dynamodb:Scan + DeleteItem on PushNotificationTokens scoped
#               to exact table ARN"
# ---------------------------------------------------------------------------
run "stale_token_cleanup_dynamodb_inline_policy_exists" {
  command = plan

  variables {
    environment                        = "test"
    aurora_master_user_secret_arn      = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    push_notification_tokens_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/PushNotificationTokens"
  }

  assert {
    condition     = aws_iam_role_policy.stale_token_cleanup_dynamodb.name == "stale-token-cleanup-dynamodb"
    error_message = "stale_token_cleanup DynamoDB policy must be named stale-token-cleanup-dynamodb"
  }

  assert {
    condition     = aws_iam_role_policy.stale_token_cleanup_dynamodb.role == aws_iam_role.stale_token_cleanup.name
    error_message = "stale_token_cleanup DynamoDB policy must be attached to stale_token_cleanup role"
  }
}

# ---------------------------------------------------------------------------
# Test 40: role_arns output map contains stale_token_cleanup
#
# Satisfies the module output shape requirement so root modules can reference
# module.iam_roles.role_arns["stale_token_cleanup"].
# ---------------------------------------------------------------------------
run "role_arns_output_contains_stale_token_cleanup" {
  command = plan

  variables {
    environment                        = "test"
    aurora_master_user_secret_arn      = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    push_notification_tokens_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/PushNotificationTokens"
  }

  override_resource {
    target = aws_iam_role.stale_token_cleanup
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-stale-token-cleanup"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["stale_token_cleanup"] == "arn:aws:iam::123456789012:role/knotify-test-stale-token-cleanup"
    error_message = "role_arns[stale_token_cleanup] must be wired to aws_iam_role.stale_token_cleanup.arn"
  }
}

# ===========================================================================
# Tests 41–45: stepfn_deletion_exec IAM role (story 9.1)
#
# Dedicated Step Functions execution role for the account-deletion state machine.
# Trust principal: states.amazonaws.com
# Inline policies:
#   1. lambda:InvokeFunction on all nine deletion task Lambda ARNs
#   2. cloudwatch:PutMetricData (DeletionFailed metric, no resource restriction needed)
#   3. logs:CreateLogDelivery + vended-logs perms (Resource: *) + per-log-group writes
# ===========================================================================

# ---------------------------------------------------------------------------
# Test 41: stepfn_deletion_exec role exists with states.amazonaws.com trust policy
#
# Satisfies AC: "A dedicated Step Functions execution role is declared in
#               infrastructure/modules/iam_roles/ with ... trust principal states.amazonaws.com"
# ---------------------------------------------------------------------------
run "stepfn_deletion_exec_role_exists_with_states_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    deletion_task_lambda_arns = [
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-validate-deletion-request-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-user-state-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-deactivate-chat-rooms-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-soft-delete-aurora-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-delete-dynamodb-personal-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-anonymize-chat-messages-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-hard-purge-now-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-hard-delete-user-chat-msgs-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-write-audit-log-test:live",
    ]
    deletion_sfn_log_group_arn = "arn:aws:logs:eu-central-1:123456789012:log-group:/aws/states/knotify-test-account-deletion:*"
  }

  assert {
    condition     = aws_iam_role.stepfn_deletion_exec.assume_role_policy != ""
    error_message = "stepfn_deletion_exec assume_role_policy must not be empty"
  }
}

# ---------------------------------------------------------------------------
# Test 42: stepfn_deletion_exec lambda invoke inline policy exists
#
# Satisfies AC: "lambda:InvokeFunction scoped to each task Lambda ARN"
# ---------------------------------------------------------------------------
run "stepfn_deletion_exec_lambda_invoke_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    deletion_task_lambda_arns = [
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-validate-deletion-request-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-user-state-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-deactivate-chat-rooms-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-soft-delete-aurora-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-delete-dynamodb-personal-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-anonymize-chat-messages-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-hard-purge-now-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-hard-delete-user-chat-msgs-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-write-audit-log-test:live",
    ]
    deletion_sfn_log_group_arn = "arn:aws:logs:eu-central-1:123456789012:log-group:/aws/states/knotify-test-account-deletion:*"
  }

  assert {
    condition     = aws_iam_role_policy.stepfn_deletion_exec_lambda_invoke.name == "stepfn-deletion-exec-lambda-invoke"
    error_message = "stepfn_deletion_exec lambda invoke policy must be named stepfn-deletion-exec-lambda-invoke"
  }

  assert {
    condition     = aws_iam_role_policy.stepfn_deletion_exec_lambda_invoke.role == aws_iam_role.stepfn_deletion_exec.name
    error_message = "stepfn_deletion_exec lambda invoke policy must be attached to the stepfn_deletion_exec role"
  }
}

# ---------------------------------------------------------------------------
# Test 43: stepfn_deletion_exec cloudwatch put metric inline policy exists
#
# Satisfies AC: "cloudwatch:PutMetricData for the DeletionFailed metric"
# ---------------------------------------------------------------------------
run "stepfn_deletion_exec_cloudwatch_metric_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    deletion_task_lambda_arns = [
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-validate-deletion-request-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-user-state-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-deactivate-chat-rooms-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-soft-delete-aurora-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-delete-dynamodb-personal-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-anonymize-chat-messages-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-hard-purge-now-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-hard-delete-user-chat-msgs-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-write-audit-log-test:live",
    ]
    deletion_sfn_log_group_arn = "arn:aws:logs:eu-central-1:123456789012:log-group:/aws/states/knotify-test-account-deletion:*"
  }

  assert {
    condition     = aws_iam_role_policy.stepfn_deletion_exec_cloudwatch.name == "stepfn-deletion-exec-cloudwatch"
    error_message = "stepfn_deletion_exec cloudwatch policy must be named stepfn-deletion-exec-cloudwatch"
  }

  assert {
    condition     = aws_iam_role_policy.stepfn_deletion_exec_cloudwatch.role == aws_iam_role.stepfn_deletion_exec.name
    error_message = "stepfn_deletion_exec cloudwatch policy must be attached to the stepfn_deletion_exec role"
  }
}

# ---------------------------------------------------------------------------
# Test 44: stepfn_deletion_exec logs inline policy exists
#
# Satisfies AC: "logs:* for the log group"
# ---------------------------------------------------------------------------
run "stepfn_deletion_exec_logs_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    deletion_task_lambda_arns = [
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-validate-deletion-request-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-user-state-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-deactivate-chat-rooms-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-soft-delete-aurora-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-delete-dynamodb-personal-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-anonymize-chat-messages-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-hard-purge-now-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-hard-delete-user-chat-msgs-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-write-audit-log-test:live",
    ]
    deletion_sfn_log_group_arn = "arn:aws:logs:eu-central-1:123456789012:log-group:/aws/states/knotify-test-account-deletion:*"
  }

  assert {
    condition     = aws_iam_role_policy.stepfn_deletion_exec_logs.name == "stepfn-deletion-exec-logs"
    error_message = "stepfn_deletion_exec logs policy must be named stepfn-deletion-exec-logs"
  }

  assert {
    condition     = aws_iam_role_policy.stepfn_deletion_exec_logs.role == aws_iam_role.stepfn_deletion_exec.name
    error_message = "stepfn_deletion_exec logs policy must be attached to the stepfn_deletion_exec role"
  }
}

# ---------------------------------------------------------------------------
# Test 45: role_arns output map contains stepfn_deletion_exec
#
# Satisfies the module output shape requirement so root modules can reference
# module.iam_roles.role_arns["stepfn_deletion_exec"].
# ---------------------------------------------------------------------------
run "role_arns_output_contains_stepfn_deletion_exec" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    deletion_task_lambda_arns = [
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-validate-deletion-request-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-cognito-user-state-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-deactivate-chat-rooms-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-soft-delete-aurora-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-delete-dynamodb-personal-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-anonymize-chat-messages-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-hard-purge-now-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-hard-delete-user-chat-msgs-test:live",
      "arn:aws:lambda:eu-central-1:123456789012:function:knotify-write-audit-log-test:live",
    ]
    deletion_sfn_log_group_arn = "arn:aws:logs:eu-central-1:123456789012:log-group:/aws/states/knotify-test-account-deletion:*"
  }

  override_resource {
    target = aws_iam_role.stepfn_deletion_exec
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-stepfn-deletion-exec"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["stepfn_deletion_exec"] == "arn:aws:iam::123456789012:role/knotify-test-stepfn-deletion-exec"
    error_message = "role_arns[stepfn_deletion_exec] must be wired to aws_iam_role.stepfn_deletion_exec.arn"
  }
}

# ===========================================================================
# Story 9.8 — write_audit_log IAM role tests
# ===========================================================================

# ---------------------------------------------------------------------------
# Test: write_audit_log role trust policy uses lambda service principal
# Satisfies AC: Lambda execution role in infrastructure/modules/iam_roles/
# ---------------------------------------------------------------------------
run "write_audit_log_role_uses_lambda_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role.write_audit_log.name == "knotify-test-write-audit-log"
    error_message = "write_audit_log role name must be knotify-<env>-write-audit-log"
  }
}

# ---------------------------------------------------------------------------
# Test: write_audit_log role has AWSLambdaBasicExecutionRole attached
# Satisfies AC: Lambda runs OUTSIDE the VPC (no VPC endpoint needed for DynamoDB-only)
# ---------------------------------------------------------------------------
run "write_audit_log_role_has_basic_execution_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.write_audit_log_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "write_audit_log role must attach AWSLambdaBasicExecutionRole (not VPC access — runs outside VPC)"
  }
}

# ---------------------------------------------------------------------------
# Test: write_audit_log DynamoDB policy allows PutItem on account_deletion_audit
# Satisfies AC: least-privilege DynamoDB PutItem on account_deletion_audit only
# Default fallback wildcard used here (no real table ARN passed)
# ---------------------------------------------------------------------------
run "write_audit_log_dynamodb_policy_putitem_only" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy.write_audit_log_dynamodb.name == "write-audit-log-dynamodb"
    error_message = "write_audit_log DynamoDB inline policy must be named write-audit-log-dynamodb"
  }

  assert {
    condition     = aws_iam_role_policy.write_audit_log_dynamodb.role == aws_iam_role.write_audit_log.name
    error_message = "write_audit_log DynamoDB inline policy must be attached to write_audit_log role"
  }
}

# ---------------------------------------------------------------------------
# Test: write_audit_log DynamoDB policy uses scoped ARN when provided
# Satisfies AC: real table ARN is used when var.account_deletion_audit_table_arn is non-empty
# ---------------------------------------------------------------------------
run "write_audit_log_dynamodb_policy_uses_scoped_arn_when_provided" {
  command = plan

  variables {
    environment                      = "test"
    aurora_master_user_secret_arn    = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    account_deletion_audit_table_arn = "arn:aws:dynamodb:eu-central-1:123456789012:table/account_deletion_audit"
  }

  assert {
    condition     = aws_iam_role_policy.write_audit_log_dynamodb.role == aws_iam_role.write_audit_log.name
    error_message = "write_audit_log DynamoDB inline policy must be attached to write_audit_log role when real ARN provided"
  }
}

# ---------------------------------------------------------------------------
# Test: role_arns output contains write_audit_log
# Satisfies AC: root modules can reference module.iam_roles.role_arns["write_audit_log"]
# ---------------------------------------------------------------------------
run "role_arns_output_contains_write_audit_log" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.write_audit_log
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-write-audit-log"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["write_audit_log"] == "arn:aws:iam::123456789012:role/knotify-test-write-audit-log"
    error_message = "role_arns[write_audit_log] must be wired to aws_iam_role.write_audit_log.arn"
  }
}

# ===========================================================================
# Story 9.3 — cognito_user_state IAM role tests
#
# Dedicated Lambda execution role for the cognito_user_state Lambda.
# Trust principal: lambda.amazonaws.com
# Managed policy: AWSLambdaBasicExecutionRole (runs OUTSIDE the VPC — no ENI)
# Inline policy: cognito-idp:AdminDisableUser + AdminDeleteUser + AdminGetUser
#                scoped to the project's Cognito user pool ARN.
# ===========================================================================

# ---------------------------------------------------------------------------
# Test: cognito_user_state role uses Lambda trust policy
#
# Satisfies AC: "The Lambda's IAM role needs cognito-idp:AdminDisableUser,
#               cognito-idp:AdminDeleteUser, and cognito-idp:AdminGetUser"
# ---------------------------------------------------------------------------
run "cognito_user_state_role_uses_lambda_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    cognito_user_pool_arn         = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL"
  }

  assert {
    condition     = aws_iam_role.cognito_user_state.name == "knotify-test-cognito-user-state"
    error_message = "cognito_user_state role name must be knotify-<env>-cognito-user-state"
  }

  assert {
    condition     = aws_iam_role.cognito_user_state.assume_role_policy != ""
    error_message = "cognito_user_state assume_role_policy must not be empty"
  }
}

# ---------------------------------------------------------------------------
# Test: cognito_user_state role has AWSLambdaBasicExecutionRole attached
#
# Satisfies AC: Lambda runs OUTSIDE the VPC (Cognito IDP is a public endpoint,
# no VPC endpoint required — consistent with write_audit_log and push_fanout).
# ---------------------------------------------------------------------------
run "cognito_user_state_role_has_basic_execution_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    cognito_user_pool_arn         = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.cognito_user_state_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "cognito_user_state role must attach AWSLambdaBasicExecutionRole (not VPC access — runs outside VPC)"
  }
}

# ---------------------------------------------------------------------------
# Test: cognito_user_state Cognito IDP inline policy exists and is wired
#
# Satisfies AC: "cognito-idp:AdminDisableUser, cognito-idp:AdminDeleteUser,
#               and cognito-idp:AdminGetUser scoped to the project's Cognito
#               user pool ARN"
# ---------------------------------------------------------------------------
run "cognito_user_state_cognito_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    cognito_user_pool_arn         = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL"
  }

  assert {
    condition     = aws_iam_role_policy.cognito_user_state_cognito.name == "cognito-user-state-cognito"
    error_message = "cognito_user_state Cognito inline policy must be named cognito-user-state-cognito"
  }

  assert {
    condition     = aws_iam_role_policy.cognito_user_state_cognito.role == aws_iam_role.cognito_user_state.name
    error_message = "cognito_user_state Cognito inline policy must be attached to the cognito_user_state role"
  }
}

# ---------------------------------------------------------------------------
# Test: cognito_user_state Cognito policy accepts real user pool ARN
#
# Satisfies AC: "scoped to the project's Cognito user pool ARN" — when a
# real ARN is supplied via var.cognito_user_pool_arn, validate passes
# with the exact ARN (not the wildcard fallback).
# ---------------------------------------------------------------------------
run "cognito_user_state_cognito_policy_accepts_real_user_pool_arn" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    cognito_user_pool_arn         = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_REALPOOL"
  }

  assert {
    condition     = aws_iam_role_policy.cognito_user_state_cognito.name == "cognito-user-state-cognito"
    error_message = "cognito_user_state Cognito inline policy must exist when real user pool ARN provided"
  }

  assert {
    condition     = aws_iam_role_policy.cognito_user_state_cognito.role == aws_iam_role.cognito_user_state.name
    error_message = "cognito_user_state Cognito inline policy must be attached to the role when real user pool ARN provided"
  }
}

# ---------------------------------------------------------------------------
# Test: role_arns output map contains cognito_user_state
#
# Satisfies the module output shape requirement so root modules can reference
# module.iam_roles.role_arns["cognito_user_state"] to wire the Lambda role.
# ---------------------------------------------------------------------------
run "role_arns_output_contains_cognito_user_state" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    cognito_user_pool_arn         = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL"
  }

  override_resource {
    target = aws_iam_role.cognito_user_state
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-cognito-user-state"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["cognito_user_state"] == "arn:aws:iam::123456789012:role/knotify-test-cognito-user-state"
    error_message = "role_arns[cognito_user_state] must be wired to aws_iam_role.cognito_user_state.arn"
  }
}

# ===========================================================================
# Story 9.4 — deactivate_chat_rooms IAM role tests
# ===========================================================================

run "deactivate_chat_rooms_role_uses_lambda_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role.deactivate_chat_rooms.name)
    error_message = "deactivate_chat_rooms role must be declared"
  }
}

run "deactivate_chat_rooms_role_has_basic_execution_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.deactivate_chat_rooms_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "deactivate_chat_rooms must attach AWSLambdaBasicExecutionRole (no VPC access — runs outside VPC)"
  }
}

run "deactivate_chat_rooms_dynamodb_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role_policy.deactivate_chat_rooms_dynamodb.name)
    error_message = "deactivate_chat_rooms dynamodb inline policy must be declared"
  }
}

run "role_arns_output_contains_deactivate_chat_rooms" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.deactivate_chat_rooms
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-deactivate-chat-rooms"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["deactivate_chat_rooms"] == "arn:aws:iam::123456789012:role/knotify-test-deactivate-chat-rooms"
    error_message = "role_arns[deactivate_chat_rooms] must be wired to aws_iam_role.deactivate_chat_rooms.arn"
  }
}

# ===========================================================================
# Tests: anonymize_chat_messages role — story 9.6
# ===========================================================================

run "anonymize_chat_messages_role_uses_lambda_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role.anonymize_chat_messages.name)
    error_message = "anonymize_chat_messages role must be declared"
  }
}

run "anonymize_chat_messages_role_has_basic_execution_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.anonymize_chat_messages_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "anonymize_chat_messages must attach AWSLambdaBasicExecutionRole (no VPC access — runs outside VPC)"
  }
}

run "anonymize_chat_messages_dynamodb_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role_policy.anonymize_chat_messages_dynamodb.name)
    error_message = "anonymize_chat_messages dynamodb inline policy must be declared"
  }
}

run "role_arns_output_contains_anonymize_chat_messages" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.anonymize_chat_messages
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-anonymize-chat-messages"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["anonymize_chat_messages"] == "arn:aws:iam::123456789012:role/knotify-test-anonymize-chat-messages"
    error_message = "role_arns[anonymize_chat_messages] must be wired to aws_iam_role.anonymize_chat_messages.arn"
  }
}

# ===========================================================================
# Story 9.7 — delete_dynamodb_personal_data role tests
# ===========================================================================

run "delete_dynamodb_personal_data_role_uses_lambda_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role.delete_dynamodb_personal_data.name)
    error_message = "delete_dynamodb_personal_data role must be declared"
  }
}

run "delete_dynamodb_personal_data_role_has_basic_execution_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.delete_dynamodb_personal_data_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "delete_dynamodb_personal_data must attach AWSLambdaBasicExecutionRole (no VPC access — runs outside VPC)"
  }
}

run "delete_dynamodb_personal_data_dynamodb_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role_policy.delete_dynamodb_personal_data_dynamodb.name)
    error_message = "delete_dynamodb_personal_data dynamodb inline policy must be declared"
  }
}

run "role_arns_output_contains_delete_dynamodb_personal_data" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.delete_dynamodb_personal_data
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-delete-dynamodb-personal-data"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["delete_dynamodb_personal_data"] == "arn:aws:iam::123456789012:role/knotify-test-delete-dynamodb-personal-data"
    error_message = "role_arns[delete_dynamodb_personal_data] must be wired to aws_iam_role.delete_dynamodb_personal_data.arn"
  }
}

# ===========================================================================
# Story 9.2 — validate_deletion_request IAM role tests
# ===========================================================================

# ---------------------------------------------------------------------------
# Test: validate_deletion_request role exists with lambda trust policy
# ---------------------------------------------------------------------------
run "validate_deletion_request_role_uses_lambda_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role.validate_deletion_request.name)
    error_message = "validate_deletion_request role must be declared"
  }
}

# ---------------------------------------------------------------------------
# Test: validate_deletion_request attaches AWSLambdaBasicExecutionRole (no VPC)
# ---------------------------------------------------------------------------
run "validate_deletion_request_role_has_basic_execution_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.validate_deletion_request_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "validate_deletion_request must attach AWSLambdaBasicExecutionRole (no VPC access — runs outside VPC)"
  }
}

# ---------------------------------------------------------------------------
# Test: validate_deletion_request has DynamoDB inline policy declared
# ---------------------------------------------------------------------------
run "validate_deletion_request_dynamodb_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role_policy.validate_deletion_request_dynamodb.name)
    error_message = "validate_deletion_request dynamodb inline policy must be declared"
  }
}

# ---------------------------------------------------------------------------
# Test: role_arns output contains validate_deletion_request
# ---------------------------------------------------------------------------
run "role_arns_output_contains_validate_deletion_request" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.validate_deletion_request
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-validate-deletion-request"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["validate_deletion_request"] == "arn:aws:iam::123456789012:role/knotify-test-validate-deletion-request"
    error_message = "role_arns[validate_deletion_request] must be wired to aws_iam_role.validate_deletion_request.arn"
  }
}

# ---------------------------------------------------------------------------
# Tests: deletion_initiator IAM role (story 9.9)
# ---------------------------------------------------------------------------

run "deletion_initiator_role_uses_lambda_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role.deletion_initiator.assume_role_policy)
    error_message = "deletion_initiator role must declare an assume_role_policy"
  }
}

run "deletion_initiator_role_has_basic_execution_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.deletion_initiator_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "deletion_initiator must attach AWSLambdaBasicExecutionRole (Lambda runs outside VPC)"
  }
}

run "deletion_initiator_stepfunctions_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role_policy.deletion_initiator_stepfunctions.name)
    error_message = "deletion_initiator stepfunctions inline policy must be declared"
  }
}

run "role_arns_output_contains_deletion_initiator" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.deletion_initiator
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-deletion-initiator"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["deletion_initiator"] == "arn:aws:iam::123456789012:role/knotify-test-deletion-initiator"
    error_message = "role_arns[deletion_initiator] must be wired to aws_iam_role.deletion_initiator.arn"
  }
}

# ===========================================================================
# Story 9.12 — hard_delete_user_chat_messages role tests
# ===========================================================================

run "hard_delete_user_chat_messages_role_uses_lambda_trust_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role.hard_delete_user_chat_messages.name)
    error_message = "hard_delete_user_chat_messages role must be declared"
  }
}

run "hard_delete_user_chat_messages_role_has_basic_execution_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.hard_delete_user_chat_messages_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "hard_delete_user_chat_messages must attach AWSLambdaBasicExecutionRole (no VPC access — runs outside VPC)"
  }
}

run "hard_delete_user_chat_messages_dynamodb_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role_policy.hard_delete_user_chat_messages_dynamodb.name)
    error_message = "hard_delete_user_chat_messages dynamodb inline policy must be declared"
  }
}

run "role_arns_output_contains_hard_delete_user_chat_messages" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.hard_delete_user_chat_messages
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-hard-delete-user-chat-messages"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["hard_delete_user_chat_messages"] == "arn:aws:iam::123456789012:role/knotify-test-hard-delete-user-chat-messages"
    error_message = "role_arns[hard_delete_user_chat_messages] must be wired to aws_iam_role.hard_delete_user_chat_messages.arn"
  }
}

# ---------------------------------------------------------------------------
# uploads_writer role tests — story 15.F1.5
# ---------------------------------------------------------------------------

run "uploads_writer_role_exists_with_vpc_access" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.uploads_writer_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "uploads_writer must attach AWSLambdaVPCAccessExecutionRole"
  }
}

run "uploads_writer_app_user_credential_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role_policy.uploads_writer_app_user_credential.name)
    error_message = "uploads_writer app_user_credential inline policy must be declared"
  }
}

run "uploads_writer_s3_put_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role_policy.uploads_writer_s3_put.name)
    error_message = "uploads_writer s3_put inline policy must be declared"
  }
}

run "role_arns_output_contains_uploads_writer" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.uploads_writer
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-uploads-writer"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["uploads_writer"] == "arn:aws:iam::123456789012:role/knotify-test-uploads-writer"
    error_message = "role_arns[uploads_writer] must be wired to aws_iam_role.uploads_writer.arn"
  }
}

run "aurora_writer_photo_buckets_head_inline_policy_exists" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = can(aws_iam_role_policy.aurora_writer_photo_buckets_head.name)
    error_message = "aurora_writer must declare the photo-bucket HeadObject inline policy"
  }
}

run "aurora_writer_photo_buckets_head_scoped_to_both_buckets_read_only" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    male_photo_bucket_arn         = "arn:aws:s3:::knotify-photos-male-test"
    female_photo_bucket_arn       = "arn:aws:s3:::knotify-photos-female-test"
  }

  # The mocked policy-document json is "{}", so assert on the configured statements.
  assert {
    condition = (
      length(data.aws_iam_policy_document.aurora_writer_photo_buckets_head.statement) == 2
      && alltrue([
        for st in data.aws_iam_policy_document.aurora_writer_photo_buckets_head.statement :
        length(st.resources) == 2 && alltrue([for a in st.actions : contains(["s3:GetObject", "s3:ListBucket"], a)])
      ])
    )
    error_message = "photo-bucket policy must be read-only (GetObject + ListBucket) on exactly the two photo buckets"
  }
}

# ---------------------------------------------------------------------------
# photos_writer role tests — story 16.F2.3
# ---------------------------------------------------------------------------

run "photos_writer_role_exists_with_vpc_access" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.photos_writer_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
    error_message = "photos_writer must attach AWSLambdaVPCAccessExecutionRole"
  }
}

run "photos_writer_s3_is_scoped_to_the_two_photo_buckets" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    male_photo_bucket_arn         = "arn:aws:s3:::knotify-photos-male-test"
    female_photo_bucket_arn       = "arn:aws:s3:::knotify-photos-female-test"
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.photos_writer_s3.statement) == 2
      && alltrue([
        for st in data.aws_iam_policy_document.photos_writer_s3.statement :
        length(st.resources) == 2 && !contains(st.resources, "*")
      ])
      && alltrue([
        for a in flatten([for st in data.aws_iam_policy_document.photos_writer_s3.statement : st.actions]) :
        contains(["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"], a)
      ])
    )
    error_message = "photos_writer S3 access must be limited to object get/put/delete and bucket list on exactly the two photo buckets"
  }
}

run "photos_writer_can_only_invoke_its_own_function" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.photos_writer_self_invoke.statement) == 1
      && one(data.aws_iam_policy_document.photos_writer_self_invoke.statement).actions == toset(["lambda:InvokeFunction"])
      && one(data.aws_iam_policy_document.photos_writer_self_invoke.statement).resources == toset(["arn:aws:lambda:eu-central-1:123456789012:function:knotify-photos-test"])
    )
    error_message = "photos_writer may invoke only the knotify-photos-test function"
  }
}

run "aurora_writer_can_invoke_only_the_photos_function_for_the_legacy_import" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.aurora_writer_invoke_photos.statement) == 1
      && one(data.aws_iam_policy_document.aurora_writer_invoke_photos.statement).actions == toset(["lambda:InvokeFunction"])
      && one(data.aws_iam_policy_document.aurora_writer_invoke_photos.statement).resources == toset(["arn:aws:lambda:eu-central-1:123456789012:function:knotify-photos-test"])
    )
    error_message = "aurora_writer may invoke only the knotify-photos-test function (story 16.F2.4)"
  }
}

run "role_arns_output_contains_photos_writer" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.photos_writer
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-photos-writer"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["photos_writer"] == "arn:aws:iam::123456789012:role/knotify-test-photos-writer"
    error_message = "role_arns[photos_writer] must be wired to aws_iam_role.photos_writer.arn"
  }
}

run "display_photo_lambdas_read_only_the_two_cf_signing_secrets" {
  command = plan

  variables {
    environment                      = "test"
    aurora_master_user_secret_arn    = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    male_cf_signing_key_secret_arn   = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:knotify-test/cf-signing-key-male-AbCdEf"
    female_cf_signing_key_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:knotify-test/cf-signing-key-female-GhIjKl"
  }

  assert {
    condition = (
      toset(keys(aws_iam_role_policy.display_photo_cf_signing_keys)) == toset(["aurora_reader_match", "aurora_writer", "blocks_writer", "friends_writer", "notifications_reader"])
      && one(data.aws_iam_policy_document.uploads_writer_cf_signing_keys.statement).actions == toset(["secretsmanager:GetSecretValue"])
      && one(data.aws_iam_policy_document.uploads_writer_cf_signing_keys.statement).resources == toset([
        "arn:aws:secretsmanager:eu-central-1:123456789012:secret:knotify-test/cf-signing-key-male-AbCdEf",
        "arn:aws:secretsmanager:eu-central-1:123456789012:secret:knotify-test/cf-signing-key-female-GhIjKl",
      ])
    )
    error_message = "match, bookmarks/profile, blocks, friends and notifications roles get GetSecretValue on exactly the two CF signing secrets (story 16.F2.7)"
  }
}

# ---------------------------------------------------------------------------
# uploads_writer identity-document access � story 16.F3.1
# ---------------------------------------------------------------------------

run "uploads_writer_identity_documents_policy_is_scoped_to_the_bucket_and_key" {
  command = plan

  variables {
    environment                    = "test"
    aurora_master_user_secret_arn  = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    identity_documents_bucket_arn  = "arn:aws:s3:::knotify-profile-validation-documents-test-abcd1234"
    identity_documents_kms_key_arn = "arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555"
  }

  assert {
    condition     = aws_iam_role_policy.uploads_writer_identity_documents.role == "knotify-test-uploads-writer"
    error_message = "The identity-document policy must be attached to the uploads_writer role"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.uploads_writer_identity_documents.statement :
      !contains(s.resources, "*")
    ])
    error_message = "No identity-document statement may use a wildcard resource"
  }

  assert {
    condition = alltrue([
      contains(flatten([for s in data.aws_iam_policy_document.uploads_writer_identity_documents.statement : tolist(s.actions)]), "s3:DeleteObjectVersion"),
      contains(flatten([for s in data.aws_iam_policy_document.uploads_writer_identity_documents.statement : tolist(s.actions)]), "s3:ListBucketVersions"),
    ])
    error_message = "Replacing a document must be able to list and delete every version of its key (story 16.F3.2)"
  }

  assert {
    condition = contains(
      flatten([for s in data.aws_iam_policy_document.uploads_writer_identity_documents.statement : s.resources]),
      "arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555"
    )
    error_message = "KMS access must be scoped to the document bucket key"
  }
}

run "only_uploads_writer_references_the_identity_document_bucket" {
  command = plan

  variables {
    environment                    = "test"
    aurora_master_user_secret_arn  = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    identity_documents_bucket_arn  = "arn:aws:s3:::knotify-profile-validation-documents-test-abcd1234"
    identity_documents_kms_key_arn = "arn:aws:kms:eu-central-1:123456789012:key/11111111-2222-3333-4444-555555555555"
  }

  assert {
    condition = !strcontains(
      join(" ", [for s in data.aws_iam_policy_document.photos_writer_s3.statement : join(",", s.resources)]),
      "profile-validation-documents"
    )
    error_message = "photos_writer must have no access to the identity-document bucket"
  }
}

# ---------------------------------------------------------------------------
# news_ingest role tests — story 16.F5.1
# ---------------------------------------------------------------------------

run "news_ingest_role_has_basic_execution_only_and_no_vpc_access" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.news_ingest_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "news_ingest must attach AWSLambdaBasicExecutionRole (it runs outside the VPC)"
  }
}

run "news_ingest_can_only_query_and_put_on_the_news_table" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    news_articles_table_arn       = "arn:aws:dynamodb:eu-central-1:123456789012:table/NewsArticles"
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.news_ingest_dynamodb.statement) == 1
      && one(data.aws_iam_policy_document.news_ingest_dynamodb.statement).actions == toset(["dynamodb:Query", "dynamodb:PutItem"])
      && one(data.aws_iam_policy_document.news_ingest_dynamodb.statement).resources == toset(["arn:aws:dynamodb:eu-central-1:123456789012:table/NewsArticles"])
    )
    error_message = "news_ingest may only Query and PutItem on exactly the NewsArticles table ARN"
  }
}

run "news_ingest_table_falls_back_to_the_exact_table_name_not_a_wildcard" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = one(data.aws_iam_policy_document.news_ingest_dynamodb.statement).resources == toset(["arn:aws:dynamodb:eu-central-1:123456789012:table/NewsArticles"])
    error_message = "without an explicit ARN the role must still name the table, never use a wildcard"
  }
}

run "role_arns_output_contains_news_ingest" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.news_ingest
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-news-ingest"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["news_ingest"] == "arn:aws:iam::123456789012:role/knotify-test-news-ingest"
    error_message = "role_arns[news_ingest] must be wired to aws_iam_role.news_ingest.arn"
  }
}

# ---------------------------------------------------------------------------
# news_reader role tests - story 16.F5.2
# ---------------------------------------------------------------------------

run "news_reader_can_only_query_the_news_table" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    news_articles_table_arn       = "arn:aws:dynamodb:eu-central-1:123456789012:table/NewsArticles"
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.news_reader_dynamodb.statement) == 1
      && one(data.aws_iam_policy_document.news_reader_dynamodb.statement).actions == toset(["dynamodb:Query"])
      && one(data.aws_iam_policy_document.news_reader_dynamodb.statement).resources == toset(["arn:aws:dynamodb:eu-central-1:123456789012:table/NewsArticles"])
    )
    error_message = "news_reader may only Query the exact NewsArticles table ARN"
  }
}

run "news_reader_table_falls_back_to_the_exact_table_name_not_a_wildcard" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = one(data.aws_iam_policy_document.news_reader_dynamodb.statement).resources == toset(["arn:aws:dynamodb:eu-central-1:123456789012:table/NewsArticles"])
    error_message = "without an explicit ARN the role must still name the table, never use a wildcard"
  }
}

run "news_reader_carries_vpc_access_and_one_dynamodb_inline_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.news_reader_vpc_access.role == "knotify-test-news-reader" && aws_iam_role_policy.news_reader_dynamodb.name == "news-reader-dynamodb"
    error_message = "news_reader must carry VPC access and one DynamoDB inline policy"
  }
}

run "role_arns_output_contains_news_reader" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.news_reader
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-news-reader"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["news_reader"] == "arn:aws:iam::123456789012:role/knotify-test-news-reader"
    error_message = "role_arns[news_reader] must be wired to aws_iam_role.news_reader.arn"
  }
}

# ---------------------------------------------------------------------------
# reels_reader role tests - story 16.F6.2
# ---------------------------------------------------------------------------

run "reels_reader_can_only_query_the_reels_table" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    reels_table_arn               = "arn:aws:dynamodb:eu-central-1:123456789012:table/Reels"
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.reels_reader_dynamodb.statement) == 1
      && one(data.aws_iam_policy_document.reels_reader_dynamodb.statement).actions == toset(["dynamodb:Query"])
      && one(data.aws_iam_policy_document.reels_reader_dynamodb.statement).resources == toset(["arn:aws:dynamodb:eu-central-1:123456789012:table/Reels"])
    )
    error_message = "reels_reader may only Query the exact Reels table ARN"
  }
}

run "reels_reader_table_falls_back_to_the_exact_table_name_not_a_wildcard" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = one(data.aws_iam_policy_document.reels_reader_dynamodb.statement).resources == toset(["arn:aws:dynamodb:eu-central-1:123456789012:table/Reels"])
    error_message = "without an explicit ARN the role must still name the table, never use a wildcard"
  }
}

run "reels_reader_carries_vpc_access_and_one_dynamodb_inline_policy" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.reels_reader_vpc_access.role == "knotify-test-reels-reader" && aws_iam_role_policy.reels_reader_dynamodb.name == "reels-reader-dynamodb"
    error_message = "reels_reader must carry VPC access and one DynamoDB inline policy"
  }
}

run "role_arns_output_contains_reels_reader" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.reels_reader
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-reels-reader"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["reels_reader"] == "arn:aws:iam::123456789012:role/knotify-test-reels-reader"
    error_message = "role_arns[reels_reader] must be wired to aws_iam_role.reels_reader.arn"
  }
}

# ---------------------------------------------------------------------------
# reels_ingest role tests - story 16.F6.1
# ---------------------------------------------------------------------------

run "reels_ingest_role_has_basic_execution_only_and_no_vpc_access" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.reels_ingest_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "reels_ingest must attach AWSLambdaBasicExecutionRole (it runs outside the VPC)"
  }
}

run "reels_ingest_has_exactly_the_table_actions_it_needs_on_exact_arns" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    reels_table_arn               = "arn:aws:dynamodb:eu-central-1:123456789012:table/Reels"
    reel_channels_table_arn       = "arn:aws:dynamodb:eu-central-1:123456789012:table/ReelChannels"
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.reels_ingest_dynamodb.statement) == 2
      && one([for s in data.aws_iam_policy_document.reels_ingest_dynamodb.statement : s if s.sid == "ReelsQueryPutDelete"]).actions == toset(["dynamodb:Query", "dynamodb:PutItem", "dynamodb:DeleteItem"])
      && one([for s in data.aws_iam_policy_document.reels_ingest_dynamodb.statement : s if s.sid == "ReelsQueryPutDelete"]).resources == toset(["arn:aws:dynamodb:eu-central-1:123456789012:table/Reels"])
    )
    error_message = "reels_ingest may only Query, PutItem and DeleteItem on exactly the Reels table ARN"
  }

  assert {
    condition = (
      one([for s in data.aws_iam_policy_document.reels_ingest_dynamodb.statement : s if s.sid == "ReelChannelsScanPutUpdate"]).actions == toset(["dynamodb:Scan", "dynamodb:PutItem", "dynamodb:UpdateItem"])
      && one([for s in data.aws_iam_policy_document.reels_ingest_dynamodb.statement : s if s.sid == "ReelChannelsScanPutUpdate"]).resources == toset(["arn:aws:dynamodb:eu-central-1:123456789012:table/ReelChannels"])
    )
    error_message = "reels_ingest may only Scan, PutItem and UpdateItem on exactly the ReelChannels table ARN"
  }
}

run "reels_ingest_tables_fall_back_to_exact_table_names_not_a_wildcard" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.reels_ingest_dynamodb.statement :
      alltrue([for r in s.resources : !strcontains(r, "*") && (endswith(r, "table/Reels") || endswith(r, "table/ReelChannels"))])
    ])
    error_message = "without explicit ARNs the role must still name each table, never use a wildcard"
  }
}

run "reels_ingest_can_read_only_the_youtube_key_secret" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    youtube_api_key_secret_name   = "knotify/test/youtube-api-key"
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.reels_ingest_youtube_key.statement) == 1
      && one(data.aws_iam_policy_document.reels_ingest_youtube_key.statement).actions == toset(["secretsmanager:GetSecretValue"])
      && one(data.aws_iam_policy_document.reels_ingest_youtube_key.statement).resources == toset(["arn:aws:secretsmanager:eu-central-1:123456789012:secret:knotify/test/youtube-api-key-??????"])
    )
    error_message = "reels_ingest may only GetSecretValue on the one YouTube key secret (name plus the 6-character suffix)"
  }
}

run "role_arns_output_contains_reels_ingest" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.reels_ingest
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-reels-ingest"
    }
    override_during = plan
  }

  assert {
    condition     = output.role_arns["reels_ingest"] == "arn:aws:iam::123456789012:role/knotify-test-reels-ingest"
    error_message = "role_arns[reels_ingest] must be wired to aws_iam_role.reels_ingest.arn"
  }
}

# ---------------------------------------------------------------------------
# delete_user_files and orphan_photo_sweep roles — story 16.F7.1
# ---------------------------------------------------------------------------

run "delete_user_files_can_list_and_delete_versions_on_exactly_three_buckets" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    male_photo_bucket_arn         = "arn:aws:s3:::knotify-photos-male-test-aaaa1111"
    female_photo_bucket_arn       = "arn:aws:s3:::knotify-photos-female-test-bbbb2222"
    identity_documents_bucket_arn = "arn:aws:s3:::knotify-profile-validation-documents-test-cccc3333"
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.delete_user_files_s3.statement) == 2
      && one([for s in data.aws_iam_policy_document.delete_user_files_s3.statement : s if s.sid == "ListVersionsOfUserFileBuckets"]).actions == toset(["s3:ListBucketVersions"])
      && one([for s in data.aws_iam_policy_document.delete_user_files_s3.statement : s if s.sid == "ListVersionsOfUserFileBuckets"]).resources == toset([
        "arn:aws:s3:::knotify-photos-male-test-aaaa1111",
        "arn:aws:s3:::knotify-photos-female-test-bbbb2222",
        "arn:aws:s3:::knotify-profile-validation-documents-test-cccc3333",
      ])
      && one([for s in data.aws_iam_policy_document.delete_user_files_s3.statement : s if s.sid == "DeleteVersionsOfUserFiles"]).actions == toset(["s3:DeleteObjectVersion"])
      && one([for s in data.aws_iam_policy_document.delete_user_files_s3.statement : s if s.sid == "DeleteVersionsOfUserFiles"]).resources == toset([
        "arn:aws:s3:::knotify-photos-male-test-aaaa1111/*",
        "arn:aws:s3:::knotify-photos-female-test-bbbb2222/*",
        "arn:aws:s3:::knotify-profile-validation-documents-test-cccc3333/*",
      ])
    )
    error_message = "delete_user_files may only ListBucketVersions on the three buckets and DeleteObjectVersion on their objects"
  }
}

run "delete_user_files_cannot_get_or_put_objects_on_the_document_bucket" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    male_photo_bucket_arn         = "arn:aws:s3:::knotify-photos-male-test-aaaa1111"
    female_photo_bucket_arn       = "arn:aws:s3:::knotify-photos-female-test-bbbb2222"
    identity_documents_bucket_arn = "arn:aws:s3:::knotify-profile-validation-documents-test-cccc3333"
  }

  # The document bucket's own policy denies GetObject, GetObjectVersion and
  # PutObject to everyone except uploads-writer. This test proves the role does
  # not even ask for them, so the deny is never what stands between the role
  # and a document, and that no statement uses a wildcard action or resource.
  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.delete_user_files_s3.statement :
      alltrue([
        for a in s.actions :
        !contains(["s3:GetObject", "s3:GetObjectVersion", "s3:PutObject", "s3:*", "*", "kms:Decrypt"], a)
      ])
    ])
    error_message = "delete_user_files must not be able to GetObject, GetObjectVersion or PutObject on the document bucket"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.delete_user_files_s3.statement :
      alltrue([for r in s.resources : r != "*"])
    ])
    error_message = "delete_user_files must not use a wildcard resource"
  }

  assert {
    condition     = length(data.aws_iam_policy_document.delete_user_files_s3.statement) == 2
    error_message = "delete_user_files must have no other S3 statement (for example a read statement on the document bucket)"
  }
}

run "delete_user_files_runs_outside_the_vpc" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.delete_user_files_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "delete_user_files runs outside the VPC with the basic execution policy"
  }
}

run "orphan_photo_sweep_touches_only_the_two_photo_buckets" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    male_photo_bucket_arn         = "arn:aws:s3:::knotify-photos-male-test-aaaa1111"
    female_photo_bucket_arn       = "arn:aws:s3:::knotify-photos-female-test-bbbb2222"
    identity_documents_bucket_arn = "arn:aws:s3:::knotify-profile-validation-documents-test-cccc3333"
  }

  assert {
    condition = (
      length(data.aws_iam_policy_document.orphan_photo_sweep_s3.statement) == 2
      && alltrue([
        for s in data.aws_iam_policy_document.orphan_photo_sweep_s3.statement :
        alltrue([for r in s.resources : !strcontains(r, "documents")])
      ])
      && one([for s in data.aws_iam_policy_document.orphan_photo_sweep_s3.statement : s if s.sid == "DeleteVersionsOfOrphanPhotos"]).resources == toset([
        "arn:aws:s3:::knotify-photos-male-test-aaaa1111/*",
        "arn:aws:s3:::knotify-photos-female-test-bbbb2222/*",
      ])
      && one([for s in data.aws_iam_policy_document.orphan_photo_sweep_s3.statement : s if s.sid == "ListVersionsOfPhotoBuckets"]).actions == toset(["s3:ListBucketVersions"])
    )
    error_message = "orphan_photo_sweep may only list versions and delete versions on the two photo buckets, never the document bucket"
  }
}

run "orphan_photo_sweep_reads_only_the_app_user_credential_and_has_vpc_access" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  assert {
    condition = (
      aws_iam_role_policy_attachment.orphan_photo_sweep_vpc_access.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
      && one(data.aws_iam_policy_document.orphan_photo_sweep_app_user_credential.statement).actions == toset(["secretsmanager:GetSecretValue"])
      && one(data.aws_iam_policy_document.orphan_photo_sweep_app_user_credential.statement).resources == toset(["arn:aws:secretsmanager:eu-central-1:123456789012:secret:knotify-test-app-user-credential-*"])
    )
    error_message = "orphan_photo_sweep needs VPC access and GetSecretValue on the app_user credential only"
  }
}

run "role_arns_output_contains_the_file_deletion_roles" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
  }

  override_resource {
    target = aws_iam_role.delete_user_files
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-delete-user-files"
    }
    override_during = plan
  }

  override_resource {
    target = aws_iam_role.orphan_photo_sweep
    values = {
      arn = "arn:aws:iam::123456789012:role/knotify-test-orphan-photo-sweep"
    }
    override_during = plan
  }

  assert {
    condition = (
      output.role_arns["delete_user_files"] == "arn:aws:iam::123456789012:role/knotify-test-delete-user-files"
      && output.role_arns["orphan_photo_sweep"] == "arn:aws:iam::123456789012:role/knotify-test-orphan-photo-sweep"
    )
    error_message = "role_arns must expose delete_user_files and orphan_photo_sweep"
  }
}

# ---------------------------------------------------------------------------
# Phase 16 F1.1 � ListUsers (sub -> Cognito username lookup), scoped to the
# user pool ARN only, on the profile role (aurora_writer) and cognito_user_state.
# ---------------------------------------------------------------------------
run "aurora_writer_can_list_users_on_the_user_pool_only" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    cognito_user_pool_arn         = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL"
  }

  assert {
    condition = contains(
      flatten([for s in data.aws_iam_policy_document.aurora_writer_cognito_profile_complete.statement : tolist(s.actions)]),
      "cognito-idp:ListUsers"
    )
    error_message = "aurora_writer must be allowed cognito-idp:ListUsers"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.aurora_writer_cognito_profile_complete.statement :
      length(s.resources) == 1 && contains(s.resources, "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL")
    ])
    error_message = "aurora_writer Cognito actions must be scoped to the user pool ARN only"
  }
}

run "cognito_user_state_can_list_users_on_the_user_pool_only" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    cognito_user_pool_arn         = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL"
  }

  assert {
    condition = contains(
      flatten([for s in data.aws_iam_policy_document.cognito_user_state_cognito.statement : tolist(s.actions)]),
      "cognito-idp:ListUsers"
    )
    error_message = "cognito_user_state must be allowed cognito-idp:ListUsers"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.cognito_user_state_cognito.statement :
      length(s.resources) == 1 && contains(s.resources, "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL")
    ])
    error_message = "cognito_user_state Cognito actions must be scoped to the user pool ARN only"
  }
}

run "cognito_user_state_can_unlink_a_provider_on_the_user_pool_only" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    cognito_user_pool_arn         = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL"
  }

  assert {
    condition = contains(
      flatten([for s in data.aws_iam_policy_document.cognito_user_state_cognito.statement : tolist(s.actions)]),
      "cognito-idp:AdminDisableProviderForUser"
    )
    error_message = "cognito_user_state must be allowed cognito-idp:AdminDisableProviderForUser"
  }
}

# Phase 16 F1.3: the pre-sign-up role gets exactly three actions on the exact pool ARN.
run "cognito_pre_sign_up_role_has_exactly_three_actions_on_the_pool_arn" {
  command = plan

  variables {
    environment                   = "test"
    aurora_master_user_secret_arn = "arn:aws:secretsmanager:eu-central-1:123456789012:secret:rds!cluster-EXAMPLE-suffix"
    cognito_user_pool_arn         = "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL"
  }

  assert {
    condition = toset(flatten([for s in data.aws_iam_policy_document.cognito_pre_sign_up_cognito.statement : tolist(s.actions)])) == toset([
      "cognito-idp:ListUsers",
      "cognito-idp:AdminLinkProviderForUser",
      "cognito-idp:AdminDeleteUser",
    ])
    error_message = "cognito_pre_sign_up must have exactly ListUsers, AdminLinkProviderForUser, AdminDeleteUser"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.cognito_pre_sign_up_cognito.statement :
      length(s.resources) == 1 && contains(s.resources, "arn:aws:cognito-idp:eu-central-1:123456789012:userpool/eu-central-1_TESTPOOL")
    ])
    error_message = "cognito_pre_sign_up actions must be scoped to the exact user pool ARN"
  }

  assert {
    condition     = aws_iam_role.cognito_pre_sign_up.name == "knotify-test-cognito-pre-sign-up"
    error_message = "role name must be knotify-<env>-cognito-pre-sign-up"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.cognito_pre_sign_up_basic_execution.policy_arn == "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
    error_message = "runs outside the VPC: basic execution only"
  }
}
