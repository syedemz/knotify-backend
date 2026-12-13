"""
Resolve the Cognito *username* of a user from their `sub`.

Why this exists
---------------
Everywhere else in Knotify the user is identified by the Cognito `sub` (a UUID).
For a native (email/password) account the Cognito username happens to equal the
sub, but for a federated account it is `Google_<provider id>`.  Every Cognito
Admin* call takes a *username*, so passing the sub works for native users only
and fails with UserNotFoundException for a Google user.

ListUsers with a `sub = "<sub>"` filter returns the user whatever their username
is.  This is a lookup per call; see the callers for how rarely they run
(profile completion once per user, account deletion once per user, a one-off
backfill script).  Cognito's ListUsers has a low request-rate quota, so do not
call this on a hot path.

Public API:
  resolve_cognito_username(user_pool_id, sub, *, client=None) -> str | None
"""

from __future__ import annotations

import re
from typing import Any

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def resolve_cognito_username(
    user_pool_id: str,
    sub: str,
    *,
    client: Any = None,
) -> str | None:
    """
    Return the Cognito username for `sub`, or None when no such user exists.

    Raises ValueError when `sub` is not a canonical UUID.  The check is what
    keeps the value out of the filter expression unless it is harmless: a quote
    or any other character that could change the filter is rejected before any
    AWS call is made.

    `client` is an optional boto3 cognito-idp client; callers that already hold
    one pass it so no second client is built.
    """
    if not isinstance(sub, str) or not _UUID.fullmatch(sub):
        raise ValueError("sub must be a canonical UUID")

    if client is None:
        import boto3  # deferred — keeps the layer importable without AWS config

        client = boto3.client("cognito-idp")

    response = client.list_users(
        UserPoolId=user_pool_id,
        Filter=f'sub = "{sub}"',
        Limit=1,
    )
    users = response.get("Users", [])
    if not users:
        return None
    return users[0]["Username"]
