terraform {
  required_version = ">= 1.9.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.20"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
  }
}

# ---------------------------------------------------------------------------
# RSA-2048 private key pairs — generated at apply time
#
# One key pair per distribution (male + female) so each distribution's
# signed-URL keypair is independent.  Rotating one doesn't affect the other.
#
# rsa_bits = 2048: minimum CloudFront accepts; balance of security and
# sign-time performance on Lambda.
#
# The private key PEM is stored directly in Secrets Manager (see secrets
# below); the public key DER-encoded in PEM format is registered with
# CloudFront via aws_cloudfront_public_key.
# ---------------------------------------------------------------------------

resource "tls_private_key" "male" {
  algorithm = "RSA"
  rsa_bits  = 2048
}

resource "tls_private_key" "female" {
  algorithm = "RSA"
  rsa_bits  = 2048
}

# ---------------------------------------------------------------------------
# Secrets Manager — private key storage
#
# Secret name pattern: knotify/<env>/cf-signing-key-<sex>
# This matches the MALE_CF_SIGNING_KEY_SECRET / FEMALE_CF_SIGNING_KEY_SECRET
# env vars consumed by knotify_obs._sign_url.sign_photo_url.
#
# lifecycle.ignore_changes on secret_string: if an operator rotates the key
# out-of-band (e.g., via key rotation procedure), subsequent terraform apply
# runs must not overwrite the rotated key.  The recommended key rotation
# procedure is:
#   1. taint tls_private_key.<sex>
#   2. taint aws_secretsmanager_secret_version.cf_signing_key_<sex>
#   3. taint aws_cloudfront_public_key.<sex>
#   4. terraform apply
#   The old key pair is replaced atomically; the CloudFront distribution's
#   key group automatically references the new public key.
#
# The placeholder initial version (empty-string key) is replaced immediately
# on the first apply by the aws_secretsmanager_secret_version resource below,
# which always writes the generated tls_private_key PEM.  lifecycle.ignore_changes
# applies ONLY to operator-driven out-of-band overwrites after the first apply.
# ---------------------------------------------------------------------------

resource "aws_secretsmanager_secret" "cf_signing_key_male" {
  name        = "knotify/${var.environment}/cf-signing-key-male"
  description = "Knotify ${var.environment} CloudFront RSA-2048 private key for the male photo distribution (story 15.F1.6)."

  tags = merge(var.tags, {
    Name        = "knotify/${var.environment}/cf-signing-key-male"
    Environment = var.environment
  })
}

resource "aws_secretsmanager_secret_version" "cf_signing_key_male" {
  secret_id     = aws_secretsmanager_secret.cf_signing_key_male.id
  secret_string = tls_private_key.male.private_key_pem

  lifecycle {
    ignore_changes = [secret_string]
  }
}

resource "aws_secretsmanager_secret" "cf_signing_key_female" {
  name        = "knotify/${var.environment}/cf-signing-key-female"
  description = "Knotify ${var.environment} CloudFront RSA-2048 private key for the female photo distribution (story 15.F1.6)."

  tags = merge(var.tags, {
    Name        = "knotify/${var.environment}/cf-signing-key-female"
    Environment = var.environment
  })
}

resource "aws_secretsmanager_secret_version" "cf_signing_key_female" {
  secret_id     = aws_secretsmanager_secret.cf_signing_key_female.id
  secret_string = tls_private_key.female.private_key_pem

  lifecycle {
    ignore_changes = [secret_string]
  }
}

# ---------------------------------------------------------------------------
# CloudFront public keys
#
# CloudFront accepts the RSA public key in PKCS#1 PEM format (the
# "traditional" format: -----BEGIN RSA PUBLIC KEY-----).  The tls provider
# exposes this as public_key_pem (PKCS#8/SubjectPublicKeyInfo format,
# -----BEGIN PUBLIC KEY-----) but CloudFront also accepts PKCS#8 PEM since
# AWS updated its key registration API in 2021.  We pass public_key_pem
# directly — no manual conversion required.
#
# name must be unique within the account.  We embed the environment so dev
# and prod can coexist in the same account without name collisions.
# ---------------------------------------------------------------------------

resource "aws_cloudfront_public_key" "male" {
  name        = "knotify-${var.environment}-photos-male-signing-key"
  comment     = "Knotify ${var.environment} male photo distribution signed-URL public key"
  encoded_key = tls_private_key.male.public_key_pem

  lifecycle {
    # When the key is rotated (taint + re-apply), Terraform creates the new
    # key before destroying the old one so the distribution is never without
    # a valid key.
    create_before_destroy = true
  }
}

resource "aws_cloudfront_public_key" "female" {
  name        = "knotify-${var.environment}-photos-female-signing-key"
  comment     = "Knotify ${var.environment} female photo distribution signed-URL public key"
  encoded_key = tls_private_key.female.public_key_pem

  lifecycle {
    create_before_destroy = true
  }
}

# ---------------------------------------------------------------------------
# CloudFront key groups
#
# A key group bundles one or more public keys; a distribution's
# default_cache_behavior references the key group via trusted_key_groups.
# CloudFront validates incoming requests against ALL keys in the group —
# exactly one key per group here (one-to-one keypair model).
# ---------------------------------------------------------------------------

resource "aws_cloudfront_key_group" "male" {
  name    = "knotify-${var.environment}-photos-male-key-group"
  comment = "Knotify ${var.environment} male photo distribution key group for signed URLs"
  items   = [aws_cloudfront_public_key.male.id]
}

resource "aws_cloudfront_key_group" "female" {
  name    = "knotify-${var.environment}-photos-female-key-group"
  comment = "Knotify ${var.environment} female photo distribution key group for signed URLs"
  items   = [aws_cloudfront_public_key.female.id]
}

# ---------------------------------------------------------------------------
# Origin Access Controls (OACs)
#
# OAC replaces the deprecated Origin Access Identity (OAI) for S3 origins.
# It attaches to the distribution's origin block and informs CloudFront to
# sign requests to the S3 origin using SigV4.  The bucket policy then
# restricts GetObject access to only the specific CloudFront distribution
# (via the aws:SourceArn condition on the distribution ARN).
#
# origin_access_control_origin_type = "s3" — required for S3 origins.
# signing_behavior = "always" — CloudFront always signs, even when the
#   viewer request arrives without credentials (the most secure setting).
# signing_protocol = "sigv4" — required for S3 OAC.
# ---------------------------------------------------------------------------

resource "aws_cloudfront_origin_access_control" "male" {
  name                              = "knotify-${var.environment}-photos-male-oac"
  description                       = "OAC for Knotify ${var.environment} male photo bucket"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_origin_access_control" "female" {
  name                              = "knotify-${var.environment}-photos-female-oac"
  description                       = "OAC for Knotify ${var.environment} female photo bucket"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

# ---------------------------------------------------------------------------
# Data sources — CloudFront managed cache policy
#
# Photo objects are served with a 1-day TTL via CloudFront's standard
# caching (Managed-CachingOptimized).  Unlike the API CloudFront distribution
# (which uses CachingDisabled), photo objects are immutable once written — the
# object key embeds a UUID, so there is no cache-invalidation concern.  Caching
# at the edge reduces S3 origin load and S3 data transfer costs.
# ---------------------------------------------------------------------------

data "aws_cloudfront_cache_policy" "managed_caching_optimized" {
  name = "Managed-CachingOptimized"
}

# ---------------------------------------------------------------------------
# Male CloudFront distribution
#
# Serves GET requests for photos in the male S3 bucket via signed URLs.
# Only requests bearing a valid CloudFront signed URL (signed by the male
# key group) are admitted — unsigned requests receive 403 Forbidden.
#
# Origin: regional S3 endpoint (not the global endpoint) is required for OAC.
# The regional endpoint follows the pattern:
#   <bucket>.s3.<region>.amazonaws.com
# which is passed in as var.male_bucket_domain.
# ---------------------------------------------------------------------------

resource "aws_cloudfront_distribution" "male" {
  enabled         = true
  is_ipv6_enabled = true
  comment         = "knotify-${var.environment} male photo bucket distribution (story 15.F1.6)"
  price_class     = var.price_class

  origin {
    origin_id                = "s3-male"
    domain_name              = var.male_bucket_domain
    origin_access_control_id = aws_cloudfront_origin_access_control.male.id
  }

  default_cache_behavior {
    target_origin_id       = "s3-male"
    viewer_protocol_policy = "redirect-to-https"

    allowed_methods = ["GET", "HEAD"]
    cached_methods  = ["GET", "HEAD"]

    cache_policy_id = data.aws_cloudfront_cache_policy.managed_caching_optimized.id

    # Require a valid CloudFront signed URL (canned or custom policy).
    # Requests without a valid signature are rejected with 403.
    trusted_key_groups = [aws_cloudfront_key_group.male.id]
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  tags = merge(var.tags, {
    Name        = "knotify-${var.environment}-photos-male"
    Environment = var.environment
  })
}

# ---------------------------------------------------------------------------
# Female CloudFront distribution
# ---------------------------------------------------------------------------

resource "aws_cloudfront_distribution" "female" {
  enabled         = true
  is_ipv6_enabled = true
  comment         = "knotify-${var.environment} female photo bucket distribution (story 15.F1.6)"
  price_class     = var.price_class

  origin {
    origin_id                = "s3-female"
    domain_name              = var.female_bucket_domain
    origin_access_control_id = aws_cloudfront_origin_access_control.female.id
  }

  default_cache_behavior {
    target_origin_id       = "s3-female"
    viewer_protocol_policy = "redirect-to-https"

    allowed_methods = ["GET", "HEAD"]
    cached_methods  = ["GET", "HEAD"]

    cache_policy_id = data.aws_cloudfront_cache_policy.managed_caching_optimized.id

    trusted_key_groups = [aws_cloudfront_key_group.female.id]
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  tags = merge(var.tags, {
    Name        = "knotify-${var.environment}-photos-female"
    Environment = var.environment
  })
}

# ---------------------------------------------------------------------------
# S3 bucket policies — grant OAC read access
#
# The bucket policy grants s3:GetObject exclusively to the CloudFront service
# principal (cloudfront.amazonaws.com) scoped via aws:SourceArn to the specific
# distribution ARN.  This means:
#   - Direct S3 reads (without going through CloudFront) are denied.
#   - Cross-distribution reads are denied (male OAC cannot read female bucket).
#   - Only GET requests forwarded by THIS distribution are allowed.
#
# The bucket must NOT have aws_s3_bucket_public_access_block.block_public_policy = true
# for this policy to apply — the existing s3 module sets block_public_policy = true,
# which applies only to public ACL-based access; bucket policies with explicit
# principal restrictions like cloudfront.amazonaws.com are NOT blocked by the
# public-access block setting (AWS public-access block targets "public" policies,
# not explicitly-principaled policies).  The policy below is NOT public because
# it specifies an explicit Principal and an aws:SourceArn condition.
#
# Only <hash>/ProfileImages/* and <hash>/MainProfilePic/* are readable through
# CloudFront (story 16.F2.2). Selfie/ (identity verification) and Incoming/
# (raw uploads) are never served: a signed URL for them gets 403 because the
# origin refuses the object.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "male_bucket_policy" {
  statement {
    sid    = "AllowCloudFrontMaleDistribution"
    effect = "Allow"

    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }

    actions = ["s3:GetObject"]
    resources = [
      "${var.male_bucket_arn}/*/ProfileImages/*",
      "${var.male_bucket_arn}/*/MainProfilePic/*",
    ]

    condition {
      test     = "StringEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudfront_distribution.male.arn]
    }
  }
}

data "aws_iam_policy_document" "female_bucket_policy" {
  statement {
    sid    = "AllowCloudFrontFemaleDistribution"
    effect = "Allow"

    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }

    actions = ["s3:GetObject"]
    resources = [
      "${var.female_bucket_arn}/*/ProfileImages/*",
      "${var.female_bucket_arn}/*/MainProfilePic/*",
    ]

    condition {
      test     = "StringEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudfront_distribution.female.arn]
    }
  }
}

resource "aws_s3_bucket_policy" "male" {
  bucket = var.male_bucket_name
  policy = data.aws_iam_policy_document.male_bucket_policy.json
}

resource "aws_s3_bucket_policy" "female" {
  bucket = var.female_bucket_name
  policy = data.aws_iam_policy_document.female_bucket_policy.json
}
