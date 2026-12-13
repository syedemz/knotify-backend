variable "environment" {
  description = "Deployment environment (dev or prod). Used in resource names and ARN patterns."
  type        = string
}

variable "aurora_master_user_secret_arn" {
  description = "Exact ARN of the Aurora-managed master user secret in Secrets Manager (i.e. aws_rds_cluster.master_user_secret[0].secret_arn). Used to scope db_migrator's GetSecretValue permission to that specific secret. The internal cluster id RDS embeds in this ARN is NOT the Terraform-visible cluster_resource_id, so the ARN must be plumbed through from the aurora module rather than reconstructed."
  type        = string
}

variable "cognito_user_pool_arn" {
  description = "ARN of the Cognito User Pool. Used to scope aurora_writer's cognito-idp:AdminUpdateUserAttributes permission (story 7.0b). Pass module.cognito.user_pool_arn from each environment root module."
  type        = string
  default     = ""
}

variable "refresh_lambda_arn" {
  description = "ARN of the refresh_deck_view Lambda function. Used to scope aurora_writer's lambda:InvokeFunction permission (story 7.4) and to scope aurora_refresh_lambda's db_migrator credential access. Pass module.refresh_deck_view.function_arn from each environment root module."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 8.0 — chat_resolver IAM role DynamoDB scoping
# ---------------------------------------------------------------------------

variable "chat_rooms_table_arn" {
  description = "ARN of the ChatRooms DynamoDB table. Used to scope chat_resolver IAM policy (story 8.0). Pass module.dynamodb.chat_rooms_arn from each environment root module."
  type        = string
  default     = ""
}

variable "chat_room_membership_table_arn" {
  description = "ARN of the ChatRoomMembership DynamoDB table. Used to scope chat_resolver IAM policy (story 8.0). Pass module.dynamodb.chat_room_membership_arn from each environment root module."
  type        = string
  default     = ""
}

variable "chat_messages_table_arn" {
  description = "ARN of the ChatMessages DynamoDB table. Used to scope chat_resolver IAM policy (story 8.0). Pass module.dynamodb.chat_messages_arn from each environment root module."
  type        = string
  default     = ""
}

variable "message_reads_table_arn" {
  description = "ARN of the MessageReads DynamoDB table. Used to scope chat_resolver IAM policy (story 8.0). Pass module.dynamodb.message_reads_arn from each environment root module."
  type        = string
  default     = ""
}

variable "notifications_table_arn" {
  description = "ARN of the Notifications DynamoDB table. Used to scope chat_resolver IAM policy (story 8.0). Pass module.dynamodb.notifications_arn from each environment root module."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 8.1 — AppSync IAM roles
# ---------------------------------------------------------------------------

variable "chat_resolver_lambda_arn" {
  description = "ARN of the chat_resolver Lambda live alias. Used to scope appsync_chat_resolver_invoke's lambda:InvokeFunction permission (story 8.1). Pass module.chat_resolver.lambda_arn from each environment root module."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 8.9a — room_state_publisher IAM role scoping
# ---------------------------------------------------------------------------

variable "chat_rooms_stream_arn" {
  description = "DynamoDB stream ARN for the ChatRooms table. Used to scope room_state_publisher_role's dynamodb stream read actions (story 8.9a). Pass module.dynamodb.chat_rooms_stream_arn from each environment root module."
  type        = string
  default     = ""
}

variable "appsync_api_arn" {
  description = "ARN of the AppSync GraphQL API. Used to scope room_state_publisher_role's appsync:GraphQL permission to the exact _publishRoomDeactivated and _publishRoomReactivated field ARNs (story 8.9a), and notifications_publisher_role's appsync:GraphQL permission to publishNotification and _publishFriendRequestUpdated field ARNs (story 8.9c). Pass module.appsync.api_arn from each environment root module."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 8.9c — notifications_publisher IAM role scoping
# ---------------------------------------------------------------------------

variable "notifications_stream_arn" {
  description = "DynamoDB stream ARN for the Notifications table. Used to scope notifications_publisher_role's dynamodb stream read actions (story 8.9c). Pass module.dynamodb.notifications_stream_arn from each environment root module."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 8.10 — push_fanout IAM role scoping
# ---------------------------------------------------------------------------

variable "chat_messages_stream_arn" {
  description = "DynamoDB stream ARN for the ChatMessages table. Used to scope push_fanout_role's dynamodb stream read actions (story 8.10). Pass module.dynamodb.chat_messages_stream_arn from each environment root module."
  type        = string
  default     = ""
}

variable "push_notification_tokens_table_arn" {
  description = "ARN of the PushNotificationTokens DynamoDB table. Used to scope push_fanout_role's DynamoDB data-plane permissions (story 8.10). Pass module.dynamodb.push_notification_tokens_arn from each environment root module."
  type        = string
  default     = ""
}

variable "expo_push_secret_arn" {
  description = "ARN of the Expo push credential Secrets Manager secret (knotify-prod-expo-push-credential). Used to scope push_fanout_role's secretsmanager:GetSecretValue permission (prod only; empty in dev). Pass the aws_secretsmanager_secret ARN from the prod root module."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 9.1 — stepfn_deletion_exec IAM role scoping
# ---------------------------------------------------------------------------

variable "deletion_task_lambda_arns" {
  description = "List of Lambda ARNs for all account-deletion Step Functions task Lambdas. Used to scope stepfn_deletion_exec role's lambda:InvokeFunction permission (story 9.1). Pass the list from module.step_functions inputs in each environment root module. Empty list is the default for environments that have not yet deployed deletion Lambdas."
  type        = list(string)
  default     = []
}

variable "deletion_sfn_log_group_arn" {
  description = "ARN of the CloudWatch log group used by the account-deletion Step Functions state machine (with :* suffix). Used to scope stepfn_deletion_exec role's logs:* permission (story 9.1). Pass module.step_functions.log_group_arn from each environment root module."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 9.8 — write_audit_log IAM role scoping
# ---------------------------------------------------------------------------

variable "account_deletion_audit_table_arn" {
  description = "ARN of the account_deletion_audit DynamoDB table. Used to scope write_audit_log role's dynamodb:PutItem permission (story 9.8). Pass module.dynamodb.account_deletion_audit_arn from each environment root module."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 9.9 — deletion_initiator IAM role scoping
# ---------------------------------------------------------------------------

variable "deletion_state_machine_arn" {
  description = "ARN of the account-deletion Step Functions state machine. Used to scope deletion_initiator role's states:StartExecution permission (story 9.9). Also used to derive the states:DescribeExecution resource ARN (story 9.10 pre-declared). Pass module.step_functions.state_machine_arn from each environment root module."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Phase 14 — Supabase alternative (story 14.5 stub; story 14.6 adds policy wiring)
# ---------------------------------------------------------------------------

variable "supabase_master_user_secret_arn" {
  description = "ARN of the Supabase credential Secrets Manager secret. Empty string when use_supabase = false. Story 14.6 wires this into compact() alongside aurora_master_user_secret_arn so whichever secret is live for the current flag state is granted secretsmanager:GetSecretValue."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 15.F1.5 — uploads_writer IAM role S3 scoping
# ---------------------------------------------------------------------------

variable "male_photo_bucket_arn" {
  description = "ARN of the male photo S3 bucket. Used to scope uploads_writer role's s3:PutObject permission (story 15.F1.5). Pass module.s3.male_bucket_arn from each environment root module."
  type        = string
  default     = ""
}

variable "female_photo_bucket_arn" {
  description = "ARN of the female photo S3 bucket. Used to scope uploads_writer role's s3:PutObject permission (story 15.F1.5). Pass module.s3.female_bucket_arn from each environment root module."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 15.F1.6 — uploads_writer CloudFront signing key access
# ---------------------------------------------------------------------------

variable "male_cf_signing_key_secret_arn" {
  description = "ARN of the Secrets Manager secret containing the RSA private key for the male CloudFront distribution (story 15.F1.6). Pass module.photos_cloudfront.male_cf_signing_key_secret_name as the ARN suffix or the full ARN from the secret."
  type        = string
  default     = ""
}

variable "female_cf_signing_key_secret_arn" {
  description = "ARN of the Secrets Manager secret containing the RSA private key for the female CloudFront distribution (story 15.F1.6). Pass module.photos_cloudfront.female_cf_signing_key_secret_name as the ARN suffix or the full ARN from the secret."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# Story 16.F3.1 � uploads_writer identity-document bucket access
# ---------------------------------------------------------------------------

variable "identity_documents_bucket_arn" {
  description = "ARN of the identity-document S3 bucket (story 16.F3.1). Scopes the uploads_writer object permissions. Pass module.identity_documents.bucket_arn."
  type        = string
  default     = ""
}

variable "identity_documents_kms_key_arn" {
  description = "ARN of the KMS key that encrypts the identity-document bucket (story 16.F3.1). Scopes uploads_writer's kms:GenerateDataKey and kms:Decrypt. Pass module.identity_documents.kms_key_arn."
  type        = string
  default     = ""
}

variable "news_articles_table_arn" {
  description = "ARN of the NewsArticles DynamoDB table (story 16.F5.1). Scopes the news_ingest role's PutItem and Query. Pass module.dynamodb.news_articles_arn from each environment root module. Empty falls back to the table's ARN built from the current account and region."
  type        = string
  default     = ""
}

variable "reels_table_arn" {
  description = "ARN of the Reels DynamoDB table (story 16.F6.1). Scopes the reels_ingest role's Query, PutItem and DeleteItem. Pass module.dynamodb.reels_arn. Empty falls back to the table's ARN built from the current account and region."
  type        = string
  default     = ""
}

variable "reel_channels_table_arn" {
  description = "ARN of the ReelChannels DynamoDB table (story 16.F6.1). Scopes the reels_ingest role's Scan, PutItem and UpdateItem. Pass module.dynamodb.reel_channels_arn. Empty falls back to the table's ARN built from the current account and region."
  type        = string
  default     = ""
}

variable "youtube_api_key_secret_name" {
  description = "Name of the Secrets Manager secret that holds the YouTube Data API key (story 16.F6.1), for example knotify/dev/youtube-api-key. The reels_ingest role may read exactly this secret (ARN built with the 6-character suffix Secrets Manager appends). The secret itself is created by the owner, never by Terraform, so the key stays out of state and tfvars."
  type        = string
  default     = "knotify/dev/youtube-api-key"
}
