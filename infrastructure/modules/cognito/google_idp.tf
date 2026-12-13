# ---------------------------------------------------------------------------
# Google sign-in — story 16.F1.2
#
# Everything here exists only when var.enable_google_idp is true (dev true;
# prod false until prod exists), so a prod plan never reads the secret.
#
# The user pool itself is NOT touched by this file: the domain and the identity
# provider are separate resources, and the app client changes in app_clients.tf
# are all updatable in place. Do not add username_attributes, alias_attributes,
# schema or generate_secret changes to this story — each forces a pool or
# client replacement, which deletes every user.
#
# Secret handling: the Google client id and secret are read from Secrets
# Manager secret knotify/<env>/google-oauth (JSON keys client_id and
# client_secret). The aws_cognito_identity_provider resource stores them in
# provider_details, so they also end up in the Terraform state file. The state
# bucket is encrypted and access-controlled; never print them in logs.
# ---------------------------------------------------------------------------

locals {
  google_idp_count     = var.enable_google_idp ? 1 : 0
  cognito_domain_label = coalesce(var.cognito_domain_prefix, "knotify-${var.environment}")
}

data "aws_secretsmanager_secret_version" "google_oauth" {
  count     = local.google_idp_count
  secret_id = "knotify/${var.environment}/google-oauth"
}

resource "aws_cognito_user_pool_domain" "this" {
  count        = local.google_idp_count
  domain       = local.cognito_domain_label
  user_pool_id = aws_cognito_user_pool.this.id
}

resource "aws_cognito_identity_provider" "google" {
  count         = local.google_idp_count
  user_pool_id  = aws_cognito_user_pool.this.id
  provider_name = "Google"
  provider_type = "Google"

  provider_details = {
    client_id        = jsondecode(data.aws_secretsmanager_secret_version.google_oauth[0].secret_string)["client_id"]
    client_secret    = jsondecode(data.aws_secretsmanager_secret_version.google_oauth[0].secret_string)["client_secret"]
    authorize_scopes = "openid email profile"
  }

  # ONLY these three attributes may ever be mapped. Do NOT add given_name,
  # family_name, gender, birthdate or picture.
  #   - Names are write-once in the users table (first_name / last_name); a
  #     Google display name copied in at sign-up would lock the person out of
  #     entering their real name during onboarding.
  #   - Cognito rewrites every mapped attribute at EVERY federated login. The
  #     gender attribute is what our row-level-security claim (custom:user_sex
  #     in the pre-token Lambda) is built from, so mapping gender would let
  #     Google overwrite it on each login.
  attribute_mapping = {
    email          = "email"
    email_verified = "email_verified"
    username       = "sub"
  }
}
