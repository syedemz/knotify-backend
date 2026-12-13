# identity_documents module — story 16.F3.1
#
# One bucket for the ID documents of both sexes. These are the most sensitive
# files in the system, so the bucket is kept apart from the photo buckets:
#   - its own KMS key
#   - no CloudFront origin, no signed URLs; nothing here is ever served
#   - only the uploads Lambda role may write
#
# Keys:   <h>/Document/<document_id>.<pdf|jpg>     (final)
#         Incoming/<h>/<document_id>.<pdf|jpg>     (upload target, expires in 1 day)
# <h> = sha256(user_id) hex, same as the photo buckets. Files keep their
# original format on purpose (OCR in a later phase needs full detail).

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

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  # Built from the role name (not from module.iam_roles) so this module does
  # not depend on iam_roles, which itself needs this module's ARNs.
  uploads_role_arn = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:role/knotify-${var.environment}-uploads-writer"
}

resource "random_id" "suffix" {
  byte_length = 4
}

# ---------------------------------------------------------------------------
# KMS key (about $1 a month)
# ---------------------------------------------------------------------------

resource "aws_kms_key" "documents" {
  description             = "knotify ${var.environment} identity-document bucket"
  enable_key_rotation     = true
  deletion_window_in_days = 30

  # Root delegation: access is granted through IAM policies, so only roles that
  # were explicitly given kms:* on this key (the uploads Lambda) can use it.
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "EnableIamPolicies"
        Effect    = "Allow"
        Principal = { AWS = "arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:root" }
        Action    = "kms:*"
        Resource  = "*"
      },
    ]
  })

  tags = {
    Name        = "knotify-identity-documents-${var.environment}"
    Environment = var.environment
  }
}

resource "aws_kms_alias" "documents" {
  name          = "alias/knotify-identity-documents-${var.environment}"
  target_key_id = aws_kms_key.documents.key_id
}

# ---------------------------------------------------------------------------
# Bucket
# ---------------------------------------------------------------------------

resource "aws_s3_bucket" "documents" {
  bucket = "knotify-profile-validation-documents-${var.environment}-${random_id.suffix.hex}"

  tags = {
    Name        = "knotify-profile-validation-documents-${var.environment}"
    Environment = var.environment
  }
}

resource "aws_s3_bucket_public_access_block" "documents" {
  bucket = aws_s3_bucket.documents.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "documents" {
  bucket = aws_s3_bucket.documents.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "documents" {
  bucket = aws_s3_bucket.documents.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.documents.arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_versioning" "documents" {
  bucket = aws_s3_bucket.documents.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "documents" {
  bucket = aws_s3_bucket.documents.id

  # Uploads that were never completed (or whose move failed) vanish after 1 day.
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

  # Versioning keeps the old version after a delete or overwrite; a replaced
  # or deleted document is only gone once the noncurrent version expires.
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

  depends_on = [aws_s3_bucket_versioning.documents]
}

# ---------------------------------------------------------------------------
# Bucket policy — HTTPS only; only the uploads Lambda (and admin) may write.
# No Allow statements and no CloudFront service principal: the bucket is not an
# origin of any distribution.
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "bucket" {
  statement {
    sid     = "DenyNonTls"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.documents.arn,
      "${aws_s3_bucket.documents.arn}/*",
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  # Defence in depth on top of IAM: even an identity policy that grants s3:* on
  # this bucket to some other role is overridden by this explicit deny.
  statement {
    sid       = "DenyObjectAccessExceptUploads"
    effect    = "Deny"
    actions   = ["s3:PutObject", "s3:GetObject", "s3:GetObjectVersion"]
    resources = ["${aws_s3_bucket.documents.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "ArnNotLike"
      variable = "aws:PrincipalArn"
      values   = [local.uploads_role_arn]
    }
  }
}

resource "aws_s3_bucket_policy" "documents" {
  bucket = aws_s3_bucket.documents.id
  policy = data.aws_iam_policy_document.bucket.json

  depends_on = [aws_s3_bucket_public_access_block.documents]
}
