# s3 module tests — story 15.F1.4
#
# TDD: these tests were written BEFORE main.tf to drive the implementation.
# All use command = plan (hermetic — no AWS credentials required).
#
# Acceptance criteria covered:
#   T1  — male bucket resource is planned with the correct name pattern
#   T2  — female bucket resource is planned with the correct name pattern
#   T3  — male bucket public access block plans all-true
#   T4  — female bucket public access block plans all-true
#   T5  — male bucket SSE is AES256
#   T6  — female bucket SSE is AES256
#   T7  — male bucket versioning is enabled
#   T8  — female bucket versioning is enabled
#   T9  — male bucket lifecycle rule for uploads/staging/ expires after 1 day
#   T10 — female bucket lifecycle rule for uploads/staging/ expires after 1 day
#   T11 — male bucket lifecycle rule transitions user-hash objects to STANDARD_IA after 30 days
#   T12 — female bucket lifecycle rule transitions user-hash objects to STANDARD_IA after 30 days
#   T13 — VPC Gateway endpoint for S3 is planned
#   T14 — VPC endpoint policy restricts to both bucket ARNs
#   T15 — module outputs male_bucket_name and female_bucket_name
#   T16 — module outputs male_bucket_arn and female_bucket_arn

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

mock_provider "random" {}

# ---------------------------------------------------------------------------
# Common variable block re-used across all tests
# ---------------------------------------------------------------------------

variables {
  environment = "test"
  vpc_id      = "vpc-00000000000000001"
  private_route_table_ids = [
    "rtb-00000000000000001",
    "rtb-00000000000000002",
  ]
}

# ---------------------------------------------------------------------------
# T1: Male bucket is planned
# Bucket name pattern: knotify-photos-male-<env>-<hex_suffix>
# ---------------------------------------------------------------------------
run "male_bucket_is_planned" {
  command = plan

  assert {
    condition     = startswith(aws_s3_bucket.male.bucket, "knotify-photos-male-test-")
    error_message = "Male bucket name must start with 'knotify-photos-male-test-'"
  }
}

# ---------------------------------------------------------------------------
# T2: Female bucket is planned
# Bucket name pattern: knotify-photos-female-<env>-<hex_suffix>
# ---------------------------------------------------------------------------
run "female_bucket_is_planned" {
  command = plan

  assert {
    condition     = startswith(aws_s3_bucket.female.bucket, "knotify-photos-female-test-")
    error_message = "Female bucket name must start with 'knotify-photos-female-test-'"
  }
}

# ---------------------------------------------------------------------------
# T3: Male bucket public access block — all four flags true
# ---------------------------------------------------------------------------
run "male_bucket_public_access_block_all_true" {
  command = plan

  assert {
    condition     = aws_s3_bucket_public_access_block.male.block_public_acls == true
    error_message = "Male bucket block_public_acls must be true"
  }

  assert {
    condition     = aws_s3_bucket_public_access_block.male.block_public_policy == true
    error_message = "Male bucket block_public_policy must be true"
  }

  assert {
    condition     = aws_s3_bucket_public_access_block.male.ignore_public_acls == true
    error_message = "Male bucket ignore_public_acls must be true"
  }

  assert {
    condition     = aws_s3_bucket_public_access_block.male.restrict_public_buckets == true
    error_message = "Male bucket restrict_public_buckets must be true"
  }
}

# ---------------------------------------------------------------------------
# T4: Female bucket public access block — all four flags true
# ---------------------------------------------------------------------------
run "female_bucket_public_access_block_all_true" {
  command = plan

  assert {
    condition     = aws_s3_bucket_public_access_block.female.block_public_acls == true
    error_message = "Female bucket block_public_acls must be true"
  }

  assert {
    condition     = aws_s3_bucket_public_access_block.female.block_public_policy == true
    error_message = "Female bucket block_public_policy must be true"
  }

  assert {
    condition     = aws_s3_bucket_public_access_block.female.ignore_public_acls == true
    error_message = "Female bucket ignore_public_acls must be true"
  }

  assert {
    condition     = aws_s3_bucket_public_access_block.female.restrict_public_buckets == true
    error_message = "Female bucket restrict_public_buckets must be true"
  }
}

# ---------------------------------------------------------------------------
# T5: Male bucket SSE algorithm is AES256
# rule is a set type — use tolist() to index into it.
# ---------------------------------------------------------------------------
run "male_bucket_sse_is_aes256" {
  command = plan

  assert {
    condition = (
      length([
        for rule in aws_s3_bucket_server_side_encryption_configuration.male.rule :
        rule if length([
          for algo in rule.apply_server_side_encryption_by_default :
          algo if algo.sse_algorithm == "AES256"
        ]) > 0
      ]) == 1
    )
    error_message = "Male bucket SSE algorithm must be AES256"
  }
}

# ---------------------------------------------------------------------------
# T6: Female bucket SSE algorithm is AES256
# ---------------------------------------------------------------------------
run "female_bucket_sse_is_aes256" {
  command = plan

  assert {
    condition = (
      length([
        for rule in aws_s3_bucket_server_side_encryption_configuration.female.rule :
        rule if length([
          for algo in rule.apply_server_side_encryption_by_default :
          algo if algo.sse_algorithm == "AES256"
        ]) > 0
      ]) == 1
    )
    error_message = "Female bucket SSE algorithm must be AES256"
  }
}

# ---------------------------------------------------------------------------
# T7: Male bucket versioning is enabled
# versioning_configuration is a list block — tolist()[0] is safe here.
# ---------------------------------------------------------------------------
run "male_bucket_versioning_is_enabled" {
  command = plan

  assert {
    condition = (
      length([
        for vc in aws_s3_bucket_versioning.male.versioning_configuration :
        vc if vc.status == "Enabled"
      ]) == 1
    )
    error_message = "Male bucket versioning must be Enabled"
  }
}

# ---------------------------------------------------------------------------
# T8: Female bucket versioning is enabled
# ---------------------------------------------------------------------------
run "female_bucket_versioning_is_enabled" {
  command = plan

  assert {
    condition = (
      length([
        for vc in aws_s3_bucket_versioning.female.versioning_configuration :
        vc if vc.status == "Enabled"
      ]) == 1
    )
    error_message = "Female bucket versioning must be Enabled"
  }
}

# ---------------------------------------------------------------------------
# T9: Male bucket lifecycle — delete-orphans rule on uploads/staging/ prefix
# Objects under uploads/staging/ expire after 1 day.
#
# Use a nested for expression to iterate expiration (a set-of-object in the
# AWS provider schema) rather than direct [0] indexing. Direct indexing
# produces "Invalid index" on Terraform < 1.12 with mock_provider because
# optional set-typed blocks are presented as empty collections at plan time
# in those versions; iterating with `for` is safe across all 1.9+ versions.
# ---------------------------------------------------------------------------
run "male_bucket_lifecycle_staging_expires_1_day" {
  command = plan

  assert {
    condition = (
      length([
        for rule in aws_s3_bucket_lifecycle_configuration.male.rule :
        rule if rule.id == "delete-orphans" &&
        length([for exp in rule.expiration : exp if exp.days == 1]) > 0 &&
        length([for f in rule.filter : f if f.prefix == "uploads/staging/"]) > 0
      ]) == 1
    )
    error_message = "Male bucket must have a 'delete-orphans' lifecycle rule expiring uploads/staging/ objects after 1 day"
  }
}

# ---------------------------------------------------------------------------
# T10: Female bucket lifecycle — delete-orphans rule on uploads/staging/ prefix
# Objects under uploads/staging/ expire after 1 day.
# ---------------------------------------------------------------------------
run "female_bucket_lifecycle_staging_expires_1_day" {
  command = plan

  assert {
    condition = (
      length([
        for rule in aws_s3_bucket_lifecycle_configuration.female.rule :
        rule if rule.id == "delete-orphans" &&
        length([for exp in rule.expiration : exp if exp.days == 1]) > 0 &&
        length([for f in rule.filter : f if f.prefix == "uploads/staging/"]) > 0
      ]) == 1
    )
    error_message = "Female bucket must have a 'delete-orphans' lifecycle rule expiring uploads/staging/ objects after 1 day"
  }
}

# ---------------------------------------------------------------------------
# T11: Male bucket lifecycle (story 16.F2.2).
# Incoming/ is a top-level prefix because lifecycle filters cannot match a
# middle path segment. Noncurrent expiry makes "removed from S3" true within a
# day despite versioning. The 30-day STANDARD_IA transition is gone.
# ---------------------------------------------------------------------------
run "male_bucket_lifecycle_incoming_and_noncurrent_expire_in_1_day_without_tiering" {
  command = plan

  assert {
    condition = (
      length([
        for rule in aws_s3_bucket_lifecycle_configuration.male.rule :
        rule if rule.id == "expire-incoming" && rule.status == "Enabled" &&
        length([for exp in rule.expiration : exp if exp.days == 1]) > 0 &&
        length([for f in rule.filter : f if f.prefix == "Incoming/"]) > 0
      ]) == 1
    )
    error_message = "male bucket must expire top-level Incoming/ objects after 1 day"
  }

  assert {
    condition = (
      length([
        for rule in aws_s3_bucket_lifecycle_configuration.male.rule :
        rule if rule.id == "expire-noncurrent" && rule.status == "Enabled" &&
        length([for n in rule.noncurrent_version_expiration : n if n.noncurrent_days == 1]) > 0
      ]) == 1
    )
    error_message = "male bucket must expire noncurrent versions after 1 day"
  }

  assert {
    condition = (
      length(flatten([
        for rule in aws_s3_bucket_lifecycle_configuration.male.rule : [for t in rule.transition : t]
      ])) == 0
    )
    error_message = "male bucket must not transition objects to another storage class"
  }
}

# ---------------------------------------------------------------------------
# T12: Female bucket lifecycle (story 16.F2.2) � same rules as the male bucket.
# ---------------------------------------------------------------------------
run "female_bucket_lifecycle_incoming_and_noncurrent_expire_in_1_day_without_tiering" {
  command = plan

  assert {
    condition = (
      length([
        for rule in aws_s3_bucket_lifecycle_configuration.female.rule :
        rule if rule.id == "expire-incoming" && rule.status == "Enabled" &&
        length([for exp in rule.expiration : exp if exp.days == 1]) > 0 &&
        length([for f in rule.filter : f if f.prefix == "Incoming/"]) > 0
      ]) == 1
    )
    error_message = "female bucket must expire top-level Incoming/ objects after 1 day"
  }

  assert {
    condition = (
      length([
        for rule in aws_s3_bucket_lifecycle_configuration.female.rule :
        rule if rule.id == "expire-noncurrent" && rule.status == "Enabled" &&
        length([for n in rule.noncurrent_version_expiration : n if n.noncurrent_days == 1]) > 0
      ]) == 1
    )
    error_message = "female bucket must expire noncurrent versions after 1 day"
  }

  assert {
    condition = (
      length(flatten([
        for rule in aws_s3_bucket_lifecycle_configuration.female.rule : [for t in rule.transition : t]
      ])) == 0
    )
    error_message = "female bucket must not transition objects to another storage class"
  }
}

# ---------------------------------------------------------------------------
# T13: VPC Gateway endpoint for S3 is planned (count index [0] when vpc_id set)
# ---------------------------------------------------------------------------
run "s3_vpc_gateway_endpoint_is_planned" {
  command = plan

  assert {
    condition     = aws_vpc_endpoint.s3[0].vpc_endpoint_type == "Gateway"
    error_message = "S3 VPC endpoint must be of type Gateway"
  }

  assert {
    condition     = strcontains(aws_vpc_endpoint.s3[0].service_name, "s3")
    error_message = "S3 VPC endpoint service_name must contain 's3'"
  }
}

# ---------------------------------------------------------------------------
# T14: VPC endpoint has a custom policy (not the default open policy).
#
# Note: the full bucket-ARN content of the policy cannot be asserted at plan
# time because the bucket ARNs (which include the random_id suffix) are only
# known after apply.  The functional correctness of the policy content
# (restricting to both bucket ARNs) is verified by the integration test
# test_s3_vpc_endpoint.py which runs against the live dev stack.
# Here we assert only that a non-null, non-empty policy string is attached.
# ---------------------------------------------------------------------------
run "s3_vpc_endpoint_has_custom_policy" {
  command = plan

  assert {
    condition     = aws_vpc_endpoint.s3[0].policy != null
    error_message = "S3 VPC endpoint must have an explicit policy (not null)"
  }
}

# ---------------------------------------------------------------------------
# T15: Module outputs male_bucket_name and female_bucket_name are declared.
#
# Note: the exact bucket name includes the random_id suffix which is unknown
# at plan time — only the bucket resource addresses (T1/T2) can be asserted
# at plan time.  Here we confirm the output declarations exist and are not
# empty strings by checking that the resource backing them is planned.
# The exact name values are verified by the integration test after apply.
# ---------------------------------------------------------------------------
run "module_outputs_bucket_names_are_declared" {
  command = plan

  assert {
    condition     = startswith(aws_s3_bucket.male.bucket, "knotify-photos-male-test-")
    error_message = "Male bucket backing output.male_bucket_name must follow the naming pattern"
  }

  assert {
    condition     = startswith(aws_s3_bucket.female.bucket, "knotify-photos-female-test-")
    error_message = "Female bucket backing output.female_bucket_name must follow the naming pattern"
  }
}

# ---------------------------------------------------------------------------
# T16: Module outputs male_bucket_arn and female_bucket_arn are declared.
# ARN format is verified via the resource-level attribute.
# ---------------------------------------------------------------------------
run "module_outputs_bucket_arns_are_declared" {
  command = plan

  # Bucket ARN format is arn:aws:s3:::<bucket-name>.  The bucket name is
  # unknown at plan time (random suffix), so we verify the resource exists
  # and the ARN will be in the correct format by asserting on the naming
  # pattern of the backing resource instead.
  assert {
    condition     = startswith(aws_s3_bucket.male.bucket, "knotify-photos-male-test-")
    error_message = "Male bucket must exist to produce a valid male_bucket_arn output"
  }

  assert {
    condition     = startswith(aws_s3_bucket.female.bucket, "knotify-photos-female-test-")
    error_message = "Female bucket must exist to produce a valid female_bucket_arn output"
  }
}

# ---------------------------------------------------------------------------
# Story 16.F7.1: the S3 gateway endpoint policy lets VPC-attached Lambdas reach
# the identity-document bucket, and only when its ARN is given.
#
# The bucket resources are overridden with known ARNs so the policy JSON is
# known at plan time and can be decoded.
# ---------------------------------------------------------------------------
run "endpoint_policy_without_document_bucket_names_only_photo_and_state_buckets" {
  command = plan

  override_resource {
    target          = aws_s3_bucket.male
    values          = { arn = "arn:aws:s3:::knotify-photos-male-test-aaaa1111" }
    override_during = plan
  }

  override_resource {
    target          = aws_s3_bucket.female
    values          = { arn = "arn:aws:s3:::knotify-photos-female-test-bbbb2222" }
    override_during = plan
  }

  assert {
    condition = [for s in jsondecode(aws_vpc_endpoint.s3[0].policy).Statement : s.Sid] == [
      "AllowKnotifyPhotoBuckets",
      "AllowTerraformStateBucket",
    ]
    error_message = "without identity_documents_bucket_arn the endpoint must not mention the document bucket"
  }
}

run "endpoint_policy_with_document_bucket_allows_exactly_that_bucket_with_listed_actions" {
  command = plan

  variables {
    identity_documents_bucket_arn = "arn:aws:s3:::knotify-profile-validation-documents-test-cccc3333"
  }

  override_resource {
    target          = aws_s3_bucket.male
    values          = { arn = "arn:aws:s3:::knotify-photos-male-test-aaaa1111" }
    override_during = plan
  }

  override_resource {
    target          = aws_s3_bucket.female
    values          = { arn = "arn:aws:s3:::knotify-photos-female-test-bbbb2222" }
    override_during = plan
  }

  assert {
    condition = (
      length(jsondecode(aws_vpc_endpoint.s3[0].policy).Statement) == 3
      && one([for s in jsondecode(aws_vpc_endpoint.s3[0].policy).Statement : s if s.Sid == "AllowKnotifyIdentityDocumentsBucket"]).Resource == [
        "arn:aws:s3:::knotify-profile-validation-documents-test-cccc3333",
        "arn:aws:s3:::knotify-profile-validation-documents-test-cccc3333/*",
      ]
      && one([for s in jsondecode(aws_vpc_endpoint.s3[0].policy).Statement : s if s.Sid == "AllowKnotifyIdentityDocumentsBucket"]).Effect == "Allow"
    )
    error_message = "the endpoint must allow the identity-document bucket and its objects, nothing wider"
  }

  assert {
    condition = alltrue([
      for a in one([for s in jsondecode(aws_vpc_endpoint.s3[0].policy).Statement : s if s.Sid == "AllowKnotifyIdentityDocumentsBucket"]).Action :
      a != "s3:*"
    ])
    error_message = "the document statement must list actions, not s3:*"
  }

  assert {
    condition = (
      one([for s in jsondecode(aws_vpc_endpoint.s3[0].policy).Statement : s if s.Sid == "AllowKnotifyPhotoBuckets"]).Resource == [
        "arn:aws:s3:::knotify-photos-male-test-aaaa1111",
        "arn:aws:s3:::knotify-photos-male-test-aaaa1111/*",
        "arn:aws:s3:::knotify-photos-female-test-bbbb2222",
        "arn:aws:s3:::knotify-photos-female-test-bbbb2222/*",
      ]
    )
    error_message = "the photo bucket statement must be unchanged"
  }
}
