"""
Shared creation and removal of Cognito test users for the live integration tests.

Why this module exists
----------------------
The dev user pool sends mail through Cognito's built-in sender
(EmailSendingAccount = COGNITO_DEFAULT), which has a small daily limit for the
whole AWS account.  ``cognito.sign_up(...)`` costs one verification email per
user, so a test suite that signs up a user per test burns that limit and blocks
real sign-ups.

Test users are therefore created with ``admin_create_user(MessageAction="SUPPRESS")``,
which sends no email.  The suppression is a per-call argument only: no user pool,
SES or app-client setting is touched, and real users signing up through the app
still get their verification email.

The one exception is ``test_cognito_signup.py``, which keeps the real ``sign_up``
path on purpose (it proves real sign-up plus the PostConfirmation trigger).
``test_no_signup_calls_outside_the_signup_test.py`` fails if any other
integration file calls ``.sign_up(``.

What admin creation skips, and how it is made up
------------------------------------------------
``admin_create_user`` does not fire the PostConfirmation trigger, so the ``users``
row that ``cognito_post_confirmation`` inserts would be missing.  This module
inserts the same row with the same SQL (the handler's own ``_INSERT_SQL`` constant
is loaded, not copied) and the same parameters a real sign-up with only an email
produces.  PreTokenGeneration is unaffected: it still fires at login and reads
the Cognito attributes, exactly as for a real user.
"""

from __future__ import annotations

import functools
import importlib.util
import json
import os
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2]
_POST_CONFIRMATION_HANDLER = _SRC / "functions" / "cognito_post_confirmation" / "handler.py"
_HANDLER_LAYERS = ("observability", "db")


@functools.lru_cache(maxsize=None)
def post_confirmation_insert_sql() -> str:
    """Return the INSERT statement the cognito_post_confirmation Lambda runs."""
    for layer in _HANDLER_LAYERS:
        layer_path = str(_SRC / "layers" / layer)
        if layer_path not in sys.path:
            sys.path.insert(0, layer_path)
    spec = importlib.util.spec_from_file_location(
        "_post_confirmation_handler_for_integration_tests", _POST_CONFIRMATION_HANDLER
    )
    handler_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handler_module)
    return handler_module._INSERT_SQL


def create_confirmed_user(
    cognito_client, db_conn, *, user_pool_id: str, email: str, password: str
) -> str:
    """
    Create a confirmed Cognito user with a permanent password, send no email,
    and insert the users row PostConfirmation would have inserted.

    ``db_conn`` is a master-credential connection with autocommit on.
    Returns the new user's sub.
    """
    response = cognito_client.admin_create_user(
        UserPoolId=user_pool_id,
        Username=email,
        MessageAction="SUPPRESS",
        TemporaryPassword=password,
        UserAttributes=[
            {"Name": "email", "Value": email},
            {"Name": "email_verified", "Value": "true"},
        ],
    )
    sub = next(
        attribute["Value"]
        for attribute in response["User"]["Attributes"]
        if attribute["Name"] == "sub"
    )
    cognito_client.admin_set_user_password(
        UserPoolId=user_pool_id,
        Username=email,
        Password=password,
        Permanent=True,
    )
    with db_conn.cursor() as cur:
        cur.execute(post_confirmation_insert_sql(), (sub, email, None, None, None, None))
    return sub


def create_confirmed_user_with_env_connection(
    cognito_client, *, user_pool_id: str, email: str, password: str
) -> str:
    """
    Same as create_confirmed_user, for call sites that hold no database
    connection: opens a short-lived master connection from the AURORA_* and
    AWS_REGION environment variables and closes it afterwards.
    """
    import boto3
    import psycopg2

    secret = boto3.client("secretsmanager", region_name=os.environ["AWS_REGION"]).get_secret_value(
        SecretId=os.environ["AURORA_MASTER_SECRET_ARN"]
    )
    credentials = json.loads(secret["SecretString"])
    conn = psycopg2.connect(
        host=os.environ["AURORA_HOST"],
        port=int(os.environ["AURORA_PORT"]),
        dbname=os.environ["AURORA_DBNAME"],
        user=credentials["username"],
        password=credentials["password"],
    )
    conn.autocommit = True
    try:
        return create_confirmed_user(
            cognito_client, conn, user_pool_id=user_pool_id, email=email, password=password
        )
    finally:
        conn.close()


def delete_user(
    cognito_client, db_conn, *, user_pool_id: str, email: str, user_id: str | None
) -> None:
    """
    Remove a test user from Cognito and, when its sub is known, from the users
    table (dependent rows go with it through ON DELETE CASCADE).

    Failures are printed to stderr and never raised, so a teardown problem
    cannot mask the real test failure.  A user that is already gone is not an error.
    """
    try:
        cognito_client.admin_delete_user(UserPoolId=user_pool_id, Username=email)
    except Exception as exc:
        error_code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if error_code != "UserNotFoundException":
            print(f"WARN: teardown admin_delete_user({email!r}) failed: {exc}", file=sys.stderr)

    if user_id is None:
        return
    try:
        with db_conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE user_id = %s::uuid", (user_id,))
    except Exception as exc:
        print(f"WARN: teardown users DELETE({user_id!r}) failed: {exc}", file=sys.stderr)
