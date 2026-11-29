output "male_cf_domain" {
  description = "d*.cloudfront.net domain of the male photo distribution. Consumed by the sign_photo_url helper via MALE_CF_DOMAIN env var."
  value       = aws_cloudfront_distribution.male.domain_name
}

output "female_cf_domain" {
  description = "d*.cloudfront.net domain of the female photo distribution. Consumed by the sign_photo_url helper via FEMALE_CF_DOMAIN env var."
  value       = aws_cloudfront_distribution.female.domain_name
}

output "male_cf_distribution_arn" {
  description = "ARN of the male CloudFront distribution. Used in the S3 bucket policy aws:SourceArn condition."
  value       = aws_cloudfront_distribution.male.arn
}

output "female_cf_distribution_arn" {
  description = "ARN of the female CloudFront distribution. Used in the S3 bucket policy aws:SourceArn condition."
  value       = aws_cloudfront_distribution.female.arn
}

output "male_cf_key_pair_id" {
  description = "CloudFront public key ID (key pair ID) for the male distribution. Consumed by the sign_photo_url helper via MALE_CF_KEY_PAIR_ID env var."
  value       = aws_cloudfront_public_key.male.id
}

output "female_cf_key_pair_id" {
  description = "CloudFront public key ID (key pair ID) for the female distribution. Consumed by the sign_photo_url helper via FEMALE_CF_KEY_PAIR_ID env var."
  value       = aws_cloudfront_public_key.female.id
}

output "male_cf_signing_key_secret_name" {
  description = "Secrets Manager secret name for the male distribution RSA private key. Consumed by the sign_photo_url helper via MALE_CF_SIGNING_KEY_SECRET env var."
  value       = aws_secretsmanager_secret.cf_signing_key_male.name
}

output "female_cf_signing_key_secret_name" {
  description = "Secrets Manager secret name for the female distribution RSA private key. Consumed by the sign_photo_url helper via FEMALE_CF_SIGNING_KEY_SECRET env var."
  value       = aws_secretsmanager_secret.cf_signing_key_female.name
}

output "male_cf_signing_key_secret_arn" {
  description = "ARN of the Secrets Manager secret for the male distribution RSA private key. Used to scope IAM GetSecretValue permissions."
  value       = aws_secretsmanager_secret.cf_signing_key_male.arn
}

output "female_cf_signing_key_secret_arn" {
  description = "ARN of the Secrets Manager secret for the female distribution RSA private key. Used to scope IAM GetSecretValue permissions."
  value       = aws_secretsmanager_secret.cf_signing_key_female.arn
}
