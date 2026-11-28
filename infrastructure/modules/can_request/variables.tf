variable "function_name" {
  description = "Name of the can_request Lambda function."
  type        = string
}

variable "filename" {
  description = "Path to the can_request deployment package .zip file."
  type        = string
}

variable "role_arn" {
  description = "ARN of the IAM execution role (can_request_reader) to assign to the Lambda function."
  type        = string
}

variable "db_secret_name" {
  description = "Name of the Secrets Manager secret containing the database connection credentials. Injected as DB_SECRET_NAME env var."
  type        = string
}

variable "edge_secret_name" {
  description = "Name of the Secrets Manager secret containing the EDGE_SECRET value. Injected as EDGE_SECRET_NAME env var for the edge-secret middleware."
  type        = string
  default     = ""
}

variable "layers" {
  description = "List of Lambda layer ARNs to attach (knotify_obs + knotify_db layers required)."
  type        = list(string)
  default     = []
}

variable "vpc_config" {
  description = "VPC configuration for the Lambda function. Set to null to run outside a VPC."
  type = object({
    subnet_ids         = list(string)
    security_group_ids = list(string)
  })
  default = null
}
