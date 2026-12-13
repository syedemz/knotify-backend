"""
cognito_pre_sign_up - Cognito PreSignUp trigger (phase 16, story F1.3).

Runs on every sign-up, so it is on the login path of every new user.

What it does
------------
PreSignUp_SignUp (native e-mail sign-up)
    Rejects with the message code EMAIL_USES_GOOGLE when the e-mail already
    belongs to a Google profile.  Without this, the person would get a second,
    unrelated account.

PreSignUp_ExternalProvider (first Google sign-in)
    1. Rejects (GOOGLE_EMAIL_NOT_VERIFIED) unless Google says email_verified is
       true.  Linking on an unverified e-mail would let anyone take over a
       native account by claiming its address.
    2. Looks up native users with the same e-mail (ListUsers, see "E-mail
       matching").
         - CONFIRMED native user  -> AdminLinkProviderForUser.  The person keeps
           their sub, profile, friends and chats.  The native user's own
           e-mail must also be verified.
         - UNCONFIRMED native user -> AdminDeleteUser, then sign-up continues.
           NEVER linked: anyone can register a victim's address without owning
           it, and linking would let them keep password access after the victim
           signs in with Google.
         - any other state, or more than one confirmed user -> rejected
           (EMAIL_ACCOUNT_NOT_LINKABLE); nothing is changed.
    3. No match: the event is returned untouched and Cognito creates the Google
       user as usual.

PreSignUp_AdminCreateUser
    Returned untouched.  It is IAM-authorised and used by operators and by the
    integration tests that create native users; the checks above do not apply.

Any other trigger source is rejected (UNSUPPORTED_SIGN_UP).

What happens after a link (relied on, from the AWS docs)
--------------------------------------------------------
After AdminLinkProviderForUser the handler returns the event normally.  Cognito
then tries to create the Google user, finds the identity it was just linked to
and fails that one sign-in attempt; the next attempt signs the person in to the
existing native user.  No second user is created.  This is documented in
"Linking federated users to an existing user profile" (the link may be made in
a pre sign-up trigger; the person "always signs in to that profile" afterwards)
and reported on AWS re:Post as a first-sign-in failure.  The handler does NOT
raise after linking: the frontend (18.F1.1) retries once on the Cognito error
text below, so the failure must come from Cognito itself.

    EXACT ERROR TEXT OF THE FIRST LOGIN AFTER LINKING:
        TO BE RECORDED FROM THE FIRST REAL DEV RUN (blocker in context.md:
        "F1.3 record the first-login error text").  Until then the text is
        assumed to contain "Already found an entry for username".

E-mail matching (case-insensitive)
----------------------------------
The e-mail is trimmed-free, lower-cased and validated before it is put in the
ListUsers filter.  Only characters from a safe set are accepted, so a quote, a
backslash, whitespace or a control character can never reach the filter string
(those e-mails are rejected on the Google path; on the native path they cannot
belong to a Google user, which passed the same check, so sign-up is allowed).
The Cognito docs say ListUsers searches are case-insensitive except username
and status; to avoid depending on that alone, every returned user is compared
again on the lower-cased e-mail attribute, and the live run uses a mixed-case
address to confirm the filter.

Failure policy: FAIL CLOSED for Google, FAIL OPEN for native sign-up
-------------------------------------------------------------------
Google / linking path: any error from a Cognito call (throttling, timeout,
permission) is logged with its error code and rejects the sign-up with
SIGN_UP_UNAVAILABLE.  Reason: if
the lookup fails on the Google path we cannot tell whether a native account
exists, and signing the person up anyway would either create a duplicate account
or leave an unconfirmed squatter alive.  Cost: during a Cognito API incident new
Google sign-ups fail; existing users are not affected (the trigger runs only at
sign-up) and the Lambda Errors alarm fires.  Native sign-up (PreSignUp_SignUp): if the EMAIL_USES_GOOGLE lookup fails, the
error is logged and the sign-up is ALLOWED.  A normal e-mail + password
sign-up is therefore never refused because of a Cognito API outage.  What is
lost is only the duplicate check; the native user must still confirm the
e-mail with a code, so this cannot be used to take over an account.  (If the
Lambda itself times out, Cognito refuses that one attempt; the user retries.)

Calls use short timeouts and no
retries because Cognito allows a trigger 5 seconds.

Logging: e-mail addresses, Google ids and usernames are never logged; only a
short SHA-256 fingerprint is, so a line can be matched to a user by an operator
who already knows the value.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from knotify_obs import init_logger

logger = init_logger("cognito_pre_sign_up")

GOOGLE_USERNAME_PREFIX = "Google_"
_GOOGLE_ID = re.compile(r"[A-Za-z0-9._-]{1,255}")
# Characters that cannot change a ListUsers filter string: no quote, backslash,
# whitespace or control character.  Cognito caps the whole filter at 256
# characters, which leaves 240 for the value.
_SAFE_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+")
_MAX_EMAIL_LENGTH = 240
_LIST_LIMIT = 60

_client = None


class SignUpRejected(Exception):
    """Raised to reject a sign-up.  Cognito shows the message (a stable code) to the app."""


def _get_client():
    global _client
    if _client is None:
        import boto3  # deferred - keeps the module importable without AWS config
        from botocore.config import Config

        _client = boto3.client(
            "cognito-idp",
            config=Config(
                connect_timeout=1,
                read_timeout=2,
                retries={"max_attempts": 1, "mode": "standard"},
            ),
        )
    return _client


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:8]


def _reject(code: str, **fields: Any) -> SignUpRejected:
    logger.warning("pre_sign_up_rejected", extra={"code": code, **fields})
    return SignUpRejected(code)


def _safe_email(raw: Any) -> str | None:
    """Lower-cased e-mail if it is safe to place in a filter, else None."""
    if not isinstance(raw, str) or len(raw) > _MAX_EMAIL_LENGTH:
        return None
    email = raw.lower()
    return email if _SAFE_EMAIL.fullmatch(email) else None


def _is_true(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.lower() == "true")


def _attribute(user: dict, name: str) -> str | None:
    for item in user.get("Attributes", []):
        if item["Name"] == name:
            return item["Value"]
    return None


def _users_with_email(client: Any, pool_id: str, email: str) -> list[dict]:
    response = client.list_users(
        UserPoolId=pool_id, Filter=f'email = "{email}"', Limit=_LIST_LIMIT
    )
    return [
        user
        for user in response.get("Users", [])
        if (_attribute(user, "email") or "").lower() == email
    ]


def _is_google_profile(user: dict) -> bool:
    return user["Username"].startswith(GOOGLE_USERNAME_PREFIX)


def _check_native_sign_up(event: dict, client: Any) -> None:
    email = _safe_email(event["request"]["userAttributes"].get("email"))
    if email is None:
        return  # cannot belong to a Google user: the Google path rejects such e-mails
    for user in _users_with_email(client, event["userPoolId"], email):
        if _is_google_profile(user):
            raise _reject("EMAIL_USES_GOOGLE", email=_fingerprint(email))


def _google_id(user_name: Any) -> str | None:
    if not isinstance(user_name, str) or not user_name.startswith(GOOGLE_USERNAME_PREFIX):
        return None
    google_id = user_name[len(GOOGLE_USERNAME_PREFIX):]
    return google_id if _GOOGLE_ID.fullmatch(google_id) else None


def _handle_google_sign_up(event: dict, client: Any) -> None:
    pool_id = event["userPoolId"]
    attributes = event["request"]["userAttributes"]

    google_id = _google_id(event.get("userName"))
    if google_id is None:
        raise _reject("UNSUPPORTED_SIGN_UP", reason="not_a_google_username")
    who = {"google_id": _fingerprint(google_id)}

    if not _is_true(attributes.get("email_verified")):
        raise _reject("GOOGLE_EMAIL_NOT_VERIFIED", **who)
    email = _safe_email(attributes.get("email"))
    if email is None:
        raise _reject("GOOGLE_EMAIL_INVALID", **who)

    native = [
        user
        for user in _users_with_email(client, pool_id, email)
        if not _is_google_profile(user)
    ]
    unconfirmed = [u for u in native if u["UserStatus"] == "UNCONFIRMED"]
    confirmed = [u for u in native if u["UserStatus"] == "CONFIRMED"]
    other_state = len(native) - len(unconfirmed) - len(confirmed)

    # Decide first, change nothing until every check has passed.
    if other_state or len(confirmed) > 1:
        raise _reject("EMAIL_ACCOUNT_NOT_LINKABLE", reason="state_or_ambiguous", **who)
    if confirmed and not _is_true(_attribute(confirmed[0], "email_verified")):
        raise _reject("EMAIL_ACCOUNT_NOT_LINKABLE", reason="native_email_unverified", **who)

    for user in unconfirmed:
        client.admin_delete_user(UserPoolId=pool_id, Username=user["Username"])
        logger.info(
            "pre_sign_up_unconfirmed_user_deleted",
            extra={"user": _fingerprint(user["Username"]), **who},
        )

    if confirmed:
        native_username = confirmed[0]["Username"]
        client.admin_link_provider_for_user(
            UserPoolId=pool_id,
            DestinationUser={
                "ProviderName": "Cognito",
                "ProviderAttributeValue": native_username,
            },
            SourceUser={
                "ProviderName": "Google",
                "ProviderAttributeName": "Cognito_Subject",
                "ProviderAttributeValue": google_id,
            },
        )
        logger.info(
            "pre_sign_up_google_linked",
            extra={"user": _fingerprint(native_username), **who},
        )
    else:
        logger.info("pre_sign_up_google_new_user", extra=who)


def handler(event: dict, context: Any) -> dict:
    """Cognito PreSignUp entrypoint.  Returns the event to allow, raises SignUpRejected to refuse."""
    from botocore.exceptions import BotoCoreError, ClientError

    source = event.get("triggerSource")
    if source == "PreSignUp_AdminCreateUser":
        return event
    if source not in ("PreSignUp_SignUp", "PreSignUp_ExternalProvider"):
        raise _reject("UNSUPPORTED_SIGN_UP", trigger_source=str(source))

    try:
        client = _get_client()
        if source == "PreSignUp_SignUp":
            _check_native_sign_up(event, client)
        else:
            _handle_google_sign_up(event, client)
    except (ClientError, BotoCoreError) as exc:
        code = (
            exc.response["Error"]["Code"]
            if isinstance(exc, ClientError)
            else type(exc).__name__
        )
        if source == "PreSignUp_SignUp":
            # Fail OPEN for native sign-ups: the only thing lost is the
            # EMAIL_USES_GOOGLE duplicate check, and the native user still has to
            # confirm the e-mail with a code, so no takeover is possible.
            logger.error(
                "pre_sign_up_native_check_skipped",
                extra={"error_code": code},
            )
            return event
        logger.error(
            "pre_sign_up_cognito_call_failed",
            extra={"trigger_source": source, "error_code": code},
        )
        raise SignUpRejected("SIGN_UP_UNAVAILABLE") from exc

    return event
