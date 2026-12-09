variable "function_name" {
  description = "Name of the notifications_reader Lambda function."
  type        = string
}

variable "filename" {
  description = "Path to the notifications_reader deployment package .zip file."
  type        = string
}

variable "role_arn" {
  description = "ARN of the IAM execution role (notifications_reader) to assign to the Lambda function."
  type        = string
}

variable "table_notifications_name" {
  description = "Name of the Notifications DynamoDB table. Injected as TABLE_NOTIFICATIONS env var."
  type        = string
  default     = "Notifications"
}

variable "db_secret_name" {
  description = "Name of the Secrets Manager secret holding the app_user Postgres credential. Injected as DB_SECRET_NAME env var."
  type        = string
}

variable "db_env_vars" {
  description = "DB connection env vars (SUPABASE_* / AURORA_* / DB_SECRET_ARN / USE_SUPABASE) merged into the Lambda's environment; read by the knotify_db layer."
  type        = map(string)
  default     = {}
}

variable "layers" {
  description = "List of Lambda layer ARNs to attach (knotify_obs + knotify_db layers required)."
  type        = list(string)
  default     = []
}

variable "vpc_config" {
  description = "VPC configuration for the Lambda function. Set to null to run outside a VPC."
  type = object({
    subnet_ids         = list(string)
    security_group_ids = list(string)
  })
  default = null
}
