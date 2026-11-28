output "male_bucket_name" {
  description = "Name of the male photo bucket."
  value       = aws_s3_bucket.male.id
}

output "male_bucket_arn" {
  description = "ARN of the male photo bucket."
  value       = aws_s3_bucket.male.arn
}

output "female_bucket_name" {
  description = "Name of the female photo bucket."
  value       = aws_s3_bucket.female.id
}

output "female_bucket_arn" {
  description = "ARN of the female photo bucket."
  value       = aws_s3_bucket.female.arn
}
