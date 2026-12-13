variable "function_name" {
  description = "Name of the news_reader Lambda function."
  type        = string
}

variable "filename" {
  description = "Path to the news_reader deployment package .zip file."
  type        = string
}

variable "role_arn" {
  description = "ARN of the IAM execution role (news_reader) for the Lambda function."
  type        = string
}

variable "table_name" {
  description = "Name of the NewsArticles DynamoDB table. Injected as NEWS_TABLE_NAME."
  type        = string
  default     = "NewsArticles"
}

variable "vpc_config" {
  description = "VPC configuration for the Lambda function. Set to null to run outside a VPC."
  type = object({
    subnet_ids         = list(string)
    security_group_ids = list(string)
  })
  default = null
}
