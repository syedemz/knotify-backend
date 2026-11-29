output "male_bucket_name" {
  description = "Name of the male photo bucket."
  value       = aws_s3_bucket.male.id
}

output "male_bucket_arn" {
  description = "ARN of the male photo bucket."
  value       = aws_s3_bucket.male.arn
}

output "male_bucket_regional_domain_name" {
  description = "Regional S3 domain name of the male photo bucket (e.g. knotify-photos-male-dev-xx.s3.eu-central-1.amazonaws.com). Required by the CloudFront OAC origin — the regional endpoint is mandatory for OAC; the global endpoint is deprecated."
  value       = aws_s3_bucket.male.bucket_regional_domain_name
}

output "female_bucket_name" {
  description = "Name of the female photo bucket."
  value       = aws_s3_bucket.female.id
}

output "female_bucket_arn" {
  description = "ARN of the female photo bucket."
  value       = aws_s3_bucket.female.arn
}

output "female_bucket_regional_domain_name" {
  description = "Regional S3 domain name of the female photo bucket (e.g. knotify-photos-female-dev-xx.s3.eu-central-1.amazonaws.com). Required by the CloudFront OAC origin."
  value       = aws_s3_bucket.female.bucket_regional_domain_name
}
