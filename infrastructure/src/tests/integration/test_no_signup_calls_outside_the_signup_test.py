"""
Guard: only test_cognito_signup.py may call Cognito's real sign_up.

The dev user pool sends mail through Cognito's built-in sender, which has a small
account-wide daily limit.  Every sign_up call sends a verification email, so a
test that signs a user up burns that limit and blocks real sign-ups.  Create test
users with cognito_test_users.create_confirmed_user (admin_create_user with
MessageAction="SUPPRESS") instead.
"""

from __future__ import annotations

import ast
from pathlib import Path

INTEGRATION_DIR = Path(__file__).resolve().parent
THE_ONE_SIGNUP_TEST = "test_cognito_signup.py"


def _sign_up_call_lines(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "sign_up"
    ]


def test_given_integration_files_when_scanned_then_only_the_signup_test_calls_sign_up():
    offenders = {
        path.name: lines
        for path in sorted(INTEGRATION_DIR.glob("*.py"))
        if path.name != THE_ONE_SIGNUP_TEST and (lines := _sign_up_call_lines(path))
    }

    assert not offenders, (
        "These files call .sign_up(), which sends a verification email through the "
        f"limited Cognito default sender: {offenders}.  Use "
        "cognito_test_users.create_confirmed_user instead."
    )


def test_given_the_signup_test_when_scanned_then_it_still_uses_the_real_sign_up_path():
    assert _sign_up_call_lines(INTEGRATION_DIR / THE_ONE_SIGNUP_TEST)
