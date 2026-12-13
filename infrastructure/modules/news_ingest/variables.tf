# Inputs of the news_ingest module (story 16.F5.1).

variable "function_name" {
  description = "Name of the news_ingest Lambda function, for example knotify-news-ingest-dev."
  type        = string
}

variable "filename" {
  description = "Path to the news_ingest deployment package .zip file (built by make package-all; it contains news_feeds.json)."
  type        = string
}

variable "role_arn" {
  description = "ARN of the news_ingest IAM execution role."
  type        = string
}

variable "table_name" {
  description = "Name of the NewsArticles DynamoDB table. Injected as NEWS_TABLE_NAME."
  type        = string
  default     = "NewsArticles"
}

variable "feeds_file" {
  description = "Path to news_feeds.json, the reviewed feed list. The module reads it to create one 'feed yields nothing' alarm for every ENABLED feed. It must be the same file that is packaged into the Lambda."
  type        = string
}

variable "news_refresh_rate" {
  description = "How often the feeds are read, as an EventBridge rate: '1 hour' (default), '2 hours', '30 minutes', '1 day'. Singular unit for 1, plural otherwise."
  type        = string
  default     = "1 hour"

  validation {
    condition     = can(regex("^(1 (minute|hour|day)|([2-9]|[1-9][0-9]+) (minutes|hours|days))$", var.news_refresh_rate))
    error_message = "news_refresh_rate must look like '1 hour' or '6 hours' (singular for 1, plural otherwise)."
  }
}
