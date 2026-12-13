"""
Unit tests for story 9.5 — soft_delete_aurora Lambda handler.

TDD: these tests were written BEFORE handler.py to drive the implementation.

Acceptance criteria tested:
  A. handler executes the §11.1 step-2 UPDATE SQL with correct columns set:
       deleted_at=NOW(), email=NULL, phone_number=NULL, photo_url=NULL,
       chosen_profile_avatar=NULL, preferences='{}', preference_vector=NULL,
       username='[deleted-user]', first_name='Deleted', last_name='User'
       WHERE user_id=:id AND deleted_at IS NULL
  B. The UPDATE is conditional on deleted_at IS NULL so a second invocation
     on an already-soft-deleted user returns rows_affected=0 (idempotent no-op).
  C. handler returns {"user_id": ..., "rows_affected": <int>} on success.
  D. handler returns rows_affected=1 when the row exists and is not yet deleted.
  E. handler returns rows_affected=0 when the row is already soft-deleted.
  F. A missing user_id in the event raises KeyError.
  G. DB errors propagate — they are NOT silently swallowed.
  H. The UPDATE uses a parameterised query (no string interpolation of user_id).
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import MagicMock, patch, call

import pytest

# ---------------------------------------------------------------------------
# Environment variables required before module import
# ---------------------------------------------------------------------------

os.environ.setdefault("DB_SECRET_NAME", "knotify-test-app-user-credential")
os.environ.setdefault("AURORA_HOST", "localhost")
os.environ.setdefault("AURORA_PORT", "5432")
os.environ.setdefault("AURORA_DBNAME", "knotify_test")
os.environ.setdefault("AWS_DEFAULT_REGION", "eu-central-1")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_event(user_id: str = "550e8400-e29b-41d4-a716-446655440000") -> dict:
    """Build a minimal Step Functions task input event."""
    return {"user_id": user_id}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_conn():
    """
    Patch handler._get_conn so no real DB call is made and the module-level
    connection cache is bypassed entirely.

    The cursor is returned from conn.cursor() which is called as a context
    manager (`with conn.cursor() as cur:`).  We configure mock_cursor as both
    the return value of cursor() AND the context-manager __enter__ value so
    that `cur` inside the handler is this mock_cursor.

    Default rowcount=1 (UPDATE matched one row).  Tests that need rowcount=0
    set mock_cursor.rowcount = 0 before calling the handler.
    """
    mock_cursor = MagicMock()
    # `with conn.cursor() as cur:` calls cursor().__enter__()
    mock_cursor.__enter__ = MagicMock(return_value=mock_cursor)
    mock_cursor.__exit__ = MagicMock(return_value=False)
    mock_cursor.rowcount = 1

    mock_connection = MagicMock()
    mock_connection.closed = False
    # cursor() returns mock_cursor; mock_cursor is its own context manager.
    mock_connection.cursor.return_value = mock_cursor

    with patch(
        "soft_delete_aurora.handler._get_conn",
        return_value=mock_connection,
    ):
        yield mock_connection, mock_cursor


# ---------------------------------------------------------------------------
# Test A: correct SQL columns are set
# ---------------------------------------------------------------------------


def test_given_fresh_user_when_handler_called_then_update_sets_all_pii_columns_null(
    mock_conn,
):
    """
    AC-A: the executed SQL UPDATE sets deleted_at, nulls PII columns, and resets
    username/first_name/last_name to sentinel values.
    """
    from soft_delete_aurora import handler

    mock_connection, mock_cursor = mock_conn
    handler.handler(_make_event(), None)

    # The cursor must have been used (execute called at least once).
    assert mock_cursor.execute.called, "cursor.execute was never called"

    # Inspect the SQL string passed to execute.
    executed_sql: str = mock_cursor.execute.call_args[0][0].lower()

    # All required columns must appear in the SET clause.
    for col in (
        "deleted_at",
        "email",
        "phone_number",
        "photo_url",
        "chosen_profile_avatar",
        "preferences",
        "preference_vector",
        "username",
        "first_name",
        "last_name",
    ):
        assert col in executed_sql, f"Column '{col}' missing from UPDATE SQL"

    # WHERE clause must guard on deleted_at IS NULL (idempotency guard).
    assert "deleted_at is null" in executed_sql, (
        "UPDATE SQL must have WHERE deleted_at IS NULL guard"
    )


def test_given_handler_when_update_runs_then_avatar_active_is_cleared_with_avatar(
    mock_conn,
):
    """
    Story 16.F2.1: the users CHECK forbids avatar_active without an avatar, so
    the UPDATE that nulls chosen_profile_avatar must also clear avatar_active.
    """
    from soft_delete_aurora import handler

    _, mock_cursor = mock_conn
    handler.handler(_make_event(), None)

    sql = " ".join(mock_cursor.execute.call_args[0][0].lower().split())
    assert "avatar_active = false" in sql, "UPDATE must set avatar_active = false"



# ---------------------------------------------------------------------------
# Test B/C/D: happy path — fresh user returns rows_affected=1
# ---------------------------------------------------------------------------


def test_given_fresh_user_when_handler_called_then_returns_rows_affected_one(
    mock_conn,
):
    """
    AC-C + AC-D: handler returns {"user_id": ..., "rows_affected": 1} for a
    fresh (not yet soft-deleted) user.
    """
    from soft_delete_aurora import handler

    mock_connection, mock_cursor = mock_conn
    mock_cursor.rowcount = 1

    result = handler.handler(_make_event(user_id="aaaaaaaa-0000-0000-0000-000000000001"), None)

    assert result["user_id"] == "aaaaaaaa-0000-0000-0000-000000000001"
    assert result["rows_affected"] == 1


# ---------------------------------------------------------------------------
# Test B/C/E: idempotent — already-soft-deleted returns rows_affected=0
# ---------------------------------------------------------------------------


def test_given_already_deleted_user_when_handler_called_then_returns_rows_affected_zero(
    mock_conn,
):
    """
    AC-B + AC-E: when the row has deleted_at already set the WHERE guard
    prevents the UPDATE from matching any row.  rows_affected=0 is returned
    as a success (no-op), not an error.
    """
    from soft_delete_aurora import handler

    mock_connection, mock_cursor = mock_conn
    mock_cursor.rowcount = 0

    result = handler.handler(_make_event(user_id="bbbbbbbb-0000-0000-0000-000000000002"), None)

    assert result["user_id"] == "bbbbbbbb-0000-0000-0000-000000000002"
    assert result["rows_affected"] == 0


# ---------------------------------------------------------------------------
# Test F: missing user_id raises KeyError
# ---------------------------------------------------------------------------


def test_given_event_without_user_id_when_handler_called_then_raises():
    """
    AC-F: a missing user_id field in the event must raise — do NOT swallow it.
    Step Functions will mark the task as failed, enabling retry logic.
    """
    from soft_delete_aurora import handler

    with pytest.raises(KeyError):
        handler.handler({}, None)


# ---------------------------------------------------------------------------
# Test G: DB errors propagate
# ---------------------------------------------------------------------------


def test_given_db_error_when_handler_called_then_exception_propagates(mock_conn):
    """
    AC-G: a psycopg2 OperationalError (e.g. lost connection) must propagate
    rather than being swallowed.  Step Functions needs the exception to trigger
    retry / Catch logic.
    """
    import psycopg2

    from soft_delete_aurora import handler

    mock_connection, mock_cursor = mock_conn
    mock_cursor.execute.side_effect = psycopg2.OperationalError("connection lost")

    with pytest.raises(psycopg2.OperationalError):
        handler.handler(_make_event(), None)


# ---------------------------------------------------------------------------
# Test H: parameterised query — user_id is NOT interpolated into the string
# ---------------------------------------------------------------------------


def test_given_handler_when_execute_called_then_user_id_is_passed_as_parameter(
    mock_conn,
):
    """
    AC-H: the user_id is passed as a bind parameter to cursor.execute, NOT
    embedded in the SQL string.  This prevents SQL injection.
    """
    from soft_delete_aurora import handler

    mock_connection, mock_cursor = mock_conn
    test_user_id = "cccccccc-1234-1234-1234-cccccccccccc"

    handler.handler(_make_event(user_id=test_user_id), None)

    # Execute must have been called with at least 2 positional arguments:
    # (sql_string, params_tuple_or_dict).
    call_args = mock_cursor.execute.call_args
    assert len(call_args[0]) >= 2, (
        "cursor.execute was not called with a params argument — user_id must be parameterised"
    )

    # The user_id must appear in the params, NOT in the SQL string.
    sql_string: str = call_args[0][0]
    params = call_args[0][1]

    assert test_user_id not in sql_string, (
        "user_id must NOT be interpolated into the SQL string (SQL injection risk)"
    )
    # params can be a tuple, list, or dict — check containment accordingly.
    if isinstance(params, dict):
        assert test_user_id in params.values(), "user_id not found in params dict values"
    else:
        assert test_user_id in params, "user_id not found in params tuple/list"


# ---------------------------------------------------------------------------
# Test: connection is rolled back on exception (no partial writes)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Hotfix #6: post-commit refresh_deck_view async invoke
# ---------------------------------------------------------------------------


def test_given_rows_affected_when_handler_completes_then_refresh_lambda_is_invoked(mock_conn):
    """
    Hotfix #6: when the soft-delete actually changes a row, the handler must
    async-invoke the refresh_deck_view Lambda so deck_view stops carrying the
    soft-deleted user immediately (instead of waiting up to 15 minutes for the
    scheduled refresh).
    """
    from soft_delete_aurora import handler

    mock_connection, mock_cursor = mock_conn
    mock_cursor.rowcount = 1

    fake_client = MagicMock()
    with patch.object(handler, "_REFRESH_LAMBDA_ARN", "arn:aws:lambda:eu-central-1:1:function:refresh"), \
         patch("soft_delete_aurora.handler.boto3.client", return_value=fake_client) as mock_boto:
        handler.handler(_make_event(), None)

    mock_boto.assert_called_once_with("lambda")
    fake_client.invoke.assert_called_once()
    kwargs = fake_client.invoke.call_args.kwargs
    assert kwargs["FunctionName"] == "arn:aws:lambda:eu-central-1:1:function:refresh"
    assert kwargs["InvocationType"] == "Event"


def test_given_zero_rows_affected_when_handler_completes_then_refresh_lambda_is_not_invoked(mock_conn):
    """
    Hotfix #6: a re-invocation on an already-soft-deleted user (rowcount=0) must
    NOT trigger the refresh — there is no MV staleness to clear.
    """
    from soft_delete_aurora import handler

    mock_connection, mock_cursor = mock_conn
    mock_cursor.rowcount = 0

    fake_client = MagicMock()
    with patch.object(handler, "_REFRESH_LAMBDA_ARN", "arn:aws:lambda:eu-central-1:1:function:refresh"), \
         patch("soft_delete_aurora.handler.boto3.client", return_value=fake_client):
        handler.handler(_make_event(), None)

    fake_client.invoke.assert_not_called()


def test_given_refresh_arn_unset_when_rows_affected_then_invoke_is_skipped(mock_conn):
    """
    Hotfix #6: when REFRESH_LAMBDA_ARN is the empty string the handler skips
    the invoke and logs a warning. Mirrors the profile handler's contract.
    """
    from soft_delete_aurora import handler

    mock_connection, mock_cursor = mock_conn
    mock_cursor.rowcount = 1

    with patch.object(handler, "_REFRESH_LAMBDA_ARN", ""), \
         patch("soft_delete_aurora.handler.boto3.client") as mock_boto:
        handler.handler(_make_event(), None)

    mock_boto.assert_not_called()


def test_given_refresh_invoke_fails_when_handler_completes_then_aurora_result_still_returned(mock_conn):
    """
    Hotfix #6: a failure in the async invoke (transient AWS error, IAM blip)
    is best-effort — it must be swallowed so the Aurora commit's success is
    still returned to Step Functions.
    """
    from soft_delete_aurora import handler

    mock_connection, mock_cursor = mock_conn
    mock_cursor.rowcount = 1

    fake_client = MagicMock()
    fake_client.invoke.side_effect = RuntimeError("AWS hiccup")

    with patch.object(handler, "_REFRESH_LAMBDA_ARN", "arn:aws:lambda:eu-central-1:1:function:refresh"), \
         patch("soft_delete_aurora.handler.boto3.client", return_value=fake_client):
        result = handler.handler(_make_event(), None)

    assert result["rows_affected"] == 1


def test_given_db_error_during_update_when_handler_called_then_connection_is_rolled_back(mock_conn):
    """
    The connection must be rolled back if the UPDATE raises so that the
    BEGIN/SET-LOCAL transaction state opened by knotify_db.rls_context does
    not leak across invocations.  The rollback is owned by rls_context, but
    the contract this test enforces (rollback called) holds either way.
    """
    import psycopg2

    from soft_delete_aurora import handler

    mock_connection, mock_cursor = mock_conn

    def _side_effect(sql, *args, **kwargs):
        s = sql.lower()
        # rls_context's BEGIN and SET LOCAL must succeed so the inner
        # try/except is reached; only the actual UPDATE fails.
        if "update users" in s:
            raise psycopg2.OperationalError("boom")
        return None

    mock_cursor.execute.side_effect = _side_effect

    with pytest.raises(psycopg2.OperationalError):
        handler.handler(_make_event(), None)

    mock_connection.rollback.assert_called_once()


# ---------------------------------------------------------------------------
# Story 16.F7.1: photo and document rows and the privacy columns
# ---------------------------------------------------------------------------


def _statements(mock_cursor) -> list[str]:
    return [" ".join(c[0][0].lower().split()) for c in mock_cursor.execute.call_args_list]


def test_given_handler_when_it_runs_then_photo_document_and_grant_rows_are_deleted_before_the_update(
    mock_conn,
):
    from soft_delete_aurora import handler

    _, mock_cursor = mock_conn
    handler.handler(_make_event(), None)

    statements = _statements(mock_cursor)
    assert any(s.startswith("delete from user_photos where user_id") for s in statements)
    assert any(s.startswith("delete from identity_documents where user_id") for s in statements)
    assert any(s.startswith("delete from photo_access_grants") for s in statements)
    assert statements[-1].startswith("update users"), "the UPDATE must run last (rowcount is read from it)"


def test_given_handler_when_update_runs_then_file_keys_and_privacy_columns_are_reset(mock_conn):
    from soft_delete_aurora import handler

    _, mock_cursor = mock_conn
    handler.handler(_make_event(), None)

    update = _statements(mock_cursor)[-1]
    assert "selfie_key = null" in update
    assert "profile_image_keys = '{}'::text[]" in update
    assert "public_photos_visible = false" in update
    assert "friends_photos_visible = false" in update
    assert "avatar_active = false" in update


def test_given_handler_when_row_deletes_run_then_user_id_is_a_parameter_never_interpolated(mock_conn):
    from soft_delete_aurora import handler

    user_id = "550e8400-e29b-41d4-a716-446655440000"
    _, mock_cursor = mock_conn
    handler.handler(_make_event(user_id), None)

    for call_args in mock_cursor.execute.call_args_list:
        assert user_id not in call_args[0][0]
