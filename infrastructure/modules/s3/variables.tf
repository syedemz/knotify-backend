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
