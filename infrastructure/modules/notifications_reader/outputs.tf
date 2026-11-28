output "function_name" {
  description = "Name of the notifications_reader Lambda function. Used in aws_lambda_permission."
  value       = module.lambda.function_name
}

output "invoke_arn" {
  description = "Invoke ARN of the notifications_reader Lambda live alias. Used in aws_apigatewayv2_integration."
  value       = module.lambda.invoke_arn
}

output "lambda_arn" {
  description = "ARN of the notifications_reader Lambda live alias. Used as a qualifier in aws_lambda_permission."
  value       = module.lambda.alias_arn
}
