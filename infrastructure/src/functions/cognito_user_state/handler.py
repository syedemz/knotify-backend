"""
knotify-cognito-user-state Lambda handler — story 9.3

Dispatches to Cognito IDP AdminDisableUser or AdminDeleteUser depending on
the input `mode` field.  Called twice by the account-deletion Step Functions
state machine:

  DisableCognitoUser  — mode="disable"  (early in workflow, prevents new sign-ins)
  DeleteCognitoUser   — mode="delete"   (late in workflow, removes Cognito record)

Idempotency contract:
  mode="disable": a user that no longer exists (the sub resolves to no Cognito
    user, or UserNotFoundException) and the "already disabled"
    NotAuthorizedException are treated as success.  The user is either already
    gone or already disabled — both are the desired end state.
  mode="delete":  a user that no longer exists is treated as no-op success.
    The user record is already absent, which is the desired end state.

The input `user_id` is the Cognito sub.  Every Admin* call needs the Cognito
*username*, which equals the sub only for native accounts (a Google account is
`Google_<id>`), so the username is looked up first with ListUsers
(knotify_obs.resolve_cognito_username).  Each user is deleted once, so this is
at most two lookups per account deletion (disable + delete).  A malformed
user_id raises ValueError before any Cognito call.

Google accounts (phase 16 F1.3):
  - A Google-only user (username Google_<id>) is disabled / deleted like any
    other user; the same Google account can sign up again afterwards (new sub).
  - mode="disable" on a native user linked to Google disables that one profile,
    so Google sign-in into it is refused too ("User is not enabled").
  - mode="delete" on a linked native user first removes the Google link
    (AdminDisableProviderForUser) and deletes the leftover Google_<id> profile,
    then deletes the native user.  See docs/GOOGLE_SIGN_IN.md.

Environment variables:
  USER_POOL_ID — Cognito User Pool ID (e.g. eu-central-1_XXXXXXXXX).
  LOG_LEVEL    — logging level (default: INFO).
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from knotify_obs import resolve_cognito_username

logger = logging.getLogger(__name__)
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

USER_POOL_ID: str = os.environ.get("USER_POOL_ID", "")

_GOOGLE_PREFIX = "Google_"

_VALID_MODES: frozenset[str] = frozenset({"disable", "delete"})

# ---------------------------------------------------------------------------
# Module-level singleton (cold-start optimisation)
# ---------------------------------------------------------------------------

_cognito_client = None


def _get_cognito_client():
    """Return a (possibly cached) boto3 Cognito IDP client."""
    global _cognito_client
    if _cognito_client is None:
        import boto3  # deferred — unavailable in unit-test environments

        _cognito_client = boto3.client("cognito-idp")
    return _cognito_client


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def handler(event: dict, context: Any) -> dict:
    """
    Lambda entry point.

    Input fields (both required):
      mode     — "disable" | "delete"
      user_id  — Cognito sub (UUID) of the user to act on

    Returns:
      {"user_id": <user_id>, "mode": <mode>}

    Raises:
      ValueError — if mode is not "disable" or "delete".  No Cognito API call
                   is made in this case.
    """
    mode: str = event.get("mode", "")
    if mode not in _VALID_MODES:
        raise ValueError(
            f"invalid_mode={mode!r}. Must be one of {sorted(_VALID_MODES)}"
        )

    user_id: str = event["user_id"]

    if mode == "disable":
        _disable_user(user_id)
    else:
        _delete_user(user_id)

    logger.info(
        "cognito_user_state_applied",
        extra={"mode": mode, "user_id": user_id},
    )

    return {"user_id": user_id, "mode": mode}


# ---------------------------------------------------------------------------
# Internal dispatch helpers
# ---------------------------------------------------------------------------


def _disable_user(user_id: str) -> None:
    """
    Call AdminDisableUser.  Idempotent:
      - sub resolves to no user, or UserNotFoundException → already gone; success.
      - NotAuthorizedException with "already disabled" → treat as success.
      - Any other exception    → re-raise.
    """
    from botocore.exceptions import ClientError

    client = _get_cognito_client()
    username = resolve_cognito_username(USER_POOL_ID, user_id, client=client)
    if username is None:
        logger.info(
            "cognito_disable_user_not_found_treated_as_success",
            extra={"user_id": user_id},
        )
        return
    try:
        client.admin_disable_user(UserPoolId=USER_POOL_ID, Username=username)
    except ClientError as exc:
        code: str = exc.response["Error"]["Code"]
        message: str = exc.response["Error"].get("Message", "")

        if code == "UserNotFoundException":
            logger.info(
                "cognito_disable_user_not_found_treated_as_success",
                extra={"user_id": user_id},
            )
            return

        if code == "NotAuthorizedException" and "already disabled" in message.lower():
            logger.info(
                "cognito_disable_user_already_disabled_treated_as_success",
                extra={"user_id": user_id},
            )
            return

        raise


def _linked_google_ids(client, username: str) -> list[str]:
    """Google ids linked to a native user (its `identities` attribute); [] for a Google_<id> profile."""
    if username.startswith(_GOOGLE_PREFIX):
        return []
    user = client.admin_get_user(UserPoolId=USER_POOL_ID, Username=username)
    for attribute in user.get("UserAttributes", []):
        if attribute["Name"] == "identities":
            return [
                identity["userId"]
                for identity in json.loads(attribute["Value"])
                if identity.get("providerName") == "Google"
            ]
    return []


def _ignore_missing(call, **kwargs) -> None:
    from botocore.exceptions import ClientError

    try:
        call(**kwargs)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("UserNotFoundException", "ResourceNotFoundException"):
            raise


def _unlink_google(client, username: str) -> None:
    """
    Remove the Google link(s) of a native user and delete the leftover Google_<id>
    profile, BEFORE the native user is deleted (phase 16 F1.3).

    The AWS docs do not say what AdminDeleteUser does to a linked identity.  A
    leftover Google_<id> profile would sign the same Google account in again as a
    separate user without a users row, so the link is removed explicitly with the
    documented AdminDisableProviderForUser, then the profile is deleted.  Every
    step is safe to repeat: if this Lambda step is retried after a partial run,
    the native user still exists and the remaining steps finish the job.
    """
    for google_id in _linked_google_ids(client, username):
        _ignore_missing(
            client.admin_disable_provider_for_user,
            UserPoolId=USER_POOL_ID,
            User={
                "ProviderName": "Google",
                "ProviderAttributeName": "Cognito_Subject",
                "ProviderAttributeValue": google_id,
            },
        )
        _ignore_missing(
            client.admin_delete_user,
            UserPoolId=USER_POOL_ID,
            Username=f"{_GOOGLE_PREFIX}{google_id}",
        )
        logger.info("cognito_google_link_removed", extra={"user_id": username})


def _delete_user(user_id: str) -> None:
    """
    Call AdminDeleteUser.  Idempotent:
      - sub resolves to no user, or UserNotFoundException -> already gone; no-op success.
      - a native user linked to Google is unlinked first (_unlink_google).
      - Any other exception   -> re-raise.
    """
    from botocore.exceptions import ClientError

    client = _get_cognito_client()
    username = resolve_cognito_username(USER_POOL_ID, user_id, client=client)
    if username is None:
        logger.info(
            "cognito_delete_user_not_found_treated_as_success",
            extra={"user_id": user_id},
        )
        return
    try:
        _unlink_google(client, username)
        client.admin_delete_user(UserPoolId=USER_POOL_ID, Username=username)
    except ClientError as exc:
        code: str = exc.response["Error"]["Code"]

        if code == "UserNotFoundException":
            logger.info(
                "cognito_delete_user_not_found_treated_as_success",
                extra={"user_id": user_id},
            )
            return

        raise
