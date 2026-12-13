"""Tests for backfill_cognito_gender._push_to_cognito (phase 16, story F1.1)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import backfill_cognito_gender as script  # noqa: E402

POOL = "eu-central-1_TESTPOOL"
SUB = "0b9f2a4e-3c1d-4e5f-8a7b-9c0d1e2f3a4b"


def test_given_native_user_when_pushed_then_gender_written_to_resolved_username():
    cognito = MagicMock()
    cognito.list_users.return_value = {"Users": [{"Username": SUB}]}

    assert script._push_to_cognito(cognito, POOL, SUB, "Male", dry_run=False) is True

    cognito.admin_update_user_attributes.assert_called_once_with(
        UserPoolId=POOL,
        Username=SUB,
        UserAttributes=[{"Name": "gender", "Value": "Male"}],
    )


def test_given_google_user_when_pushed_then_gender_written_to_google_username():
    cognito = MagicMock()
    cognito.list_users.return_value = {"Users": [{"Username": "Google_1134567890"}]}

    assert script._push_to_cognito(cognito, POOL, SUB, "Female", dry_run=False) is True

    assert cognito.admin_update_user_attributes.call_args.kwargs["Username"] == "Google_1134567890"


def test_given_unknown_sub_when_pushed_then_reports_failure_without_update():
    cognito = MagicMock()
    cognito.list_users.return_value = {"Users": []}

    assert script._push_to_cognito(cognito, POOL, SUB, "Male", dry_run=False) is False

    cognito.admin_update_user_attributes.assert_not_called()


@pytest.mark.parametrize("bad_sub", ["user-sub-1234", 'x" or "1" = "1'])
def test_given_malformed_sub_when_pushed_then_reports_failure_and_cognito_untouched(bad_sub):
    cognito = MagicMock()

    assert script._push_to_cognito(cognito, POOL, bad_sub, "Male", dry_run=False) is False

    cognito.list_users.assert_not_called()
    cognito.admin_update_user_attributes.assert_not_called()


def test_given_dry_run_when_pushed_then_cognito_not_called():
    cognito = MagicMock()

    assert script._push_to_cognito(cognito, POOL, SUB, "Male", dry_run=True) is True

    cognito.list_users.assert_not_called()
    cognito.admin_update_user_attributes.assert_not_called()
