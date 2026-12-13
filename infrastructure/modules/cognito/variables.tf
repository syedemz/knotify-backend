variable "name" {
  description = "Name for the Cognito User Pool (e.g. knotify-dev-user-pool)"
  type        = string
}

variable "post_confirmation_lambda_arn" {
  description = <<-EOT
    ARN of the cognito_post_confirmation Lambda function. Wired into the
    lambda_config.post_confirmation field on the User Pool. Pass in the
    unqualified function ARN (not the alias ARN) — Cognito invokes the
    function directly. In dev/prod environments this is
    module.cognito_post_confirmation.function_arn.
  EOT
  type        = string
}

variable "environment" {
  description = "Deployment environment (dev | prod). Used in resource names and tags."
  type        = string
}

variable "advanced_security_mode" {
  description = <<-EOT
    Cognito Advanced Security Mode. Valid values: OFF | AUDIT | ENFORCED.
    Default is AUDIT — the minimum required by the V2 PreTokenGeneration trigger
    (brainstorm B2). Upgrade to ENFORCED in the phase 11 hardening pass.
  EOT
  type        = string
  default     = "AUDIT"
}

variable "pre_token_generation_lambda_arn" {
  description = <<-EOT
    ARN of the cognito_pre_token_generation Lambda function. Wired into the
    lambda_config pre_token_generation_config block on the User Pool using
    lambda_version = "V2_0" (brainstorm B2). The V1 pre_token_generation field
    is explicitly forbidden — V2 is required for claimsAndScopeOverrideDetails.
    Pass in the unqualified function ARN (not the alias ARN) — Cognito invokes
    the function directly. In dev/prod environments this is
    module.cognito_pre_token_generation.function_arn.
  EOT
  type        = string
}

variable "enable_google_idp" {
  description = "Create the Cognito domain and the Google identity provider, and let the app client use the hosted-UI authorization-code flow. Reads secret knotify/<env>/google-oauth when true. Dev true; prod false until prod exists."
  type        = bool
  default     = false
}

variable "cognito_domain_prefix" {
  description = "Prefix of the Cognito hosted domain (<prefix>.auth.<region>.amazoncognito.com). Null means knotify-<environment>. Changing it changes the redirect URI that must be registered in Google Cloud Console."
  type        = string
  default     = null
}

variable "pre_sign_up_lambda_arn" {
  description = <<-EOT
    ARN of the cognito_pre_sign_up Lambda function (phase 16 story F1.3). Wired
    into lambda_config.pre_sign_up on the User Pool. Unqualified function ARN.
    In dev/prod environments this is module.cognito_pre_sign_up.function_arn.
  EOT
  type        = string
}
