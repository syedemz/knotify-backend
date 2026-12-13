variable "environment" {
  description = "Deployment environment name (e.g. dev, prod)"
  type        = string
}

variable "vpc_id" {
  description = "ID of the VPC in which to create the S3 Gateway endpoint. Set to empty string when no VPC is active (e.g. Supabase dev path without Aurora networking) — the VPC endpoint and route table associations will be skipped."
  type        = string
  default     = ""
}

variable "private_route_table_ids" {
  description = "List of private (Lambda) route table IDs to associate with the S3 Gateway endpoint. Typically the two private route tables produced by the networking module. Leave empty when vpc_id is empty string."
  type        = list(string)
  default     = []
}

variable "identity_documents_bucket_arn" {
  description = "ARN of the identity-document bucket (story 16.F7.1). When set, the S3 gateway endpoint policy also allows the object and list actions VPC-attached Lambdas use on that bucket. Empty (the default) leaves the endpoint at the two photo buckets and the state bucket. Pass module.identity_documents.bucket_arn."
  type        = string
  default     = ""
}
