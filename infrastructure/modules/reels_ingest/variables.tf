# Inputs of the reels_ingest module (story 16.F6.1).

variable "function_name" {
  description = "Name of the reels_ingest Lambda function, for example knotify-reels-ingest-dev."
  type        = string
}

variable "filename" {
  description = "Path to the reels_ingest deployment package .zip file (built by make package-all; it contains reel_search_terms.json and safe_fetch.py)."
  type        = string
}

variable "role_arn" {
  description = "ARN of the reels_ingest IAM execution role."
  type        = string
}

variable "reels_table_name" {
  description = "Name of the Reels DynamoDB table. Injected as REELS_TABLE_NAME."
  type        = string
  default     = "Reels"
}

variable "reel_channels_table_name" {
  description = "Name of the ReelChannels DynamoDB table. Injected as REEL_CHANNELS_TABLE_NAME."
  type        = string
  default     = "ReelChannels"
}

variable "youtube_api_key_secret_name" {
  description = "Secrets Manager name of the YouTube Data API key, for example knotify/dev/youtube-api-key. Injected as YOUTUBE_API_KEY_SECRET_ID. The secret is created by the owner, not by Terraform."
  type        = string
}

variable "reels_ingest_rate" {
  description = "How often the active channels are read, as an EventBridge rate: '3 hours' (default), '6 hours', '1 hour'. Singular unit for 1, plural otherwise. About 800 quota units a day for 100 channels at 3 hours; every halving of the interval doubles it."
  type        = string
  default     = "3 hours"

  validation {
    condition     = can(regex("^(1 (minute|hour|day)|([2-9]|[1-9][0-9]+) (minutes|hours|days))$", var.reels_ingest_rate))
    error_message = "reels_ingest_rate must look like '3 hours' (singular for 1, plural otherwise)."
  }
}

variable "recheck_schedule" {
  description = "EventBridge schedule of the daily recheck of every stored video (UTC)."
  type        = string
  default     = "cron(30 3 * * ? *)"
}

variable "discovery_schedule" {
  description = "EventBridge schedule of the daily discovery job (UTC). One run spends about 4,000 quota units (40 searches at 100)."
  type        = string
  default     = "cron(30 2 * * ? *)"
}
