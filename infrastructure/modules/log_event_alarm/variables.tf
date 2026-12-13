variable "alarm_name" {
  description = "Name of the CloudWatch alarm."
  type        = string
}

variable "alarm_description" {
  description = "What the alarm means and what to do."
  type        = string
}

variable "log_group_name" {
  description = "CloudWatch log group to watch."
  type        = string
}

variable "log_message" {
  description = "Exact JSON log `message` value to count (structured Powertools logs)."
  type        = string
}

variable "metric_namespace" {
  description = "Namespace of the metric the filter publishes."
  type        = string
}

variable "metric_name" {
  description = "Name of the metric the filter publishes."
  type        = string
}
