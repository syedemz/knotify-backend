output "function_name" {
  description = "Name of the reels_reader Lambda function. Used in aws_lambda_permission."
  value       = module.lambda.function_name
}

output "invoke_arn" {
  description = "Invoke ARN of the reels_reader Lambda live alias. Used in aws_apigatewayv2_integration.reels_reader.integration_uri."
  value       = module.lambda.invoke_arn
}

output "lambda_arn" {
  description = "ARN of the reels_reader Lambda live alias."
  value       = module.lambda.alias_arn
}
