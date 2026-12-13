output "function_name" {
  description = "Name of the reels_ingest Lambda function (scripts/run_reels_ingest.py invokes it by this name)."
  value       = module.lambda.function_name
}

output "lambda_arn" {
  description = "ARN of the reels_ingest Lambda live alias."
  value       = module.lambda.alias_arn
}

output "schedule_expressions" {
  description = "EventBridge schedule expression of each task (ingest, recheck, discover)."
  value       = { for task, rule in aws_cloudwatch_event_rule.task : task => rule.schedule_expression }
}

output "environment_variables" {
  description = "Environment of the function: the two table names and the NAME of the YouTube key secret (never the key)."
  value       = local.environment_variables
}
