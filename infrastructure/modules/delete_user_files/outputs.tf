output "function_name" {
  description = "Name of the delete_user_files Lambda function."
  value       = module.lambda.function_name
}

output "lambda_arn" {
  description = "ARN of the delete_user_files Lambda live alias. Used as lambda_arns.delete_user_files in the step_functions module."
  value       = module.lambda.alias_arn
}
