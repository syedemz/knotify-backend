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

## Account linking: the pre-sign-up trigger (story 16.F1.3)

Lambda `knotify-cognito-pre-sign-up-<env>` (`infrastructure/src/functions/cognito_pre_sign_up/handler.py`) is the pool's `pre_sign_up` trigger. Cognito runs it on sign-up only: `SignUp`, the first sign-in with Google, and `AdminCreateUser`. It never runs on password login, token refresh or password reset.

| Case | Result |
|---|---|
| `PreSignUp_ExternalProvider`, `email_verified` not true | rejected, message `GOOGLE_EMAIL_NOT_VERIFIED` |
| Google e-mail missing or unsafe for a filter | rejected, `GOOGLE_EMAIL_INVALID` |
| Same e-mail, one CONFIRMED native user with a verified e-mail | `AdminLinkProviderForUser`; the person keeps sub, username, attributes, password, profile, friends and chats |
| Same e-mail, only an UNCONFIRMED native user | that user is deleted, sign-up continues as a new Google user. Never linked. |
| Same e-mail, native user in any other state, or two confirmed users | rejected, `EMAIL_ACCOUNT_NOT_LINKABLE`, nothing changed |
| No native user | event returned untouched, Cognito creates the Google user |
| `PreSignUp_SignUp` with an e-mail that belongs to a Google profile | rejected, `EMAIL_USES_GOOGLE` |
| `PreSignUp_SignUp`, any other e-mail | event returned untouched (no auto-confirm, no auto-verify) |
| `PreSignUp_AdminCreateUser` | event returned untouched (operators and integration tests) |
| Any other trigger source, or an external user that is not `Google_<id>` | rejected, `UNSUPPORTED_SIGN_UP` |

Cognito shows the rejection as `PreSignUp failed with error <CODE>.`; the app matches on the code.

### What linking does (sources)

- `AdminLinkProviderForUser` with `DestinationUser = {ProviderName: Cognito, ProviderAttributeValue: <native username>}` and `SourceUser = {ProviderName: Google, ProviderAttributeName: Cognito_Subject, ProviderAttributeValue: <Google sub, the part of userName after Google_>}`. A pre sign-up trigger is a documented place to link ("Linking federated users to an existing user profile"; API reference `AdminLinkProviderForUser`, which requires `Cognito_Subject` for social providers). The doc states that after the match the person "always signs in to that profile", so no change to their sub, username, attributes or password is made: the link only adds an `identities` entry.
- The trigger returns the event normally after linking. Cognito then fails that one sign-in (reported on AWS re:Post as "Already found an entry for username"; recorded text still to be confirmed, see the handler docstring) and the next attempt signs in to the existing user. The frontend retries once (18.F1.1). The handler must not raise there, because the retry matches the Cognito text.
- AWS warns the API must only be used with trusted providers and attributes. Google is trusted only when `email_verified` is true; the native user's own `email_verified` must also be true.
- Why unconfirmed users are deleted and never linked: anyone can register an address they do not own, and linking would let them keep password access to the victim's account.

### E-mail matching and injection

The e-mail is lower-cased and must match a safe character set (no quote, backslash, whitespace or control character, at most 240 characters) before it enters `ListUsers` `Filter='email = "<email>"'`. The Cognito docs say searches are case-insensitive (only `username` and `status` are case-sensitive); each returned user is also compared again on the lower-cased attribute. Unit tests cover quote, backslash, `" or email ^= "` and newline injection.

### Failure policy

- Google and linking path: FAIL CLOSED. Any Cognito API error or timeout rejects the sign-up with `SIGN_UP_UNAVAILABLE` and is logged with its error code. Without the lookup we cannot tell whether a native account exists, so continuing could create a duplicate or leave an unconfirmed squatter alive. Existing users are unaffected; an alarm on the Lambda `Errors` metric fires.
- Native sign-up (`PreSignUp_SignUp`): FAIL OPEN. If the `EMAIL_USES_GOOGLE` lookup fails, the sign-up is allowed and an error is logged. A native sign-up is therefore never refused because of a Cognito API failure. Only the duplicate check is lost; the user still has to confirm the e-mail with a code. (If the Lambda itself exceeds Cognito's 5 seconds, that one attempt is refused by Cognito and the user retries.)
- Logs never contain e-mail addresses, Google ids or usernames, only 8-character SHA-256 fingerprints.

### IAM and wiring

Role `knotify-<env>-cognito-pre-sign-up`: `cognito-idp:ListUsers`, `AdminLinkProviderForUser`, `AdminDeleteUser` on the exact pool ARN, plus basic execution (outside the VPC, 5 s timeout, no environment variables: the pool id comes from the event). Only the role's inline policy depends on the pool ARN; the role, the Lambda and the pool's `lambda_config.pre_sign_up` do not, so there is no cycle (same pattern as `aurora_writer` and `cognito_user_state`). `lambda_config.pre_sign_up` is a plain updatable argument in the AWS provider (not ForceNew), so adding it updates the pool in place. `post_confirmation` and `pre_token_generation_config` (V2_0) stay as they were.

### Account deletion for Google accounts

`cognito_user_state` resolves the sub to the Cognito username first (F1.1).

- Google-only user (`Google_<id>`): AdminDisableUser and AdminDeleteUser work on that username (the docs allow disabling "the local profiles of federated user accounts"). After delete, the same Google account signs up again as a new user with a new sub.
- A user that is already gone (sub not found, or `UserNotFoundException`) counts as success.
- Native user linked to Google: the AWS docs do not say what `AdminDeleteUser` does to the linked identity. A leftover `Google_<id>` profile would let the same Google account sign in again as a separate user with no `users` row. So delete mode first calls `AdminDisableProviderForUser` (documented: "any link between that user and an existing user is removed") for each Google identity in the user's `identities` attribute, deletes the leftover `Google_<id>` profile, then deletes the native user. Each step tolerates "not found" and is safe to repeat; any other error fails the Step Functions step loudly.
- Disable mode on a linked native user disables that one profile, so Google sign-in into it is refused too.
- Verified against mocks only. The live check is listed in `context.md` Active blockers.
