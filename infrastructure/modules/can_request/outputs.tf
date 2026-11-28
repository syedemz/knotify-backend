output "function_name" {
  description = "Name of the can_request Lambda function."
  value       = module.lambda.function_name
}

output "invoke_arn" {
  description = "Invocation ARN of the can_request Lambda live alias. Used by API Gateway integration."
  value       = module.lambda.invoke_arn
}

output "lambda_arn" {
  description = "Full ARN of the can_request Lambda live alias."
  value       = module.lambda.alias_arn
}
