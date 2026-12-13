variable "function_name" {
  description = "Name of the reels_reader Lambda function."
  type        = string
}

variable "filename" {
  description = "Path to the reels_reader deployment package .zip file."
  type        = string
}

variable "role_arn" {
  description = "ARN of the IAM execution role (reels_reader) for the Lambda function."
  type        = string
}

variable "table_name" {
  description = "Name of the Reels DynamoDB table. Injected as REELS_TABLE_NAME."
  type        = string
  default     = "Reels"
}

variable "enabled_sources" {
  description = "Sources GET /v1/reels serves. Remove one to switch it off without an app release. At least one, from: youtube, instagram."
  type        = list(string)
  default     = ["youtube", "instagram"]

  validation {
    condition     = length(var.enabled_sources) >= 1 && alltrue([for source in var.enabled_sources : contains(["youtube", "instagram"], source)])
    error_message = "enabled_sources needs at least one entry, each one of: youtube, instagram."
  }
}

variable "vpc_config" {
  description = "VPC configuration for the Lambda function. Set to null to run outside a VPC."
  type = object({
    subnet_ids         = list(string)
    security_group_ids = list(string)
  })
  default = null
}
