output "bucket_name" {
  description = "Name of the identity-document bucket."
  value       = aws_s3_bucket.documents.id
}

output "bucket_arn" {
  description = "ARN of the identity-document bucket."
  value       = aws_s3_bucket.documents.arn
}

output "kms_key_arn" {
  description = "ARN of the KMS key that encrypts the identity-document bucket."
  value       = aws_kms_key.documents.arn
}
