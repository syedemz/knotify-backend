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

variable "layers" {
  description = "List of Lambda layer ARNs to attach (knotify_obs layer required for init_logger)."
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
