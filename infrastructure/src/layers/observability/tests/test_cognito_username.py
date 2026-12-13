"""Unit tests for resolve_cognito_username (phase 16, story F1.1)."""

from unittest.mock import MagicMock, patch

import pytest

from knotify_obs import resolve_cognito_username

POOL = "eu-central-1_TESTPOOL"
SUB = "0b9f2a4e-3c1d-4e5f-8a7b-9c0d1e2f3a4b"


def _client_returning(users):
    client = MagicMock()
    client.list_users.return_value = {"Users": users}
    return client


def test_given_native_user_when_resolved_then_returns_username_and_filters_by_sub():
    client = _client_returning([{"Username": SUB}])

    assert resolve_cognito_username(POOL, SUB, client=client) == SUB

    client.list_users.assert_called_once_with(
        UserPoolId=POOL, Filter=f'sub = "{SUB}"', Limit=1
    )


def test_given_google_user_when_resolved_then_returns_the_google_username():
    client = _client_returning([{"Username": "Google_113456789012345678901"}])

    assert (
        resolve_cognito_username(POOL, SUB, client=client)
        == "Google_113456789012345678901"
    )


def test_given_unknown_sub_when_resolved_then_returns_none():
    client = _client_returning([])

    assert resolve_cognito_username(POOL, SUB, client=client) is None


def test_given_uppercase_uuid_when_resolved_then_accepted():
    client = _client_returning([{"Username": SUB}])

    assert resolve_cognito_username(POOL, SUB.upper(), client=client) == SUB


@pytest.mark.parametrize(
    "bad_sub",
    [
        "",
        "not-a-uuid",
        "user-sub-1234",
        SUB + "x",
        SUB[:-1],
        SUB.replace("-", ""),
        "{" + SUB + "}",
        "urn:uuid:" + SUB,
        SUB + "\n",
        '" or sub ^= "',  # filter injection: closes the quote
        SUB + '" or username ^= "Google',
        'x" or "1" = "1',
        "*",
        None,
        123,
    ],
)
def test_given_malformed_sub_when_resolved_then_raises_and_never_calls_cognito(bad_sub):
    client = MagicMock()

    with pytest.raises(ValueError):
        resolve_cognito_username(POOL, bad_sub, client=client)

    client.list_users.assert_not_called()


def test_given_no_client_when_resolved_then_builds_a_cognito_idp_client():
    fake = _client_returning([{"Username": SUB}])

    with patch("boto3.client", return_value=fake) as factory:
        assert resolve_cognito_username(POOL, SUB) == SUB

    factory.assert_called_once_with("cognito-idp")


def test_given_cognito_error_when_resolved_then_error_propagates():
    client = MagicMock()
    client.list_users.side_effect = RuntimeError("throttled")

    with pytest.raises(RuntimeError):
        resolve_cognito_username(POOL, SUB, client=client)
