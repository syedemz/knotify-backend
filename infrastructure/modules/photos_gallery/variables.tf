# Inputs of the photos_gallery module (story 16.F2.3).

variable "environment" {
  description = "Deployment environment (dev or prod). The function is named knotify-photos-<environment>; the photos_writer IAM role grants self-invoke on exactly that name."
  type        = string
}

variable "filename" {
  description = "Path to the photos deployment package .zip file."
  type        = string
}

variable "role_arn" {
  description = "ARN of the photos_writer IAM execution role."
  type        = string
}

variable "layers" {
  description = "Layer ARNs: observability, db and image (Pillow). All three are required."
  type        = list(string)
}

variable "vpc_config" {
  description = "VPC configuration, or null to run outside a VPC."
  type = object({
    subnet_ids         = list(string)
    security_group_ids = list(string)
  })
  default = null
}

variable "environment_variables" {
  description = "Environment variables for the function: DB variables, EDGE_SECRET, bucket names and CloudFront signing settings. PHOTOS_FUNCTION_NAME is set by this module."
  type        = map(string)
  default     = {}
}

variable "memory_size" {
  description = "Memory in MB. Sized so the 10 MB worst-case photo finishes well inside the 50 s budget (Lambda CPU scales with memory)."
  type        = number
  default     = 2048
}

variable "timeout" {
  description = "Function timeout in seconds. Processing budget is 50 s; 60 s leaves room for the final database step."
  type        = number
  default     = 60
}

variable "api_id" {
  description = "ID of the HTTP API the gallery routes are added to."
  type        = string
}

variable "api_execution_arn" {
  description = "Execution ARN of the HTTP API, used to scope the Lambda invoke permission."
  type        = string
}

variable "authorizer_id" {
  description = "ID of the Cognito JWT authorizer protecting every gallery route."
  type        = string
}
