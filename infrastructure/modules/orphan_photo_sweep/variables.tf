variable "function_name" {
  description = "Name of the orphan_photo_sweep Lambda function."
  type        = string
}

variable "filename" {
  description = "Path to the orphan_photo_sweep deployment package .zip file."
  type        = string
}

variable "role_arn" {
  description = "ARN of the orphan_photo_sweep IAM execution role (user_photos read, list and delete versions on the two photo buckets only)."
  type        = string
}

variable "layers" {
  description = "Lambda layer ARNs: knotify_db and knotify_obs."
  type        = list(string)
  default     = []
}

variable "vpc_config" {
  description = "VPC configuration, or null to run outside a VPC (Supabase dev)."
  type = object({
    subnet_ids         = list(string)
    security_group_ids = list(string)
  })
  default = null
}

variable "db_env_vars" {
  description = "DB-side environment variables from the env root's local.db_env_vars."
  type        = map(string)
}

variable "db_secret_name" {
  description = "Friendly Secrets Manager name of the app_user credential (knotify-<env>-app-user-credential)."
  type        = string
}

variable "male_bucket_name" {
  description = "Name of the male photo bucket. Injected as MALE_BUCKET_NAME."
  type        = string
}

variable "female_bucket_name" {
  description = "Name of the female photo bucket. Injected as FEMALE_BUCKET_NAME."
  type        = string
}

variable "dry_run" {
  description = "When true (the default) the scheduled sweep only logs counts and deletes nothing. Set to false, after reviewing a dry-run's counts, to let the daily run delete. A manual invoke can override it with {\"dry_run\": false}."
  type        = bool
  default     = true
}

variable "max_orphans" {
  description = "Safety limit: a run that finds more orphan folders than this in one bucket deletes nothing and fails."
  type        = number
  default     = 500
}

variable "orphans_alarm_threshold" {
  description = "The OrphanFolders alarm fires when one run finds at least this many orphan folders."
  type        = number
  default     = 20
}
