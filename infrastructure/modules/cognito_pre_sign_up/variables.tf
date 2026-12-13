variable "function_name" {
  description = "Name of the cognito_pre_sign_up Lambda function."
  type        = string
}

variable "filename" {
  description = "Path to the cognito_pre_sign_up deployment package .zip file."
  type        = string
}

variable "role_arn" {
  description = "ARN of the cognito_pre_sign_up IAM role (module.iam_roles.role_arns[\"cognito_pre_sign_up\"])."
  type        = string
}

variable "layers" {
  description = "Lambda layer ARNs. Pass the observability layer (init_logger)."
  type        = list(string)
  default     = []
}
