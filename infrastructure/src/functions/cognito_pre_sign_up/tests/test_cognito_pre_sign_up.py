"""
Unit tests for story 16.F1.3 - cognito_pre_sign_up handler.

Every branch of the pre-sign-up trigger is covered with a mocked cognito-idp
client (the only external collaborator).  The live behaviour of Cognito
(linking, the one-time "Already found an entry" failure, case-insensitive
filtering) is checked in the post-merge manual runs listed in context.md.
"""

from __future__ import annotations

import copy
import os
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

os.environ.setdefault("AWS_DEFAULT_REGION", "eu-central-1")
os.environ.setdefault("POWERTOOLS_DEV", "true")

POOL = "eu-central-1_TESTPOOL"
GOOGLE_ID = "113456789012345678901"
NATIVE_USERNAME = "5d6e7f80-91a2-4b3c-8d4e-5f6071829304"
EMAIL = "alice@example.com"


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _event(source: str, user_name: str, attrs: dict) -> dict:
    return {
        "version": "1",
        "triggerSource": source,
        "region": "eu-central-1",
        "userPoolId": POOL,
        "userName": user_name,
        "request": {"userAttributes": attrs},
        "response": {"autoConfirmUser": False, "autoVerifyEmail": False},
    }


def google_event(email="alice@example.com", email_verified="true", user_name=None) -> dict:
    attrs = {}
    if email is not None:
        attrs["email"] = email
    if email_verified is not None:
        attrs["email_verified"] = email_verified
    return _event(
        "PreSignUp_ExternalProvider",
        user_name if user_name is not None else f"Google_{GOOGLE_ID}",
        attrs,
    )


def native_event(email="alice@example.com") -> dict:
    return _event("PreSignUp_SignUp", "ignored-username", {"email": email})


def cognito_user(
    username=NATIVE_USERNAME,
    status="CONFIRMED",
    email=EMAIL,
    email_verified="true",
) -> dict:
    attributes = [{"Name": "sub", "Value": username}]
    if email is not None:
        attributes.append({"Name": "email", "Value": email})
    if email_verified is not None:
        attributes.append({"Name": "email_verified", "Value": email_verified})
    return {"Username": username, "UserStatus": status, "Attributes": attributes}


def client_error(code="InternalErrorException") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "boom"}}, "op")


@pytest.fixture()
def cognito():
    """A mocked cognito-idp client; ListUsers returns nobody by default."""
    from cognito_pre_sign_up import handler

    client = MagicMock()
    client.list_users.return_value = {"Users": []}
    with patch.object(handler, "_get_client", return_value=client):
        yield client


@pytest.fixture()
def run(cognito):
    from cognito_pre_sign_up import handler

    def _run(event):
        return handler.handler(event, None)

    return _run


def rejected_code(run, event) -> str:
    from cognito_pre_sign_up.handler import SignUpRejected

    with pytest.raises(SignUpRejected) as info:
        run(event)
    return str(info.value)


def no_writes(cognito) -> None:
    cognito.admin_link_provider_for_user.assert_not_called()
    cognito.admin_delete_user.assert_not_called()


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


def test_given_admin_create_user_when_triggered_then_event_returned_and_cognito_untouched(
    cognito, run
):
    event = _event("PreSignUp_AdminCreateUser", "someone", {"email": EMAIL})

    assert run(event) is event
    cognito.list_users.assert_not_called()
    no_writes(cognito)


def test_given_unknown_trigger_source_when_triggered_then_rejected_fail_closed(cognito, run):
    event = _event("PreSignUp_Something", "x", {"email": EMAIL})

    assert rejected_code(run, event) == "UNSUPPORTED_SIGN_UP"
    cognito.list_users.assert_not_called()


# ---------------------------------------------------------------------------
# Native sign-up (PreSignUp_SignUp)
# ---------------------------------------------------------------------------


def test_given_native_signup_with_unused_email_when_triggered_then_event_returned(cognito, run):
    event = native_event("Alice@Example.com")

    assert run(event) is event
    cognito.list_users.assert_called_once_with(
        UserPoolId=POOL, Filter='email = "alice@example.com"', Limit=60
    )
    no_writes(cognito)


def test_given_native_signup_email_owned_by_google_user_when_triggered_then_email_uses_google(
    cognito, run
):
    cognito.list_users.return_value = {
        "Users": [cognito_user(username=f"Google_{GOOGLE_ID}", status="EXTERNAL_PROVIDER")]
    }

    assert rejected_code(run, native_event()) == "EMAIL_USES_GOOGLE"
    no_writes(cognito)


def test_given_google_email_stored_in_other_case_when_native_signup_then_still_email_uses_google(
    cognito, run
):
    cognito.list_users.return_value = {
        "Users": [
            cognito_user(
                username=f"Google_{GOOGLE_ID}",
                status="EXTERNAL_PROVIDER",
                email="ALICE@Example.COM",
            )
        ]
    }

    assert rejected_code(run, native_event("alice@example.com")) == "EMAIL_USES_GOOGLE"


def test_given_native_signup_email_owned_only_by_native_user_when_triggered_then_event_returned(
    cognito, run
):
    cognito.list_users.return_value = {"Users": [cognito_user()]}
    event = native_event()

    assert run(event) is event
    no_writes(cognito)


def test_given_native_signup_with_unsafe_email_when_triggered_then_no_lookup_and_allowed(
    cognito, run
):
    event = native_event('a"b@example.com')

    assert run(event) is event
    cognito.list_users.assert_not_called()


def test_given_cognito_error_when_native_signup_then_allowed_fail_open(cognito, run):
    cognito.list_users.side_effect = client_error("TooManyRequestsException")
    event = native_event()

    assert run(event) is event
    no_writes(cognito)


def test_given_fresh_email_when_native_signup_then_event_returned_unchanged(cognito, run):
    event = native_event("brand.new@example.com")
    before = copy.deepcopy(event)

    result = run(event)

    assert result == before
    assert result["response"] == {"autoConfirmUser": False, "autoVerifyEmail": False}
    no_writes(cognito)


def test_given_admin_create_user_when_triggered_then_event_unchanged(cognito, run):
    event = _event("PreSignUp_AdminCreateUser", "someone", {"email": "it@example.com"})
    before = copy.deepcopy(event)

    assert run(event) == before


# ---------------------------------------------------------------------------
# Google sign-up: the email must be verified and safe
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["false", "False", "", "yes", "1", None, False])
def test_given_google_email_not_verified_when_triggered_then_rejected_without_cognito_calls(
    cognito, run, value
):
    assert rejected_code(run, google_event(email_verified=value)) == "GOOGLE_EMAIL_NOT_VERIFIED"
    cognito.list_users.assert_not_called()
    no_writes(cognito)


@pytest.mark.parametrize("value", ["true", "True", True])
def test_given_google_email_verified_when_triggered_then_accepted(cognito, run, value):
    event = google_event(email_verified=value)

    assert run(event) is event


@pytest.mark.parametrize(
    "email",
    [
        None,
        "",
        "no-at-sign",
        "@example.com",
        "alice@",
        "a@b@example.com",
        'a"b@example.com',
        "a\\b@example.com",
        'x" or email ^= "@example.com',
        'x"@example.com',
        "a b@example.com",
        "a\nb@example.com",
        "a\tb@example.com",
        "a@example.com\n",
        "a" * 250 + "@example.com",
    ],
)
def test_given_unsafe_or_missing_google_email_when_triggered_then_rejected_without_lookup(
    cognito, run, email
):
    assert rejected_code(run, google_event(email=email)) == "GOOGLE_EMAIL_INVALID"
    cognito.list_users.assert_not_called()
    no_writes(cognito)


@pytest.mark.parametrize(
    "user_name",
    ["", "Facebook_1234", "google_1234", "Google_", "Google_a b", 'Google_1"2', "1234"],
)
def test_given_external_user_that_is_not_a_google_id_when_triggered_then_rejected(
    cognito, run, user_name
):
    assert rejected_code(run, google_event(user_name=user_name)) == "UNSUPPORTED_SIGN_UP"
    cognito.list_users.assert_not_called()


# ---------------------------------------------------------------------------
# Google sign-up: no existing account
# ---------------------------------------------------------------------------


def test_given_google_signup_with_unused_email_when_triggered_then_event_returned_untouched(
    cognito, run
):
    event = google_event(email="Alice@Example.com")

    assert run(event) is event
    cognito.list_users.assert_called_once_with(
        UserPoolId=POOL, Filter='email = "alice@example.com"', Limit=60
    )
    no_writes(cognito)
    assert event["response"] == {"autoConfirmUser": False, "autoVerifyEmail": False}


# ---------------------------------------------------------------------------
# Google sign-up: CONFIRMED native user -> link
# ---------------------------------------------------------------------------


def test_given_confirmed_native_user_with_same_email_when_google_signup_then_linked_to_it(
    cognito, run
):
    cognito.list_users.return_value = {"Users": [cognito_user()]}
    event = google_event()

    assert run(event) is event
    cognito.admin_link_provider_for_user.assert_called_once_with(
        UserPoolId=POOL,
        DestinationUser={"ProviderName": "Cognito", "ProviderAttributeValue": NATIVE_USERNAME},
        SourceUser={
            "ProviderName": "Google",
            "ProviderAttributeName": "Cognito_Subject",
            "ProviderAttributeValue": GOOGLE_ID,
        },
    )
    cognito.admin_delete_user.assert_not_called()


def test_given_native_email_stored_in_other_case_when_google_signup_then_still_linked(
    cognito, run
):
    cognito.list_users.return_value = {"Users": [cognito_user(email="Alice@EXAMPLE.com")]}

    run(google_event(email="alice@example.com"))

    cognito.admin_link_provider_for_user.assert_called_once()


def test_given_confirmed_native_user_when_google_signup_then_username_comes_from_listusers_not_the_event(
    cognito, run
):
    other = "11111111-2222-4333-8444-555555555555"
    cognito.list_users.return_value = {"Users": [cognito_user(username=other)]}

    run(google_event())

    kwargs = cognito.admin_link_provider_for_user.call_args.kwargs
    assert kwargs["DestinationUser"]["ProviderAttributeValue"] == other


def test_given_confirmed_native_user_with_unverified_email_when_google_signup_then_not_linked(
    cognito, run
):
    cognito.list_users.return_value = {"Users": [cognito_user(email_verified="false")]}

    assert rejected_code(run, google_event()) == "EMAIL_ACCOUNT_NOT_LINKABLE"
    no_writes(cognito)


def test_given_confirmed_native_user_without_email_verified_attribute_when_google_signup_then_not_linked(
    cognito, run
):
    cognito.list_users.return_value = {"Users": [cognito_user(email_verified=None)]}

    assert rejected_code(run, google_event()) == "EMAIL_ACCOUNT_NOT_LINKABLE"
    no_writes(cognito)


def test_given_two_confirmed_native_users_with_same_email_when_google_signup_then_rejected(
    cognito, run
):
    cognito.list_users.return_value = {
        "Users": [
            cognito_user(),
            cognito_user(username="22222222-2222-4222-8222-222222222222"),
        ]
    }

    assert rejected_code(run, google_event()) == "EMAIL_ACCOUNT_NOT_LINKABLE"
    no_writes(cognito)


def test_given_listusers_returns_other_email_when_google_signup_then_that_user_is_ignored(
    cognito, run
):
    cognito.list_users.return_value = {
        "Users": [cognito_user(email="alice@example.com.evil.test")]
    }
    event = google_event()

    assert run(event) is event
    no_writes(cognito)


def test_given_existing_google_profile_with_same_email_when_google_signup_then_never_a_link_target(
    cognito, run
):
    cognito.list_users.return_value = {
        "Users": [cognito_user(username="Google_999", status="EXTERNAL_PROVIDER")]
    }
    event = google_event()

    assert run(event) is event
    no_writes(cognito)


@pytest.mark.parametrize(
    "status",
    ["FORCE_CHANGE_PASSWORD", "RESET_REQUIRED", "ARCHIVED", "UNKNOWN", "COMPROMISED"],
)
def test_given_native_user_in_other_state_when_google_signup_then_rejected_and_untouched(
    cognito, run, status
):
    cognito.list_users.return_value = {"Users": [cognito_user(status=status)]}

    assert rejected_code(run, google_event()) == "EMAIL_ACCOUNT_NOT_LINKABLE"
    no_writes(cognito)


# ---------------------------------------------------------------------------
# Google sign-up: UNCONFIRMED native user -> delete, never link
# ---------------------------------------------------------------------------


def test_given_only_unconfirmed_native_user_with_same_email_when_google_signup_then_deleted_not_linked(
    cognito, run
):
    cognito.list_users.return_value = {"Users": [cognito_user(status="UNCONFIRMED", email_verified=None)]}
    event = google_event()

    assert run(event) is event
    cognito.admin_delete_user.assert_called_once_with(UserPoolId=POOL, Username=NATIVE_USERNAME)
    cognito.admin_link_provider_for_user.assert_not_called()


def test_given_unconfirmed_user_with_verified_email_attribute_when_google_signup_then_still_deleted_not_linked(
    cognito, run
):
    cognito.list_users.return_value = {
        "Users": [cognito_user(status="UNCONFIRMED", email_verified="true")]
    }

    run(google_event())

    cognito.admin_delete_user.assert_called_once()
    cognito.admin_link_provider_for_user.assert_not_called()


def test_given_unconfirmed_and_confirmed_users_when_google_signup_then_only_unconfirmed_deleted_and_confirmed_linked(
    cognito, run
):
    squatter = "33333333-3333-4333-8333-333333333333"
    cognito.list_users.return_value = {
        "Users": [cognito_user(username=squatter, status="UNCONFIRMED"), cognito_user()]
    }

    run(google_event())

    cognito.admin_delete_user.assert_called_once_with(UserPoolId=POOL, Username=squatter)
    cognito.admin_link_provider_for_user.assert_called_once()
    dest = cognito.admin_link_provider_for_user.call_args.kwargs["DestinationUser"]
    assert dest["ProviderAttributeValue"] == NATIVE_USERNAME


def test_given_unconfirmed_user_and_unlinkable_other_user_when_google_signup_then_nothing_is_deleted(
    cognito, run
):
    cognito.list_users.return_value = {
        "Users": [
            cognito_user(username="33333333-3333-4333-8333-333333333333", status="UNCONFIRMED"),
            cognito_user(status="RESET_REQUIRED"),
        ]
    }

    assert rejected_code(run, google_event()) == "EMAIL_ACCOUNT_NOT_LINKABLE"
    no_writes(cognito)


# ---------------------------------------------------------------------------
# Fail closed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("failing", ["list_users", "admin_link_provider_for_user", "admin_delete_user"])
def test_given_cognito_call_fails_when_google_signup_then_rejected_fail_closed(
    cognito, run, failing
):
    cognito.list_users.return_value = {
        "Users": [
            cognito_user(username="33333333-3333-4333-8333-333333333333", status="UNCONFIRMED"),
            cognito_user(),
        ]
    }
    getattr(cognito, failing).side_effect = client_error("TooManyRequestsException")

    assert rejected_code(run, google_event()) == "SIGN_UP_UNAVAILABLE"


def test_given_botocore_timeout_when_google_signup_then_rejected_fail_closed(cognito, run):
    from botocore.exceptions import ReadTimeoutError

    cognito.list_users.side_effect = ReadTimeoutError(endpoint_url="https://cognito-idp")

    assert rejected_code(run, google_event()) == "SIGN_UP_UNAVAILABLE"


def test_given_link_fails_after_unconfirmed_deleted_when_google_signup_then_still_rejected(
    cognito, run
):
    cognito.list_users.return_value = {
        "Users": [
            cognito_user(username="33333333-3333-4333-8333-333333333333", status="UNCONFIRMED"),
            cognito_user(),
        ]
    }
    cognito.admin_link_provider_for_user.side_effect = client_error("InvalidParameterException")

    assert rejected_code(run, google_event()) == "SIGN_UP_UNAVAILABLE"


# ---------------------------------------------------------------------------
# Logging never carries the email or an id in full
# ---------------------------------------------------------------------------


def test_given_linking_when_google_signup_then_logs_contain_neither_email_nor_ids(
    cognito, run
):
    from cognito_pre_sign_up import handler

    cognito.list_users.return_value = {"Users": [cognito_user()]}
    with patch.object(handler, "logger") as log:
        run(google_event())

    logged = " ".join(str(c) for c in log.method_calls)
    assert log.method_calls, "the handler must log what it did"
    for secret in ("alice", "example.com", GOOGLE_ID, NATIVE_USERNAME):
        assert secret not in logged


def test_given_rejection_when_native_signup_then_logs_contain_no_email(cognito, run):
    from cognito_pre_sign_up import handler

    cognito.list_users.return_value = {
        "Users": [cognito_user(username=f"Google_{GOOGLE_ID}", status="EXTERNAL_PROVIDER")]
    }
    with patch.object(handler, "logger") as log:
        rejected_code(run, native_event())

    logged = " ".join(str(c) for c in log.method_calls)
    assert log.method_calls
    for secret in ("alice", "example.com", GOOGLE_ID):
        assert secret not in logged


def test_given_cognito_error_when_signup_then_error_log_has_code_but_no_email(cognito, run):
    from cognito_pre_sign_up import handler

    cognito.list_users.side_effect = client_error("TooManyRequestsException")
    with patch.object(handler, "logger") as log:
        rejected_code(run, google_event())

    logged = " ".join(str(c) for c in log.method_calls)
    assert "TooManyRequestsException" in logged
    assert "alice" not in logged
