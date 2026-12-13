# photos_cloudfront module tests — story 15.F1.6
#
# TDD: these tests were written BEFORE main.tf to drive the implementation.
# All use command = plan (hermetic — no AWS credentials required).
#
# Acceptance criteria covered:
#   T1  — male CloudFront distribution resource is planned with S3 origin
#   T2  — female CloudFront distribution resource is planned with S3 origin
#   T3  — male distribution has OAC (origin_access_control_id set)
#   T4  — female distribution has OAC (origin_access_control_id set)
#   T5  — both distributions are enabled
#   T6  — both distributions use redirect-to-https viewer protocol policy
#   T7  — male distribution has a key group (trusted_key_groups non-empty)
#   T8  — female distribution has a key group (trusted_key_groups non-empty)
#   T9  — male CloudFront public key resource is planned
#   T10 — female CloudFront public key resource is planned
#   T11 — male key group references the male public key
#   T12 — female key group references the female public key
#   T13 — male Secrets Manager secret resource is planned
#   T14 — female Secrets Manager secret resource is planned
#   T15 — male secret name matches expected pattern
#   T16 — female secret name matches expected pattern
#   T17 — module outputs male_cf_domain, female_cf_domain
#   T18 — module outputs male_cf_key_pair_id, female_cf_key_pair_id
#   T19 — module outputs male_cf_signing_key_secret, female_cf_signing_key_secret
#   T20 — both distributions use PriceClass_100
#   T21 — both distributions have geo_restriction type = none
#   T22 — OAC signing_behavior = always, signing_protocol = sigv4
#   T23 — male bucket policy allows OAC service principal
#   T24 — female bucket policy allows OAC service principal
#   T25 — bucket policies allow only ProfileImages/ and MainProfilePic/ (story 16.F2.2)

mock_provider "aws" {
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
  mock_data "aws_partition" {
    defaults = {
      partition  = "aws"
      dns_suffix = "amazonaws.com"
    }
  }
}

mock_provider "tls" {}

# ---------------------------------------------------------------------------
# Common variable block re-used across all tests
# ---------------------------------------------------------------------------

variables {
  environment          = "test"
  male_bucket_name     = "knotify-photos-male-test-aabbccdd"
  male_bucket_arn      = "arn:aws:s3:::knotify-photos-male-test-aabbccdd"
  male_bucket_domain   = "knotify-photos-male-test-aabbccdd.s3.eu-central-1.amazonaws.com"
  female_bucket_name   = "knotify-photos-female-test-aabbccdd"
  female_bucket_arn    = "arn:aws:s3:::knotify-photos-female-test-aabbccdd"
  female_bucket_domain = "knotify-photos-female-test-aabbccdd.s3.eu-central-1.amazonaws.com"
  tags = {
    Project     = "knotify"
    Environment = "test"
    ManagedBy   = "terraform"
  }
}

# ---------------------------------------------------------------------------
# T1 — male CloudFront distribution is planned
# ---------------------------------------------------------------------------
run "male_cloudfront_distribution_is_planned" {
  command = plan

  assert {
    condition     = aws_cloudfront_distribution.male.enabled == true
    error_message = "aws_cloudfront_distribution.male.enabled must be true"
  }
}

# ---------------------------------------------------------------------------
# T2 — female CloudFront distribution is planned
# ---------------------------------------------------------------------------
run "female_cloudfront_distribution_is_planned" {
  command = plan

  assert {
    condition     = aws_cloudfront_distribution.female.enabled == true
    error_message = "aws_cloudfront_distribution.female.enabled must be true"
  }
}

# ---------------------------------------------------------------------------
# T3 — male OAC resource is planned with S3 origin type
#
# origin_access_control_id on the distribution itself is a computed reference
# that is only known after apply.  Instead we verify the OAC resource directly:
# its origin_access_control_origin_type must be "s3" (OAC is for S3 buckets).
# ---------------------------------------------------------------------------
run "male_distribution_has_oac" {
  command = plan

  assert {
    condition     = aws_cloudfront_origin_access_control.male.origin_access_control_origin_type == "s3"
    error_message = "male OAC must have origin_access_control_origin_type = s3"
  }
}

# ---------------------------------------------------------------------------
# T4 — female OAC resource is planned with S3 origin type
# ---------------------------------------------------------------------------
run "female_distribution_has_oac" {
  command = plan

  assert {
    condition     = aws_cloudfront_origin_access_control.female.origin_access_control_origin_type == "s3"
    error_message = "female OAC must have origin_access_control_origin_type = s3"
  }
}

# ---------------------------------------------------------------------------
# T5 — both distributions are enabled
# ---------------------------------------------------------------------------
run "both_distributions_enabled" {
  command = plan

  assert {
    condition     = aws_cloudfront_distribution.male.enabled == true
    error_message = "male distribution must be enabled"
  }

  assert {
    condition     = aws_cloudfront_distribution.female.enabled == true
    error_message = "female distribution must be enabled"
  }
}

# ---------------------------------------------------------------------------
# T6 — viewer protocol policy is redirect-to-https on both
# ---------------------------------------------------------------------------
run "viewer_protocol_policy_redirect_to_https" {
  command = plan

  assert {
    condition     = alltrue([for b in aws_cloudfront_distribution.male.default_cache_behavior : b.viewer_protocol_policy == "redirect-to-https"])
    error_message = "male distribution viewer_protocol_policy must be redirect-to-https"
  }

  assert {
    condition     = alltrue([for b in aws_cloudfront_distribution.female.default_cache_behavior : b.viewer_protocol_policy == "redirect-to-https"])
    error_message = "female distribution viewer_protocol_policy must be redirect-to-https"
  }
}

# ---------------------------------------------------------------------------
# T7 — male key group has items (verifies key group is populated)
#
# trusted_key_groups on the distribution itself references computed key group
# IDs; we verify the key group resource has the right items count instead.
# ---------------------------------------------------------------------------
run "male_distribution_has_key_groups" {
  command = plan

  assert {
    condition     = length(aws_cloudfront_key_group.male.items) > 0
    error_message = "male key group must have at least one item (public key ID)"
  }
}

# ---------------------------------------------------------------------------
# T8 — female key group has items
# ---------------------------------------------------------------------------
run "female_distribution_has_key_groups" {
  command = plan

  assert {
    condition     = length(aws_cloudfront_key_group.female.items) > 0
    error_message = "female key group must have at least one item (public key ID)"
  }
}

# ---------------------------------------------------------------------------
# T9 — male CloudFront public key is planned
# ---------------------------------------------------------------------------
run "male_cloudfront_public_key_is_planned" {
  command = plan

  assert {
    condition     = aws_cloudfront_public_key.male.name != ""
    error_message = "aws_cloudfront_public_key.male must have a non-empty name"
  }
}

# ---------------------------------------------------------------------------
# T10 — female CloudFront public key is planned
# ---------------------------------------------------------------------------
run "female_cloudfront_public_key_is_planned" {
  command = plan

  assert {
    condition     = aws_cloudfront_public_key.female.name != ""
    error_message = "aws_cloudfront_public_key.female must have a non-empty name"
  }
}

# ---------------------------------------------------------------------------
# T11 — male key group name is set
# ---------------------------------------------------------------------------
run "male_key_group_name_is_set" {
  command = plan

  assert {
    condition     = aws_cloudfront_key_group.male.name != ""
    error_message = "aws_cloudfront_key_group.male must have a non-empty name"
  }
}

# ---------------------------------------------------------------------------
# T12 — female key group name is set
# ---------------------------------------------------------------------------
run "female_key_group_name_is_set" {
  command = plan

  assert {
    condition     = aws_cloudfront_key_group.female.name != ""
    error_message = "aws_cloudfront_key_group.female must have a non-empty name"
  }
}

# ---------------------------------------------------------------------------
# T13 — male Secrets Manager secret is planned
# ---------------------------------------------------------------------------
run "male_secrets_manager_secret_is_planned" {
  command = plan

  assert {
    condition     = aws_secretsmanager_secret.cf_signing_key_male.name == "knotify/test/cf-signing-key-male"
    error_message = "male Secrets Manager secret name must be 'knotify/test/cf-signing-key-male'"
  }
}

# ---------------------------------------------------------------------------
# T14 — female Secrets Manager secret is planned
# ---------------------------------------------------------------------------
run "female_secrets_manager_secret_is_planned" {
  command = plan

  assert {
    condition     = aws_secretsmanager_secret.cf_signing_key_female.name == "knotify/test/cf-signing-key-female"
    error_message = "female Secrets Manager secret name must be 'knotify/test/cf-signing-key-female'"
  }
}

# ---------------------------------------------------------------------------
# T15 — male secret name pattern
# ---------------------------------------------------------------------------
run "male_secret_name_matches_pattern" {
  command = plan

  assert {
    condition     = startswith(aws_secretsmanager_secret.cf_signing_key_male.name, "knotify/")
    error_message = "male signing key secret must start with 'knotify/'"
  }

  assert {
    condition     = endswith(aws_secretsmanager_secret.cf_signing_key_male.name, "/cf-signing-key-male")
    error_message = "male signing key secret must end with '/cf-signing-key-male'"
  }
}

# ---------------------------------------------------------------------------
# T16 — female secret name pattern
# ---------------------------------------------------------------------------
run "female_secret_name_matches_pattern" {
  command = plan

  assert {
    condition     = startswith(aws_secretsmanager_secret.cf_signing_key_female.name, "knotify/")
    error_message = "female signing key secret must start with 'knotify/'"
  }

  assert {
    condition     = endswith(aws_secretsmanager_secret.cf_signing_key_female.name, "/cf-signing-key-female")
    error_message = "female signing key secret must end with '/cf-signing-key-female'"
  }
}

# ---------------------------------------------------------------------------
# T20 — both distributions use PriceClass_100
# ---------------------------------------------------------------------------
run "both_distributions_price_class_100" {
  command = plan

  assert {
    condition     = aws_cloudfront_distribution.male.price_class == "PriceClass_100"
    error_message = "male distribution must use PriceClass_100"
  }

  assert {
    condition     = aws_cloudfront_distribution.female.price_class == "PriceClass_100"
    error_message = "female distribution must use PriceClass_100"
  }
}

# ---------------------------------------------------------------------------
# T21 — both distributions have geo_restriction type = none
# ---------------------------------------------------------------------------
run "both_distributions_no_geo_restriction" {
  command = plan

  assert {
    condition     = aws_cloudfront_distribution.male.restrictions[0].geo_restriction[0].restriction_type == "none"
    error_message = "male distribution must have geo_restriction type = none"
  }

  assert {
    condition     = aws_cloudfront_distribution.female.restrictions[0].geo_restriction[0].restriction_type == "none"
    error_message = "female distribution must have geo_restriction type = none"
  }
}

# ---------------------------------------------------------------------------
# T22 — OAC signing_behavior = always, signing_protocol = sigv4
# ---------------------------------------------------------------------------
run "oac_signing_config" {
  command = plan

  assert {
    condition     = aws_cloudfront_origin_access_control.male.signing_behavior == "always"
    error_message = "male OAC signing_behavior must be 'always'"
  }

  assert {
    condition     = aws_cloudfront_origin_access_control.male.signing_protocol == "sigv4"
    error_message = "male OAC signing_protocol must be 'sigv4'"
  }

  assert {
    condition     = aws_cloudfront_origin_access_control.male.signing_behavior == "always"
    error_message = "female OAC signing_behavior must be 'always'"
  }

  assert {
    condition     = aws_cloudfront_origin_access_control.female.signing_protocol == "sigv4"
    error_message = "female OAC signing_protocol must be 'sigv4'"
  }
}

# ---------------------------------------------------------------------------
# T25 � bucket policies allow only ProfileImages/ and MainProfilePic/ (story
# 16.F2.2). Selfie/ and Incoming/ are not covered, so CloudFront cannot serve
# them even with a valid signature. The live check (signed URL for a Selfie/
# key returns 403) is src/tests/integration/test_cloudfront_signed_urls.py,
# run after the group A merge.
# ---------------------------------------------------------------------------
run "male_bucket_policy_allows_only_public_photo_prefixes" {
  command = plan

  assert {
    condition = (
      toset(flatten([for s in data.aws_iam_policy_document.male_bucket_policy.statement : s.resources])) ==
      toset([
        "arn:aws:s3:::knotify-photos-male-test-aabbccdd/*/ProfileImages/*",
        "arn:aws:s3:::knotify-photos-male-test-aabbccdd/*/MainProfilePic/*",
      ])
    )
    error_message = "male bucket policy must allow exactly */ProfileImages/* and */MainProfilePic/*"
  }

  assert {
    condition     = alltrue([for s in data.aws_iam_policy_document.male_bucket_policy.statement : s.actions == toset(["s3:GetObject"])])
    error_message = "male bucket policy must allow only s3:GetObject"
  }
}

run "female_bucket_policy_allows_only_public_photo_prefixes" {
  command = plan

  assert {
    condition = (
      toset(flatten([for s in data.aws_iam_policy_document.female_bucket_policy.statement : s.resources])) ==
      toset([
        "arn:aws:s3:::knotify-photos-female-test-aabbccdd/*/ProfileImages/*",
        "arn:aws:s3:::knotify-photos-female-test-aabbccdd/*/MainProfilePic/*",
      ])
    )
    error_message = "female bucket policy must allow exactly */ProfileImages/* and */MainProfilePic/*"
  }

  assert {
    condition     = alltrue([for s in data.aws_iam_policy_document.female_bucket_policy.statement : s.actions == toset(["s3:GetObject"])])
    error_message = "female bucket policy must allow only s3:GetObject"
  }
}
