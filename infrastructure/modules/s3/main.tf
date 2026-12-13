terraform {
  required_version = ">= 1.9.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.20"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

# ---------------------------------------------------------------------------
# Data sources
# ---------------------------------------------------------------------------

data "aws_region" "current" {}

# ---------------------------------------------------------------------------
# Bucket name suffix — 4 random bytes as hex (8 characters).
#
# A single random_id is shared across both buckets so the name pair is
# visually tied together and easier to identify in the console.
# byte_length = 4 produces an 8-character hex string — sufficient entropy
# to avoid S3 global-name collisions without being unwieldy.
# ---------------------------------------------------------------------------

resource "random_id" "suffix" {
  byte_length = 4
}

# ===========================================================================
# MALE BUCKET
# ===========================================================================

resource "aws_s3_bucket" "male" {
  bucket = "knotify-photos-male-${var.environment}-${random_id.suffix.hex}"

  tags = {
    Name        = "knotify-photos-male-${var.environment}"
    Environment = var.environment
    Sex         = "male"
  }
}

resource "aws_s3_bucket_public_access_block" "male" {
  bucket = aws_s3_bucket.male.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "male" {
  bucket = aws_s3_bucket.male.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "male" {
  bucket = aws_s3_bucket.male.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "male" {
  bucket = aws_s3_bucket.male.id

  # delete-orphans: remove partially-uploaded staging objects after 1 day.
  # Presigned-URL uploads land under uploads/staging/ first; on completion
  # (or expiry) the key is either moved to its permanent path or deleted.
  # Objects that are never moved (e.g., aborted client uploads) are cleaned
  # up automatically by this rule so they never accumulate cost.
  rule {
    id     = "delete-orphans"
    status = "Enabled"

    filter {
      prefix = "uploads/staging/"
    }

    expiration {
      days = 1
    }
  }

  # expire-incoming: raw uploads land under Incoming/ and are deleted by the
  # photo processor once variants exist. Anything left behind (failed or
  # abandoned uploads) expires after 1 day. Incoming/ is a top-level prefix
  # because S3 lifecycle filters match only the start of a key, never a middle
  # path segment such as <hash>/Incoming/.
  rule {
    id     = "expire-incoming"
    status = "Enabled"

    filter {
      prefix = "Incoming/"
    }

    expiration {
      days = 1
    }
  }

  # expire-noncurrent: versioning keeps the old version after a delete or an
  # overwrite, so "removed from S3" is only true once the noncurrent version is
  # gone. Expired delete markers are cleaned up for the same reason.
  # No STANDARD_IA transition: the files are small and read often, and IA
  # charges per-request retrieval plus a 128 KB minimum billable size.
  rule {
    id     = "expire-noncurrent"
    status = "Enabled"

    filter {
      prefix = ""
    }

    noncurrent_version_expiration {
      noncurrent_days = 1
    }

    expiration {
      expired_object_delete_marker = true
    }
  }
}

# ===========================================================================
# FEMALE BUCKET
# ===========================================================================

resource "aws_s3_bucket" "female" {
  bucket = "knotify-photos-female-${var.environment}-${random_id.suffix.hex}"

  tags = {
    Name        = "knotify-photos-female-${var.environment}"
    Environment = var.environment
    Sex         = "female"
  }
}

resource "aws_s3_bucket_public_access_block" "female" {
  bucket = aws_s3_bucket.female.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "female" {
  bucket = aws_s3_bucket.female.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "female" {
  bucket = aws_s3_bucket.female.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "female" {
  bucket = aws_s3_bucket.female.id

  rule {
    id     = "delete-orphans"
    status = "Enabled"

    filter {
      prefix = "uploads/staging/"
    }

    expiration {
      days = 1
    }
  }

  # Same rules as the male bucket (see expire-incoming / expire-noncurrent above).
  rule {
    id     = "expire-incoming"
    status = "Enabled"

    filter {
      prefix = "Incoming/"
    }

    expiration {
      days = 1
    }
  }

  # See the male bucket for why each rule exists.
  rule {
    id     = "expire-noncurrent"
    status = "Enabled"

    filter {
      prefix = ""
    }

    noncurrent_version_expiration {
      noncurrent_days = 1
    }

    expiration {
      expired_object_delete_marker = true
    }
  }
}

# ===========================================================================
# VPC GATEWAY ENDPOINT FOR S3
#
# Gateway endpoints are free and route S3 traffic through AWS internal
# routing rather than via the NAT gateway (which we don't have on private
# subnets) or the public internet.
#
# The endpoint policy restricts access to the two photo buckets plus the
# Terraform-state bucket in the same account.  Any traffic outside these
# ARNs (e.g., accidental public-bucket access) is denied at the endpoint,
# providing an extra defence-in-depth layer even though the bucket policies
# themselves already block public access.
#
# Route-table associations: Gateway endpoints route traffic by inserting a
# managed prefix-list entry into the route tables you specify.  We associate
# the two private (Lambda) route tables so that any VPC-resident Lambda can
# reach the photo buckets via the endpoint without going through NAT/IGW.
# ===========================================================================

# ===========================================================================
# VPC GATEWAY ENDPOINT FOR S3
#
# Created only when a VPC is active (vpc_id != "").  When use_supabase=true
# in dev the networking module is omitted and vpc_id is left empty — in that
# case the VPC endpoint and route table associations are skipped, but the S3
# buckets themselves are still created.
#
# Gateway endpoints are free and route S3 traffic through AWS internal
# routing rather than via the NAT gateway (which we don't have on private
# subnets) or the public internet.
#
# The endpoint policy restricts access to the two photo buckets plus the
# Terraform-state bucket in the same account.  Any traffic outside these
# ARNs (e.g., accidental public-bucket access) is denied at the endpoint,
# providing an extra defence-in-depth layer even though the bucket policies
# themselves already block public access.
#
# Route-table associations: Gateway endpoints route traffic by inserting a
# managed prefix-list entry into the route tables you specify.  We associate
# the two private (Lambda) route tables so that any VPC-resident Lambda can
# reach the photo buckets via the endpoint without going through NAT/IGW.
# ===========================================================================

locals {
  endpoint_policy_statements = concat(
    [
      {
        Sid       = "AllowKnotifyPhotoBuckets"
        Effect    = "Allow"
        Principal = "*"
        Action    = "s3:*"
        Resource = [
          aws_s3_bucket.male.arn,
          "${aws_s3_bucket.male.arn}/*",
          aws_s3_bucket.female.arn,
          "${aws_s3_bucket.female.arn}/*",
        ]
      },
      {
        Sid       = "AllowTerraformStateBucket"
        Effect    = "Allow"
        Principal = "*"
        Action    = "s3:*"
        Resource = [
          "arn:aws:s3:::knotify-${var.environment}-tfstate",
          "arn:aws:s3:::knotify-${var.environment}-tfstate/*",
        ]
      },
    ],
    # Story 16.F7.1: VPC-attached Lambdas (the uploads Lambda that handles ID
    # documents, and any deletion step placed in the VPC) must reach the
    # identity-document bucket through this endpoint, otherwise a private subnet
    # without NAT cannot. Only the actions those Lambdas use are allowed here; the
    # bucket policy and each role still decide who may do what.
    [
      for bucket_arn in compact([var.identity_documents_bucket_arn]) : {
        Sid       = "AllowKnotifyIdentityDocumentsBucket"
        Effect    = "Allow"
        Principal = "*"
        Action = [
          "s3:ListBucket",
          "s3:ListBucketVersions",
          "s3:GetObject",
          "s3:PutObject",
          "s3:DeleteObject",
          "s3:DeleteObjectVersion",
        ]
        Resource = [
          bucket_arn,
          "${bucket_arn}/*",
        ]
      }
    ],
  )
}

resource "aws_vpc_endpoint" "s3" {
  count = var.vpc_id != null && var.vpc_id != "" ? 1 : 0

  vpc_id            = var.vpc_id
  service_name      = "com.amazonaws.${data.aws_region.current.region}.s3"
  vpc_endpoint_type = "Gateway"

  # Policy restricts to both photo bucket ARNs plus any object inside them.
  # The wildcard on each ARN covers all S3 API actions on the bucket itself
  # (e.g., ListBucket) and on its objects (e.g., GetObject, PutObject).
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = local.endpoint_policy_statements
  })

  tags = {
    Name        = "knotify-${var.environment}-vpce-s3"
    Environment = var.environment
  }
}

resource "aws_vpc_endpoint_route_table_association" "s3_private" {
  count           = var.vpc_id != null && var.vpc_id != "" ? length(var.private_route_table_ids) : 0
  vpc_endpoint_id = aws_vpc_endpoint.s3[0].id
  route_table_id  = var.private_route_table_ids[count.index]
}
