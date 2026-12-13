output "function_name" {
  description = "Name of the orphan_photo_sweep Lambda function. Used for a manual invoke."
  value       = module.lambda.function_name
}

output "lambda_arn" {
  description = "ARN of the orphan_photo_sweep Lambda live alias."
  value       = module.lambda.alias_arn
}

output "environment_variables" {
  description = "Environment variables passed to the function (names and plain values only; the credential stays in Secrets Manager). Exposed so tests can assert the dry-run default."
  value       = local.environment_variables
}
