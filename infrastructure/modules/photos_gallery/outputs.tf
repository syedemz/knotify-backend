output "function_name" {
  description = "Name of the knotify-photos Lambda function."
  value       = module.lambda.function_name
}

output "function_arn" {
  description = "ARN of the knotify-photos Lambda function."
  value       = module.lambda.function_arn
}

output "route_keys" {
  description = "The API route keys this module creates."
  value       = keys(aws_apigatewayv2_route.gallery)
}
