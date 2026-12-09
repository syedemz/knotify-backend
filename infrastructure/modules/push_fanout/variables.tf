variable "function_name" {
  description = "Name of the push_fanout Lambda function."
  type        = string
}

variable "filename" {
  description = "Path to the push_fanout deployment package .zip file."
  type        = string
}

variable "role_arn" {
  description = "ARN of the IAM execution role (push_fanout) to assign to the Lambda function."
  type        = string
}

variable "chat_messages_stream_arn" {
  description = "DynamoDB stream ARN for the ChatMessages table. Wired as the first event source for the Lambda."
  type        = string
}

variable "notifications_stream_arn" {
  description = "DynamoDB stream ARN for the Notifications table. Wired as the second event source for the Lambda."
  type        = string
}

variable "expo_push_url" {
  description = "HTTPS URL of the Expo Push API endpoint. Injected as EXPO_PUSH_URL env var so unit tests can target a mock."
  type        = string
  default     = "https://exp.host/--/api/v2/push/send"
}

variable "expo_auth_mode" {
  description = "Expo authentication mode. 'none' for dev (unauthenticated), 'bearer' for prod (Secrets Manager token)."
  type        = string
  default     = "none"

  validation {
    condition     = contains(["none", "bearer"], var.expo_auth_mode)
    error_message = "expo_auth_mode must be 'none' or 'bearer'."
  }
}

variable "observability_layer_arn" {
  description = "ARN of the knotify observability Lambda layer. The layer supplies the `requests` package (used to POST to the Expo Push API) which build_package.py filters out of the zip when the layer's manifest claims it. Without attaching the layer here the Lambda crashes on cold start with `No module named 'requests'`."
  type        = string
}

variable "db_layer_arn" {
  description = "ARN of the knotify_db Lambda layer (psycopg2 + knotify_db). Used for the actor first-name lookup that builds the push title."
  type        = string
}

variable "db_secret_name" {
  description = "Name of the Secrets Manager secret holding the app_user Postgres credential. Injected as DB_SECRET_NAME."
  type        = string
}

variable "db_env_vars" {
  description = "DB connection env vars (SUPABASE_* / AURORA_* / DB_SECRET_ARN / USE_SUPABASE) merged into the Lambda environment; read by the knotify_db layer."
  type        = map(string)
  default     = {}
}
