output "function_name" {
  description = "Name of the news_ingest Lambda function."
  value       = module.lambda.function_name
}

output "lambda_arn" {
  description = "ARN of the news_ingest Lambda live alias."
  value       = module.lambda.alias_arn
}

output "schedule_expression" {
  description = "EventBridge schedule expression the function runs on."
  value       = aws_cloudwatch_event_rule.refresh.schedule_expression
}

output "monitored_feed_names" {
  description = "Names of the enabled feeds, each of which has a 'yields nothing for 24 hours' alarm."
  value       = sort(keys(local.monitored_feeds))
}
