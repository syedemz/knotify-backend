# identity_documents module tests — story 16.F3.1 (command = plan, hermetic)

mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = {
      partition  = "aws"
      dns_suffix = "amazonaws.com"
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
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

mock_provider "random" {}

variables {
  environment = "test"
}

override_resource {
  target = random_id.suffix
  values = {
    hex = "abcd1234"
  }
  override_during = plan
}

run "bucket_name_is_lower_case_and_dedicated" {
  command = plan

  assert {
    condition     = aws_s3_bucket.documents.bucket == "knotify-profile-validation-documents-test-abcd1234"
    error_message = "Bucket must be named knotify-profile-validation-documents-<env>-<suffix>"
  }

  assert {
    condition     = aws_s3_bucket.documents.bucket == lower(aws_s3_bucket.documents.bucket)
    error_message = "S3 bucket names must be lower case"
  }
}

run "public_access_fully_blocked" {
  command = plan

  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.documents.block_public_acls,
      aws_s3_bucket_public_access_block.documents.block_public_policy,
      aws_s3_bucket_public_access_block.documents.ignore_public_acls,
      aws_s3_bucket_public_access_block.documents.restrict_public_buckets,
    ])
    error_message = "All four public-access-block flags must be true"
  }
}

run "encrypted_with_own_kms_key" {
  command = plan

  assert {
    condition     = one(aws_s3_bucket_server_side_encryption_configuration.documents.rule).apply_server_side_encryption_by_default[0].sse_algorithm == "aws:kms"
    error_message = "Bucket must use SSE-KMS, not AES256"
  }

  assert {
    condition     = aws_kms_key.documents.enable_key_rotation == true
    error_message = "KMS key rotation must be enabled"
  }
}

run "versioning_and_lifecycle" {
  command = plan

  assert {
    condition     = aws_s3_bucket_versioning.documents.versioning_configuration[0].status == "Enabled"
    error_message = "Versioning must be enabled"
  }

  assert {
    condition = anytrue([
      for r in aws_s3_bucket_lifecycle_configuration.documents.rule :
      r.id == "expire-incoming" && one(r.expiration).days == 1 && one(r.filter).prefix == "Incoming/"
    ])
    error_message = "Incoming/ must expire after 1 day"
  }

  assert {
    condition = anytrue([
      for r in aws_s3_bucket_lifecycle_configuration.documents.rule :
      r.id == "expire-noncurrent" && one(r.noncurrent_version_expiration).noncurrent_days == 1
    ])
    error_message = "Noncurrent versions must expire after 1 day"
  }
}

# No CloudFront resource or service principal anywhere in the module source, and
# the bucket policy has no Allow statement at all (only Deny statements).
run "no_cloudfront_statement_in_bucket_policy" {
  command = plan

  assert {
    condition     = !strcontains(file("${path.module}/main.tf"), "cloudfront.amazonaws.com") && !strcontains(file("${path.module}/main.tf"), "aws_cloudfront")
    error_message = "The document bucket must not be connected to CloudFront"
  }

  assert {
    condition     = length([for s in data.aws_iam_policy_document.bucket.statement : s if s.effect == "Allow"]) == 0
    error_message = "Bucket policy must contain no Allow statement"
  }
}

run "only_the_uploads_role_may_touch_objects_and_tls_is_required" {
  command = plan

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.bucket.statement :
      s.sid == "DenyNonTls" && s.effect == "Deny" && one(s.condition).variable == "aws:SecureTransport"
    ])
    error_message = "Bucket policy must deny non-TLS requests"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.bucket.statement :
      s.sid == "DenyObjectAccessExceptUploads" && one(s.condition).test == "ArnNotLike" && contains(one(s.condition).values, "arn:aws:iam::123456789012:role/knotify-test-uploads-writer")
    ])
    error_message = "Only the knotify-<env>-uploads-writer role may read or write objects"
  }
}
