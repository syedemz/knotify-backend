"""
Offline tests for cognito_test_users.py (no AWS, no database).

They pin the rules that keep the live integration suite from sending email:
test users are created with admin_create_user(MessageAction="SUPPRESS"), the
shared helper never calls sign_up, the users row the PostConfirmation trigger
would have inserted is inserted with that trigger's own SQL, and teardown removes
both the Cognito user and the row.
"""

from __future__ import annotations

import importlib.util
from unittest.mock import MagicMock

from . import cognito_test_users
from .cognito_test_users import create_confirmed_user, delete_user, post_confirmation_insert_sql

USER_POOL_ID = "eu-central-1_pool"
EMAIL = "knotify-test+abc@example.com"
PASSWORD = "Kn0tify!Test#abc"
SUB = "11111111-2222-3333-4444-555555555555"


def _cognito_client() -> MagicMock:
    client = MagicMock()
    client.admin_create_user.return_value = {
        "User": {
            "Attributes": [
                {"Name": "email", "Value": EMAIL},
                {"Name": "sub", "Value": SUB},
            ]
        }
    }
    return client


def _db_conn() -> tuple[MagicMock, MagicMock]:
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    return conn, cursor


def test_given_new_user_when_created_then_admin_create_user_suppresses_email():
    client = _cognito_client()
    conn, _ = _db_conn()

    create_confirmed_user(client, conn, user_pool_id=USER_POOL_ID, email=EMAIL, password=PASSWORD)

    client.admin_create_user.assert_called_once()
    kwargs = client.admin_create_user.call_args.kwargs
    assert kwargs["MessageAction"] == "SUPPRESS"
    assert kwargs["UserPoolId"] == USER_POOL_ID
    assert kwargs["Username"] == EMAIL
    assert {"Name": "email", "Value": EMAIL} in kwargs["UserAttributes"]
    assert {"Name": "email_verified", "Value": "true"} in kwargs["UserAttributes"]


def test_given_new_user_when_created_then_password_is_permanent_and_sub_returned():
    client = _cognito_client()
    conn, _ = _db_conn()

    sub = create_confirmed_user(client, conn, user_pool_id=USER_POOL_ID, email=EMAIL, password=PASSWORD)

    assert sub == SUB
    client.admin_set_user_password.assert_called_once_with(
        UserPoolId=USER_POOL_ID, Username=EMAIL, Password=PASSWORD, Permanent=True
    )


def test_given_new_user_when_created_then_sign_up_is_never_called():
    client = _cognito_client()
    conn, _ = _db_conn()

    create_confirmed_user(client, conn, user_pool_id=USER_POOL_ID, email=EMAIL, password=PASSWORD)

    client.sign_up.assert_not_called()
    client.admin_confirm_sign_up.assert_not_called()


def test_given_new_user_when_created_then_users_row_uses_post_confirmation_sql():
    client = _cognito_client()
    conn, cursor = _db_conn()

    create_confirmed_user(client, conn, user_pool_id=USER_POOL_ID, email=EMAIL, password=PASSWORD)

    handler_path = cognito_test_users._POST_CONFIRMATION_HANDLER
    spec = importlib.util.spec_from_file_location("_handler_under_test", handler_path)
    handler_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(handler_module)

    cursor.execute.assert_called_once_with(
        handler_module._INSERT_SQL, (SUB, EMAIL, None, None, None, None)
    )
    assert post_confirmation_insert_sql() == handler_module._INSERT_SQL


def test_given_user_when_deleted_then_cognito_user_and_users_row_are_removed():
    client = MagicMock()
    conn, cursor = _db_conn()

    delete_user(client, conn, user_pool_id=USER_POOL_ID, email=EMAIL, user_id=SUB)

    client.admin_delete_user.assert_called_once_with(UserPoolId=USER_POOL_ID, Username=EMAIL)
    sql, params = cursor.execute.call_args.args
    assert sql.startswith("DELETE FROM users WHERE user_id")
    assert params == (SUB,)


def test_given_cognito_delete_fails_when_deleted_then_users_row_is_still_removed():
    client = MagicMock()
    client.admin_delete_user.side_effect = RuntimeError("throttled")
    conn, cursor = _db_conn()

    delete_user(client, conn, user_pool_id=USER_POOL_ID, email=EMAIL, user_id=SUB)

    cursor.execute.assert_called_once()


def test_given_unknown_sub_when_deleted_then_only_cognito_user_is_removed():
    client = MagicMock()
    conn, cursor = _db_conn()

    delete_user(client, conn, user_pool_id=USER_POOL_ID, email=EMAIL, user_id=None)

    client.admin_delete_user.assert_called_once()
    cursor.execute.assert_not_called()
