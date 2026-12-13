output "function_arn" {
  description = "Unqualified ARN of the Lambda. Wire it into module.cognito pre_sign_up_lambda_arn."
  value       = module.lambda.function_arn
}

output "function_name" {
  description = "Name of the Lambda function."
  value       = module.lambda.function_name
}

output "log_group_name" {
  description = "CloudWatch log group of the Lambda."
  value       = module.lambda.log_group_name
}
