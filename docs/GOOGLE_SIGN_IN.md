# Google sign-in (phase 16, story 16.F1.2)

Terraform creates the Cognito hosted domain, the Google identity provider and the OAuth settings on the app client. It does not create the Google OAuth client; the owner does that once in Google Cloud Console.

Everything is switched by `enable_google_idp` in `modules/cognito` (dev `true`, prod `false` until prod exists).

## What Terraform creates (dev)

| Resource | Value |
|---|---|
| Domain | `knotify-dev.auth.eu-central-1.amazoncognito.com` (prefix variable `cognito_domain_prefix`, default `knotify-<env>`) |
| Identity provider | `Google`, scopes `openid email profile` |
| App client | `knotify-dev-app`: providers `COGNITO` + `Google`, authorization-code flow, scopes `openid email profile aws.cognito.signin.user.admin`, callback `knotify://callback/`, logout `knotify://signout/`. Still a public client (PKCE, no secret); SRP login unchanged. |
| Output `cognito_domain` | The hosted domain without scheme, for the frontend OAuth config |

The attribute mapping is only `email`, `email_verified` and `username = sub`. Never map names, gender, birthdate or picture: names are write-once in `users`, and Cognito rewrites mapped attributes at every login, which would overwrite the `gender` attribute our RLS claim is built from.

## Owner steps in Google Cloud Console

1. Open Google Cloud Console, select the project, go to APIs and Services, then OAuth consent screen. Set the app name, support e-mail and publish status. Add the scopes `openid`, `email` and `profile` (non-sensitive scopes, no Google review needed).
2. Go to APIs and Services, Credentials, Create credentials, OAuth client ID. Application type: **Web application**.
3. Under **Authorized redirect URIs** add exactly:
   `https://knotify-dev.auth.eu-central-1.amazoncognito.com/oauth2/idpresponse`
   (general form: `https://<cognito_domain output>/oauth2/idpresponse`). If the redirect URI of an existing client is not listed, Google answers `redirect_uri_mismatch`.
4. Authorized JavaScript origins: add `https://knotify-dev.auth.eu-central-1.amazoncognito.com`.
5. Save, then store the client id and secret in Secrets Manager secret `knotify/<env>/google-oauth` (region eu-central-1) as JSON with the keys `client_id` and `client_secret`.
6. Repeat with the prod domain and a `knotify/prod/google-oauth` secret before turning `enable_google_idp` on for prod.

Google's consent screen shows the `amazoncognito.com` domain until a custom domain is added to the Cognito pool. If the prefix `knotify-dev` is ever taken, pick another `cognito_domain_prefix` and register the new redirect URI in Google Cloud.

## Secrets and Terraform state

Terraform reads the secret with a `aws_secretsmanager_secret_version` data source (only when `enable_google_idp` is true). The `aws_cognito_identity_provider` resource keeps the client id and secret in `provider_details`, so **they are also stored in the Terraform state file** (encrypted, access-controlled bucket). Never print them in logs or commit them. After rotating the secret in Google, update Secrets Manager and re-apply Terraform.

## Safety

Do not change `username_attributes`, `alias_attributes`, user pool `schema` or `generate_secret` on the pool or client: each forces replacement and replacing the pool deletes every user. The Google changes only add the domain and identity provider and update the app client in place. Always read the `Plan (dev)` output and confirm the user pool shows `will be updated in-place` or no change, never `must be replaced`.
