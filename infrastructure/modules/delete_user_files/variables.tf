variable "function_name" {
  description = "Name of the delete_user_files Lambda function."
  type        = string
}

variable "filename" {
  description = "Path to the delete_user_files deployment package .zip file."
  type        = string
}

variable "role_arn" {
  description = "ARN of the delete_user_files IAM execution role. It may list and delete object versions on the three buckets and do nothing else."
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

variable "document_bucket_name" {
  description = "Name of the identity-document bucket. Injected as DOCUMENT_BUCKET_NAME."
  type        = string
}
