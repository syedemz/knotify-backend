"""
knotify-profile Lambda handler.

Implements six HTTP API Gateway v2 routes:
  GET  /v1/profile/me              — own full profile (all fields, RLS own-row exception)
  PATCH /v1/profile/me             — update own profile with immutable-field semantics
  GET  /v1/profile/filters         — return the caller's three filter columns
  PATCH /v1/profile/filters        — replace (not merge) the caller's three filter columns
  GET  /v1/profiles?username=...   — case-insensitive username search, deck-view fields
  GET  /v1/profiles/{userId}       — look up any profile by ID, deck-view fields only

All routes require a valid Cognito JWT (enforced by the HTTP API JWT authorizer)
and the x-knotify-edge-secret header (enforced by the @with_edge_secret decorator).

Design notes:
  - User identity comes from the JWT sub claim — never from URL path or request body.
  - RLS GUCs are set on every request via knotify_db.rls_context() so PostgreSQL
    row-level security enforces opposite-sex visibility at the DB layer.
  - The module-level _conn is reused across warm invocations (cold-start friendly).
    rls_context() manages transaction lifetime; GUCs are SET LOCAL and expire
    when the transaction ends so there is no leakage across requests.
  - PATCH immutable-field semantics:
      1. Fetch the current row inside the same transaction.
      2. Check immutable fields — return 400 BEFORE any UPDATE if violations found.
         This fires BEFORE the DB trigger trg_users_immutable, giving the client a
         clean, structured error instead of a 500 from the DB RAISE.
      3. Apply the UPDATE for non-violating fields.
      4. If all 34 required fields are non-NULL after the update AND
         profile_complete_verified was false before, set profile_complete_verified = true
         in the same transaction.
      5. AFTER the with conn: block commits (outside the transaction), when the flag
         flipped false→true in step 4, call cognito-idp:AdminUpdateUserAttributes to
         set custom:profile_complete = "true" on the Cognito user. Best-effort: on any
         transient failure, log a structured warning and return 200 to the client.
         (See story 7.0b eventual-consistency footnote.)
  - deck_view fields (for GET /v1/profiles): user_id, age,
    current_residence_city, current_residence_country, first_name, job_title,
    last_name, profile_complete_verified, resident_country_code, sex,
    username, plus `display_photo` (story 16.F2.8; photo_url and
    chosen_profile_avatar are no longer returned). Does NOT include email, phone_number, or family fields.
  - Story 15.F8.2: PATCH also accepts selfie_key and profile_image_keys.
      Validation order:
        1. Prefix ownership check (pure, no I/O):
             selfie_key        → must start with <sha256(user_id)>/Selfie/
             profile_image_keys[*] → must start with <sha256(user_id)>/ProfileImages/
           Mismatch → 403 { code: 'invalid_key_ownership' }
        2. S3 headObject existence check per key (uses the bucket chosen by the
           user's sex from the JWT claim, same sex→bucket mapping as the uploads Lambda):
           Missing key → 400 { code: 'key_not_uploaded' }
      Keys are stored as raw S3 object keys — NOT URLs. The gallery read endpoint
      (future phase) is responsible for generating signed CloudFront URLs on read.

Story 16.F2.4: PATCH no longer accepts chosen_profile_avatar or photo_url (they
  are ignored; the avatar lives behind /v1/profile/photo-settings). Legacy
  profile_image_keys sent by the released app are still stored and, in addition,
  imported into user_photos in the background (see legacy_photo_import.py).

Dependencies (Lambda layers):
  - knotify_obs: init_logger, with_edge_secret, resolve_cognito_username, reference_enums
  - knotify_db:  get_connection, rls_context, encode_prefs
  - boto3: cognito-idp client, lambda client, and s3 client
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any

import boto3
import botocore.exceptions
import knotify_db
import legacy_photo_import as legacy_photos
import psycopg2.extras
from knotify_db import encode_prefs
from knotify_obs import (
    init_logger,
    photo_visibility,
    resolve_cognito_username,
    with_edge_secret,
)
from knotify_obs.reference_enums import (
    ALLOWED_COUNTRIES,
    ALLOWED_DISTRICTS,
    ALLOWED_EDUCATION_LEVELS,
    ALLOWED_MARITAL_STATUSES,
    ALLOWED_PROFESSIONAL_CATEGORIES,
    ALLOWED_RELIGIONS,
    ALLOWED_SECTS,
)

# ---------------------------------------------------------------------------
# Module-level singletons (cold-start optimization)
# ---------------------------------------------------------------------------

logger = init_logger("knotify_profile")

_DB_SECRET_NAME: str = os.environ.get("DB_SECRET_NAME", "")
_USER_POOL_ID: str = os.environ.get("USER_POOL_ID", "")
_REFRESH_LAMBDA_ARN: str = os.environ.get("REFRESH_LAMBDA_ARN", "")

# S3 bucket names for the two sex-partitioned photo buckets.
# Same env-var names as the uploads Lambda (story 15.F1.5) so the profile
# Lambda can share the same Lambda environment configuration.
_MALE_BUCKET_NAME: str = os.environ.get("MALE_BUCKET_NAME", "")
_FEMALE_BUCKET_NAME: str = os.environ.get("FEMALE_BUCKET_NAME", "")

# Name of the knotify-photos Lambda, which turns legacy JPEG uploads into WebP.
_PHOTOS_FUNCTION_NAME: str = os.environ.get("PHOTOS_FUNCTION_NAME", "")

# Module-level connection (reused across warm invocations)
_conn = None
# Module-level S3 client (reused across warm invocations)
_s3_client = None
_lambda_client = None


def _get_conn():
    """
    Return a (possibly cached) psycopg2 connection.

    Extracted so integration/unit tests can patch at the module level.
    On cold start the connection is None and is created on first call.
    Subsequent warm invocations reuse the same connection.
    """
    global _conn
    if _conn is None or _conn.closed:
        _conn = knotify_db.get_connection(_DB_SECRET_NAME)
    return _conn


def _get_lambda_client():
    """Return a (possibly cached) boto3 Lambda client; patched in unit tests."""
    global _lambda_client
    if _lambda_client is None:
        _lambda_client = boto3.client("lambda")
    return _lambda_client


def _get_s3_client():
    """
    Return a (possibly cached) boto3 S3 client.

    Extracted so unit tests can patch at the module level.
    """
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Canonical set of fields that can NEVER be changed once set.
# Story 15.F7.1: expanded from the original 6-field internal set to the full
# 20-field public constant.  Any PATCH body key in this set whose value
# differs from the current DB value returns 400 { code: 'immutable_field', field: '<name>' }.
# Echoing the same value is silently accepted (idempotent PATCH echo).
IMMUTABLE_PROFILE_FIELDS = frozenset({
    "user_id",
    "email",
    "username",
    "first_name",
    "last_name",
    "sex",
    "birthday",
    "religion",
    "subsect",
    "fathers_name",
    "mothers_name",
    "college_name",
    "higher_secondary",
    "high_school",
    "higher_secondary_passing_year",
    "high_school_passing_year",
    "profile_complete_verified",
    "created_at",
    "updated_at",
    "deleted_at",
    "age",
})

# Internal alias kept for backward-compat with any callers that use _IMMUTABLE_FIELDS.
_IMMUTABLE_FIELDS = IMMUTABLE_PROFILE_FIELDS

# Fields required for profile_complete_verified = true (story 7.0b — widened to 34).
# Must match the CHECK constraint in migration 0012 exactly (flat IS NOT NULL, no
# conditional predicates). marriage_time is NOT required; it gets DEFAULT 'Not Provided'
# via migration 0012 so it is never NULL.
_REQUIRED_FOR_COMPLETION = frozenset({
    # Identity (carried forward from original 5-field check)
    "first_name",
    "last_name",
    "sex",
    "birthday",
    "username",
    # Religion (matching-critical)
    "religion",
    "subsect",
    "religious_level",
    # Residence
    "current_residence_city",
    "current_residence_country",
    "resident_country_code",
    "district",
    # Education
    "education_level",
    "highest_degree",
    "high_school",
    "higher_secondary",
    "college_name",
    # Profession
    "job_title",
    "employer_name",
    "employment_type",
    "office_address",
    "professional_category",
    "salary_range",
    # Family
    "fathers_name",
    "fathers_job",
    "father_retired",
    "mothers_name",
    "mothers_job",
    "mother_retired",
    "family_residence_address",
    # Personal status
    "marital_status",
    "has_children",
    "move_abroad",
    "relation",
})

# Mutable fields accepted by PATCH (excludes identity, system, and all
# IMMUTABLE_PROFILE_FIELDS — particularly the fields expanded in story 15.F7.1:
# fathers_name, mothers_name, college_name, higher_secondary, high_school,
# higher_secondary_passing_year, high_school_passing_year, username, age).
# Read-only computed columns (age) are also excluded here.
# Story 15.F8.2 adds selfie_key and profile_image_keys (editable, not immutable).
# Story 16.F2.4 removes chosen_profile_avatar and photo_url: a PATCH that still
# sends them has them ignored (dropped by the filter below), not rejected.
_MUTABLE_FIELDS = frozenset({
    "phone_number",
    "current_residence_city",
    "current_residence_country",
    "resident_country_code",
    "district",
    "education_level",
    "employer_name",
    "employment_type",
    "family_residence_address",
    "father_retired",
    "fathers_job",
    "graduation_year",
    "has_children",
    "highest_degree",
    "job_title",
    "marital_status",
    "marriage_time",
    "mother_retired",
    "mothers_job",
    "move_abroad",
    "office_address",
    "partners_religious_level",
    "professional_category",
    "relation",
    "religious_level",
    "salary_range",
    "preferences",
    # Story 15.F8.2 — S3 image keys (not immutable; validated separately)
    "selfie_key",
    "profile_image_keys",
})

# All fields accepted by PATCH = mutable + all immutable-profile fields that
# a client may legitimately send (echoing current values is accepted).
# IMMUTABLE_PROFILE_FIELDS includes system cols (created_at, updated_at, deleted_at)
# that are never sent by clients; having them in the union is harmless — they will
# simply never appear in a real PATCH body.
_ALL_PATCH_FIELDS = _MUTABLE_FIELDS | IMMUTABLE_PROFILE_FIELDS

# Siblings live in their own table (full-replace via PATCH /v1/profile/me).
# Wire shape per sibling; the order here is the INSERT/SELECT column order.
_SIBLING_FIELDS = ("name", "sibling_age", "marital_status", "gender", "profession")
_MAX_SIBLINGS = 20

_SELECT_SIBLINGS_SQL = """
SELECT name, sibling_age, marital_status, gender, profession
FROM siblings
WHERE user_id = %s::uuid
ORDER BY created_at, sibling_id
"""

_DELETE_SIBLINGS_SQL = "DELETE FROM siblings WHERE user_id = %s::uuid"

# clock_timestamp() (not the column default NOW()) so rows inserted in one
# transaction get distinct, increasing created_at values and keep array order.
_INSERT_SIBLING_SQL = """
INSERT INTO siblings (user_id, name, gender, sibling_age, marital_status, profession, created_at)
VALUES (%s::uuid, %s, %s, %s, %s, %s, clock_timestamp())
"""

# Deck-view field set — returned by GET /v1/profiles/* (not own profile)
_DECK_VIEW_FIELDS = frozenset({
    "user_id",
    "age",
    "current_residence_city",
    "current_residence_country",
    "first_name",
    "job_title",
    "last_name",
    "profile_complete_verified",
    "resident_country_code",
    "sex",
    "username",
})

# SQL for the own-profile SELECT (full row, RLS own-row exception applies)
# Story 15.F8.2: added selfie_key and profile_image_keys columns.
_SELECT_OWN_PROFILE_SQL = """
SELECT
    user_id, first_name, last_name, sex, birthday, religion, subsect,
    username, profile_complete_verified, job_title,
    chosen_profile_avatar, public_photos_visible, friends_photos_visible,
    avatar_active, current_residence_city, current_residence_country,
    resident_country_code, district, education_level, employer_name,
    employment_type, family_residence_address, father_retired, fathers_job,
    fathers_name, graduation_year, has_children, higher_secondary,
    higher_secondary_passing_year, highest_degree, high_school,
    high_school_passing_year, marital_status, marriage_time, mother_retired,
    mothers_job, mothers_name, move_abroad, office_address,
    partners_religious_level, college_name, professional_category, relation,
    religious_level, salary_range, preferences, age, email, phone_number,
    selfie_key, profile_image_keys
FROM users
WHERE user_id = %s::uuid
  AND deleted_at IS NULL
"""

# SQL for the PATCH — fetch current values first (same txn)
# Story 15.F8.2: added selfie_key and profile_image_keys columns.
_SELECT_FOR_UPDATE_SQL = """
SELECT
    user_id, first_name, last_name, sex, birthday, religion, subsect,
    username, profile_complete_verified, job_title, photo_url,
    chosen_profile_avatar, current_residence_city, current_residence_country,
    resident_country_code, district, education_level, employer_name,
    employment_type, family_residence_address, father_retired, fathers_job,
    fathers_name, graduation_year, has_children, higher_secondary,
    higher_secondary_passing_year, highest_degree, high_school,
    high_school_passing_year, marital_status, marriage_time, mother_retired,
    mothers_job, mothers_name, move_abroad, office_address,
    partners_religious_level, college_name, professional_category, relation,
    religious_level, salary_range, preferences, age, email, phone_number,
    selfie_key, profile_image_keys
FROM users
WHERE user_id = %s::uuid
  AND deleted_at IS NULL
FOR UPDATE
"""

# SQL for deck-view lookup by user_id
_SELECT_DECK_BY_ID_SQL = """
SELECT
    user_id, first_name, last_name, sex, age,
    current_residence_city, current_residence_country, job_title,
    profile_complete_verified, resident_country_code, username
FROM users
WHERE user_id = %s::uuid
  AND deleted_at IS NULL
  AND profile_complete_verified = true
"""

# Relationship-gated view for GET /v1/profiles/{userId}.
# Columns of the full (friend / pending-request) view: the own-profile columns
# minus every internal or sensitive one (email, selfie_key, profile_image_keys,
# deleted_at, preference_vector and the deck-filter columns are never selected).
_FULL_VIEW_COLUMNS = (
    "user_id, first_name, last_name, sex, birthday, religion, subsect, "
    "username, profile_complete_verified, job_title, "
    "current_residence_city, current_residence_country, "
    "resident_country_code, district, education_level, employer_name, "
    "employment_type, family_residence_address, father_retired, fathers_job, "
    "fathers_name, graduation_year, has_children, higher_secondary, "
    "higher_secondary_passing_year, highest_degree, high_school, "
    "high_school_passing_year, marital_status, marriage_time, mother_retired, "
    "mothers_job, mothers_name, move_abroad, office_address, "
    "partners_religious_level, college_name, professional_category, relation, "
    "religious_level, salary_range, preferences, age"
)

_SELECT_FULL_VIEW_BY_ID_SQL = f"""
SELECT {_FULL_VIEW_COLUMNS}
FROM users
WHERE user_id = %s::uuid
  AND deleted_at IS NULL
"""

# Friends additionally see the phone number (call / WhatsApp action in the app).
_SELECT_FRIEND_VIEW_BY_ID_SQL = f"""
SELECT {_FULL_VIEW_COLUMNS}, phone_number
FROM users
WHERE user_id = %s::uuid
  AND deleted_at IS NULL
"""

# Relationship between caller (%s = caller, target) in one round trip.
# blocks: blocker_id/blocked_id, either direction.
# friendships: canonical pair (user_a < user_b), matched in either order.
# friend_requests: status = 'pending', either direction (same definition as
# the can_request Lambda).
_SELECT_RELATIONSHIP_SQL = """
SELECT
    EXISTS (
        SELECT 1 FROM blocks
        WHERE (blocker_id = %(caller)s::uuid AND blocked_id = %(target)s::uuid)
           OR (blocker_id = %(target)s::uuid AND blocked_id = %(caller)s::uuid)
    ) AS blocked,
    EXISTS (
        SELECT 1 FROM friendships
        WHERE (user_a = %(caller)s::uuid AND user_b = %(target)s::uuid)
           OR (user_a = %(target)s::uuid AND user_b = %(caller)s::uuid)
    ) AS friends,
    EXISTS (
        SELECT 1 FROM friend_requests
        WHERE status = 'pending'
          AND ((from_user_id = %(caller)s::uuid AND to_user_id = %(target)s::uuid)
            OR (from_user_id = %(target)s::uuid AND to_user_id = %(caller)s::uuid))
    ) AS request_pending
"""

# SQL for deck-view lookup by username (case-insensitive exact match)
# Uses the partial unique index from migration 0010 for performance.
_SELECT_DECK_BY_USERNAME_SQL = """
SELECT
    user_id, first_name, last_name, sex, age,
    current_residence_city, current_residence_country, job_title,
    profile_complete_verified, resident_country_code, username
FROM users
WHERE lower(username) = lower(%s)
  AND deleted_at IS NULL
  AND profile_complete_verified = true
"""

# SQL for GET /v1/profile/filters — returns the three filter columns only.
_SELECT_FILTERS_SQL = """
SELECT
    deck_filter_preferences,
    inbound_profession_filter_enabled,
    inbound_profession_filter_values
FROM users
WHERE user_id = %s::uuid
  AND deleted_at IS NULL
"""

# SQL for PATCH /v1/profile/filters — replaces all three filter columns.
# RETURNING * returns the three columns in the same order as the SELECT above
# so the response can be built using the same description helper.
_UPDATE_FILTERS_SQL = """
UPDATE users
SET
    deck_filter_preferences = %s,
    inbound_profession_filter_enabled = %s,
    inbound_profession_filter_values = %s,
    updated_at = NOW()
WHERE user_id = %s::uuid
  AND deleted_at IS NULL
RETURNING
    deck_filter_preferences,
    inbound_profession_filter_enabled,
    inbound_profession_filter_values
"""

# ---------------------------------------------------------------------------
# Pure helper functions (no DB access, no I/O — fully unit-testable)
# ---------------------------------------------------------------------------


def _validate_filters(body: dict) -> dict | None:
    """
    Validate a PATCH /v1/profile/filters request body.

    Checks (in this order):
    1. age_min >= 23, age_max <= 65, age_min <= age_max.
    2. deck_filter_preferences.professional_categories length <= 3.
    3. inbound_profession_filter_values length <= 3.
    4. Enum membership for every list/scalar value that maps to an allowed set.

    Returns None when the body is valid.
    Returns a dict with keys {"code", "field"} or {"code", "field", "value"}
    when invalid.  The caller turns this into a 400 response.

    Args:
        body: The parsed request body dict (may be empty; partial patches allowed).
    """
    prefs: dict = body.get("deck_filter_preferences") or {}

    # --- 1. age_range ---
    age_min = prefs.get("age_min")
    age_max = prefs.get("age_max")
    if age_min is not None or age_max is not None:
        # Treat a missing partner as a no-op for the cross-field check; only
        # validate the boundary when both are present or when the single
        # supplied value already violates its solo constraint.
        if age_min is not None and age_min < 23:
            return {"code": "invalid_filter", "field": "age_range"}
        if age_max is not None and age_max > 65:
            return {"code": "invalid_filter", "field": "age_range"}
        if age_min is not None and age_max is not None and age_min > age_max:
            return {"code": "invalid_filter", "field": "age_range"}

    # --- 2. professional_categories count (max 3) ---
    prof_cats: list = prefs.get("professional_categories") or []
    if len(prof_cats) > 3:
        return {"code": "invalid_filter", "field": "professional_categories"}

    # --- 3. inbound_profession_filter_values count (max 3) ---
    inbound_vals: list = body.get("inbound_profession_filter_values") or []
    if len(inbound_vals) > 3:
        return {"code": "invalid_filter", "field": "inbound_profession_filter_values"}

    # --- 4. Enum membership ---
    _enum_checks: list[tuple[str, list, frozenset]] = [
        ("religions",             prefs.get("religions") or [],           ALLOWED_RELIGIONS),
        ("sects",                 prefs.get("sects") or [],               ALLOWED_SECTS),
        ("countries",             prefs.get("countries") or [],           ALLOWED_COUNTRIES),
        ("districts",             prefs.get("districts") or [],           ALLOWED_DISTRICTS),
        ("marital_statuses",      prefs.get("marital_statuses") or [],    ALLOWED_MARITAL_STATUSES),
        ("professional_categories", prof_cats,                            ALLOWED_PROFESSIONAL_CATEGORIES),
        ("inbound_profession_filter_values", inbound_vals,                ALLOWED_PROFESSIONAL_CATEGORIES),
    ]
    for field_name, values, allowed in _enum_checks:
        for val in values:
            if val not in allowed:
                return {"code": "invalid_filter_value", "field": field_name, "value": val}

    # min_education_level is a scalar, not a list
    edu = prefs.get("min_education_level")
    if edu is not None and edu not in ALLOWED_EDUCATION_LEVELS:
        return {"code": "invalid_filter_value", "field": "min_education_level", "value": edu}

    return None


def _validate_siblings(value: Any) -> str | None:
    """
    Validate the `siblings` PATCH value (request boundary).

    Returns a human-readable error string, or None when valid: a list of at
    most _MAX_SIBLINGS objects whose keys are a subset of _SIBLING_FIELDS and
    whose values are strings or null.
    """
    if not isinstance(value, list):
        return "siblings must be a list"
    if len(value) > _MAX_SIBLINGS:
        return f"siblings may contain at most {_MAX_SIBLINGS} entries"
    for entry in value:
        if not isinstance(entry, dict):
            return "each sibling must be an object"
        unknown = set(entry) - set(_SIBLING_FIELDS)
        if unknown:
            return f"unknown sibling fields: {sorted(unknown)}"
        if any(v is not None and not isinstance(v, str) for v in entry.values()):
            return "sibling field values must be strings or null"
    return None


def _fetch_siblings(cur, user_id: str) -> list[dict]:
    """Return the user's siblings in wire shape, oldest first."""
    cur.execute(_SELECT_SIBLINGS_SQL, (user_id,))
    return [dict(zip(_SIBLING_FIELDS, row)) for row in cur.fetchall()]


def _replace_siblings(cur, user_id: str, siblings: list[dict]) -> None:
    """Replace all of the user's siblings (caller owns the transaction)."""
    cur.execute(_DELETE_SIBLINGS_SQL, (user_id,))
    for sibling in siblings:
        cur.execute(
            _INSERT_SIBLING_SQL,
            (
                user_id,
                sibling.get("name"),
                sibling.get("gender"),
                sibling.get("sibling_age"),
                sibling.get("marital_status"),
                sibling.get("profession"),
            ),
        )


def _get_user_id_and_sex(event: dict) -> tuple[str, str]:
    """
    Extract (user_id, user_sex) from the HTTP API JWT claims.

    The HTTP API JWT authorizer places decoded claims at:
        event["requestContext"]["authorizer"]["jwt"]["claims"]

    Raises KeyError if "sub" is absent (misconfigured authorizer).
    """
    claims: dict = (
        event["requestContext"]["authorizer"]["jwt"]["claims"]
    )
    user_id: str = claims["sub"]
    user_sex: str = claims.get("custom:user_sex", "")
    return user_id, user_sex


def _check_immutable_fields(
    patch_data: dict[str, Any],
    current_row: dict[str, Any],
) -> str | None:
    """
    Return the name of the first immutable field that the client is trying to
    change (i.e., the field is already non-NULL in the DB and the new value
    differs from the current value), or None if there are no violations.

    Story 15.F7.1: Changed return type from list[str] to str | None so the
    caller emits { code: 'immutable_field', field: '<name>' } (singular) on
    the first violation.  Echoing the same value is accepted (idempotent).

    Args:
        patch_data:  The validated PATCH request body (field → new value).
        current_row: The current DB row as a dict (convert via _row_to_dict() first).

    Returns:
        The name of the first violated field, or None if no violations.
    """
    if not isinstance(current_row, dict):
        raise TypeError("current_row must be a dict; convert via _row_to_dict() first")

    for field in IMMUTABLE_PROFILE_FIELDS:
        if field not in patch_data:
            continue
        current_val = current_row.get(field)
        if current_val is None:
            # Field not yet set — first-time write is allowed.
            continue
        new_val = patch_data[field]
        if str(new_val) == str(current_val):
            # Idempotent echo — same value, no violation.
            continue
        return field

    return None


def _should_set_profile_complete(proposed_row: dict[str, Any]) -> bool:
    """
    Return True iff all 34 required-for-completion fields are non-None in
    proposed_row (the row as it will look after the UPDATE is applied).

    The required set is _REQUIRED_FOR_COMPLETION (34 flat column names).
    No conditional predicates — the frozenset membership check matches the
    DB CHECK constraint in migration 0012 1:1.
    """
    return all(
        proposed_row.get(field) is not None
        for field in _REQUIRED_FOR_COMPLETION
    )


def _row_to_dict(row: tuple, description) -> dict:
    """Convert a psycopg2 row tuple to a dict using the cursor's description."""
    return {col[0]: val for col, val in zip(description, row)}


def _filter_to_deck_view(profile: dict) -> dict:
    """Return a copy of profile containing only deck-view fields."""
    return {k: v for k, v in profile.items() if k in _DECK_VIEW_FIELDS}


def _json_response(status_code: int, body: Any) -> dict:
    """Build a Lambda HTTP response dict."""
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, default=str),
    }


def _normalise_sex(value: Any) -> str | None:
    """
    Map any casing of 'male'/'female' to the canonical DB value ('Male' /
    'Female', per the users.sex CHECK constraint). Returns None for anything else.
    """
    if not isinstance(value, str):
        return None
    return {"male": "Male", "female": "Female"}.get(value.strip().lower())


def _pick_bucket_name(sex: str | None) -> str | None:
    """
    Map a user's sex value to the correct S3 bucket name (case-insensitive).

    Returns None for any unrecognised value — the caller returns 400 because
    the user's sex is not known.

    Uses the same MALE_BUCKET_NAME / FEMALE_BUCKET_NAME env vars as the uploads
    Lambda (story 15.F1.5) so both Lambdas share the same Terraform outputs.

    Note: reads env vars at call time (not from module-level globals) so that
    test patches to os.environ are respected without reimporting the module.
    """
    canonical = _normalise_sex(sex)
    if canonical == "Male":
        return os.environ.get("MALE_BUCKET_NAME", "")
    if canonical == "Female":
        return os.environ.get("FEMALE_BUCKET_NAME", "")
    return None


def _validate_image_keys(
    user_id: str,
    selfie_key: str | None,
    profile_image_keys: list[str],
) -> dict | None:
    """
    Validate S3 key ownership by prefix check only (pure function, no I/O).

    Story 15.F8.2 ownership rules:
      - selfie_key must start with <sha256(user_id)>/Selfie/
      - each entry in profile_image_keys must start with <sha256(user_id)>/ProfileImages/

    Returns None when all keys are valid.
    Returns {"code": "invalid_key_ownership"} when any key fails the prefix check.

    Args:
        user_id:            The authenticated user's UUID string.
        selfie_key:         The proposed selfie S3 object key, or None (to clear).
        profile_image_keys: List of proposed profile-image S3 object keys (may be empty).
    """
    user_hash = hashlib.sha256(user_id.encode()).hexdigest()
    selfie_prefix = f"{user_hash}/Selfie/"
    photos_prefix = f"{user_hash}/ProfileImages/"

    if selfie_key is not None:
        if not selfie_key.startswith(selfie_prefix):
            return {"code": "invalid_key_ownership"}

    for key in profile_image_keys:
        # Flat keys only: the legacy import reads and deletes the key it is given
        # (story 16.F2.4), so it must not point into a processed photo's folder.
        if not key.startswith(photos_prefix) or not legacy_photos.is_flat_photo_key(user_id, key):
            return {"code": "invalid_key_ownership"}

    return None


def _check_image_keys_exist(
    keys: list[str],
    bucket: str,
) -> str | None:
    """
    Verify each S3 object key exists in bucket by calling headObject.

    Returns the first key that does not exist, or None if all keys exist.
    Raises any non-404 botocore ClientError so the caller can let it propagate.

    Args:
        keys:   List of S3 object keys to check.
        bucket: The S3 bucket name to check against.
    """
    s3 = _get_s3_client()
    for key in keys:
        try:
            s3.head_object(Bucket=bucket, Key=key)
        except botocore.exceptions.ClientError as exc:
            error_code = exc.response["Error"]["Code"]
            if error_code in ("404", "NoSuchKey"):
                return key
            # 403 here means the Lambda role lacks s3:GetObject/s3:ListBucket
            # (a deployment fault, not a missing key) — surface it, don't mask it.
            logger.error(
                "image_key_head_object_failed",
                extra={"bucket": bucket, "key": key, "error_code": error_code},
            )
            raise
    return None


def _write_cognito_profile_complete(user_id: str, sex: str | None = None) -> None:
    """
    Best-effort call to set custom:profile_complete = "true" on the Cognito user,
    and propagate users.sex into the standard Cognito `gender` attribute when
    a value is supplied.

    Called AFTER the with conn: block has committed the Aurora UPDATE.
    On any failure, logs a structured warning and returns — does NOT raise.
    The caller always returns HTTP 200 regardless of whether this call succeeds.

    Why bundle the gender write here:
      The pre-token-generation Lambda reads Cognito's standard `gender`
      attribute and emits it as the custom:user_sex JWT claim, which the five
      domain Lambdas push into the app.requesting_user_sex GUC for RLS and
      explicit opposite-sex predicates.  If Aurora has users.sex set but
      Cognito has no gender attribute, every freshly minted JWT carries no
      sex claim and opposite-sex filtering collapses to a no-op.  The flag
      flips at the same moment sex first becomes non-NULL in Aurora (sex is
      one of the 34 required-for-completion fields), so we have an
      always-available value here and exactly one round-trip is needed.

    Eventual-consistency footnote: a successful PATCH may briefly have
    Aurora=true and Cognito=false until this call lands.  The client must
    refresh the session to pick up the new claim anyway.  A failed call
    means the user stays gated until the next PATCH or a phase-11 backfill
    job sweeps users with Aurora=true / Cognito=false mismatches.
    """
    attributes: list[dict[str, str]] = [
        {"Name": "custom:profile_complete", "Value": "true"},
    ]
    if sex:
        attributes.append({"Name": "gender", "Value": sex})

    try:
        client = boto3.client("cognito-idp")
        # The Cognito username equals the sub only for native accounts; a Google
        # account is `Google_<id>`. Runs once per user (the false->true flip).
        cognito_username = resolve_cognito_username(
            _USER_POOL_ID, user_id, client=client
        )
        if cognito_username is None:
            logger.warning(
                "cognito_profile_complete_user_not_found",
                extra={"user_id": user_id},
            )
            return
        client.admin_update_user_attributes(
            UserPoolId=_USER_POOL_ID,
            Username=cognito_username,
            UserAttributes=attributes,
        )
        logger.info(
            "cognito_profile_complete_attribute_set",
            extra={
                "user_id": user_id,
                "gender_propagated": bool(sex),
            },
        )
    except Exception as exc:
        logger.warning(
            "cognito_profile_complete_attribute_write_failed",
            extra={
                "user_id": user_id,
                "error": str(exc),
                "gender_propagated": False,
                "note": "Aurora commit succeeded; Cognito attribute will be set on next PATCH or backfill",
            },
        )


def _start_photo_imports(
    user_id: str, user_sex: str, bucket: str, jobs: list[legacy_photos.ImportJob]
) -> bool:
    """Start the asynchronous knotify-photos processing for each imported key.

    Called after the commit. Returns False when a job could not be started; the
    rows of every job that was not started are then removed again so that a
    repeated PATCH imports them.
    """
    started = 0
    try:
        for job in jobs:
            _get_lambda_client().invoke(
                FunctionName=_PHOTOS_FUNCTION_NAME,
                InvocationType="Event",
                Payload=json.dumps(
                    {
                        "action": "process_photo",
                        "user_id": user_id,
                        "photo_id": job.photo_id,
                        "bucket": bucket,
                        "source_key": job.source_key,
                        "prefer_main": job.prefer_main,
                    }
                ).encode(),
            )
            started += 1
    except Exception as error:
        logger.error(
            "photo_import_invoke_failed",
            extra={"user_id": user_id, "started": started, "of": len(jobs), "error": str(error)},
        )
        global _conn
        conn = _get_conn()
        try:
            with knotify_db.rls_context(conn, user_id, user_sex), conn.cursor() as cur:
                legacy_photos.remove_rows(cur, user_id, [job.photo_id for job in jobs[started:]])
        except Exception:
            conn.close()
            _conn = None
            raise
        return False
    return True


def _invoke_refresh_lambda() -> None:
    """
    Best-effort async invocation of the refresh_deck_view Lambda.

    Called AFTER the with conn: block has committed the Aurora UPDATE, and
    ONLY when profile_complete_verified flips false→true.  If the txn rolls
    back the caller never reaches this function, so no stale refresh is
    triggered.

    InvocationType="Event" means fire-and-forget: the call returns immediately
    once Lambda accepts the invocation; we do not wait for the refresh to complete.

    On any failure (missing ARN, transient AWS error), logs a structured warning
    and returns — does NOT raise.  The EventBridge 15-minute schedule covers
    any missed refresh.

    Post-commit call order: Cognito attribute write first, then lambda.invoke
    (both are best-effort; order is arbitrary but documented here for consistency).
    """
    if not _REFRESH_LAMBDA_ARN:
        logger.warning(
            "refresh_lambda_invoke_skipped",
            extra={"reason": "REFRESH_LAMBDA_ARN not configured"},
        )
        return

    try:
        client = boto3.client("lambda")
        client.invoke(
            FunctionName=_REFRESH_LAMBDA_ARN,
            InvocationType="Event",
            Payload=b"{}",
        )
        logger.info(
            "refresh_lambda_invoked",
            extra={"refresh_lambda_arn": _REFRESH_LAMBDA_ARN},
        )
    except Exception as exc:
        logger.warning(
            "refresh_lambda_invoke_failed",
            extra={
                "refresh_lambda_arn": _REFRESH_LAMBDA_ARN,
                "error": str(exc),
                "note": "Aurora commit succeeded; deck_view will refresh on next scheduled run",
            },
        )


# ---------------------------------------------------------------------------
# Sub-handlers (each handles exactly one route)
# ---------------------------------------------------------------------------


def _handle_get_profile_filters(event: dict, user_id: str, user_sex: str) -> dict:
    """
    GET /v1/profile/filters — return the caller's three filter columns.

    Returns:
        {
            deck_filter_preferences: {...},
            inbound_profession_filter_enabled: bool,
            inbound_profession_filter_values: [...],
        }

    Uses RLS context so the own-row exception applies (user can always read
    their own row regardless of sex).
    """
    conn = _get_conn()
    try:
        with knotify_db.rls_context(conn, user_id, user_sex):
            with conn.cursor() as cur:
                cur.execute(_SELECT_FILTERS_SQL, (user_id,))
                row = cur.fetchone()
                if row is None:
                    return _json_response(404, {"error": "not_found"})
                result = _row_to_dict(row, cur.description)
    except Exception:
        conn.close()
        global _conn
        _conn = None
        raise

    return _json_response(200, result)


def _handle_patch_profile_filters(event: dict, user_id: str, user_sex: str) -> dict:
    """
    PATCH /v1/profile/filters — replace (not merge) the caller's three filter columns.

    Accepted body shape:
        {
            deck_filter_preferences?: {...},
            inbound_profession_filter_enabled?: bool,
            inbound_profession_filter_values?: [...],
        }

    All three keys are optional in the body.  Keys not present in the body keep
    their current DB value (partial PATCH semantics — only supplied keys are updated).

    Validation order per story 15.F5.2:
      1. age_min/age_max bounds and ordering.
      2. professional_categories count <= 3.
      3. inbound_profession_filter_values count <= 3.
      4. Enum membership for each list/scalar field.

    Returns the updated three-column snapshot on success (200).
    Returns 400 on any validation failure before touching the DB.
    """
    body_raw = event.get("body")
    if not body_raw:
        return _json_response(400, {"error": "missing_body"})

    try:
        body: dict = json.loads(body_raw)
    except (json.JSONDecodeError, TypeError):
        return _json_response(400, {"error": "invalid_json"})

    if not isinstance(body, dict):
        return _json_response(400, {"error": "body_must_be_object"})

    # Validation is pure — no DB round-trip needed before checking.
    err = _validate_filters(body)
    if err:
        return _json_response(400, err)

    # Determine which columns to update.  Only columns present in the body
    # are written; absent columns keep their DB value.
    set_clauses: list[str] = []
    set_values: list[Any] = []

    if "deck_filter_preferences" in body:
        set_clauses.append("deck_filter_preferences = %s")
        set_values.append(psycopg2.extras.Json(body["deck_filter_preferences"] or {}))

    if "inbound_profession_filter_enabled" in body:
        set_clauses.append("inbound_profession_filter_enabled = %s")
        set_values.append(bool(body["inbound_profession_filter_enabled"]))

    if "inbound_profession_filter_values" in body:
        set_clauses.append("inbound_profession_filter_values = %s")
        set_values.append(body["inbound_profession_filter_values"] or [])

    if not set_clauses:
        # Empty body — nothing to do; return current state.
        return _handle_get_profile_filters(event, user_id, user_sex)

    update_sql = (
        f"UPDATE users SET {', '.join(set_clauses)}, updated_at = NOW() "
        f"WHERE user_id = %s::uuid AND deleted_at IS NULL "
        f"RETURNING deck_filter_preferences, inbound_profession_filter_enabled, "
        f"inbound_profession_filter_values"
    )
    set_values.append(user_id)

    conn = _get_conn()
    try:
        with knotify_db.rls_context(conn, user_id, user_sex):
            with conn.cursor() as cur:
                cur.execute(update_sql, set_values)
                row = cur.fetchone()
                if row is None:
                    return _json_response(404, {"error": "not_found"})
                result = _row_to_dict(row, cur.description)
    except Exception:
        conn.close()
        global _conn
        _conn = None
        raise

    return _json_response(200, result)


def _handle_get_profile_me(event: dict, user_id: str, user_sex: str) -> dict:
    """
    GET /v1/profile/me — return the full profile for the authenticated user.

    RLS exception: the `OR user_id = current_setting('app.requesting_user_id')::uuid`
    clause in the users policy makes the own row always visible regardless of sex.
    """
    conn = _get_conn()
    try:
        with knotify_db.rls_context(conn, user_id, user_sex):
            with conn.cursor() as cur:
                cur.execute(_SELECT_OWN_PROFILE_SQL, (user_id,))
                row = cur.fetchone()
                if row is None:
                    return _json_response(404, {"error": "not_found"})
                profile = _row_to_dict(row, cur.description)
                profile["siblings"] = _fetch_siblings(cur, user_id)
                # Story 16.F2.8: own photo at SELF tier (always clear) plus the
                # settings the app needs for its own Menu. `photo_url` (legacy
                # raw key) is gone; the avatar column is returned as avatar_key.
                profile.pop("photo_url", None)
                profile["avatar_key"] = profile.pop("chosen_profile_avatar", None)
                photo_visibility.attach_display_photos(
                    cur, [profile], user_id, photo_visibility.Tier.SELF
                )
    except Exception:
        conn.close()
        global _conn
        _conn = None
        raise

    return _json_response(200, profile)


def _handle_patch_profile_me(event: dict, user_id: str, user_sex: str) -> dict:
    """
    PATCH /v1/profile/me — partial update for the authenticated user's profile.

    Semantics:
    1. Parse and validate the request body (accept only known fields).
    2. Inside a transaction, fetch the current row WITH a row-lock.
    3. Check immutable fields — return 400 BEFORE any UPDATE if violations found.
       This fires BEFORE the DB trigger trg_users_immutable.
    4. Build and execute the UPDATE for all valid fields.
    5. If all 34 required-for-completion fields are non-NULL post-update AND
       profile_complete_verified was false, also set profile_complete_verified = true
       in the same transaction.
    6. AFTER the with conn: block commits: if the flag flipped false→true,
       call _write_cognito_profile_complete (best-effort; see its docstring).
    7. Return the updated full profile (200).

    Early partial PATCH (registration): any subset of the accepted fields is
    valid, e.g. just {"sex": "Male"}. sex is normalised to 'Male'/'Female'
    (400 invalid_sex otherwise); it is write-once (NULL -> value), re-sending the
    same value is idempotent, a different value is 400 immutable_field. The
    profile is completed (profile_complete_verified, Cognito custom:profile_complete
    + gender, deck refresh) only on the PATCH that makes all 34 required fields
    non-NULL.

    `siblings` (optional list) is full-replace: inside the same transaction the
    caller's siblings rows are deleted and re-inserted. Both this response and
    GET /v1/profile/me include `siblings`.
    """
    body_raw = event.get("body")
    if not body_raw:
        return _json_response(400, {"error": "missing_body"})

    try:
        patch_data: dict = json.loads(body_raw)
    except (json.JSONDecodeError, TypeError):
        return _json_response(400, {"error": "invalid_json"})

    if not isinstance(patch_data, dict):
        return _json_response(400, {"error": "body_must_be_object"})

    # Filter to only accepted fields. `siblings` is accepted but handled
    # separately — it is a child table, not a users column.
    patch_data = {
        k: v for k, v in patch_data.items() if k in _ALL_PATCH_FIELDS or k == "siblings"
    }
    siblings = patch_data.pop("siblings", None)

    if "sex" in patch_data:
        canonical_sex = _normalise_sex(patch_data["sex"])
        if canonical_sex is None:
            return _json_response(
                400, {"error": "invalid_sex", "detail": "sex must be Male or Female"}
            )
        patch_data["sex"] = canonical_sex

    if not patch_data and siblings is None:
        return _json_response(400, {"error": "no_valid_fields"})

    if siblings is not None:
        siblings_error = _validate_siblings(siblings)
        if siblings_error is not None:
            return _json_response(
                400, {"error": "invalid_siblings", "detail": siblings_error}
            )

    logger.info("patch_before_get_conn", extra={"user_id": user_id})
    conn = _get_conn()
    logger.info("patch_after_get_conn", extra={"user_id": user_id})
    flag_flipped = False  # tracks whether this PATCH flipped false→true
    new_photo_keys: list[str] = []  # legacy keys not imported yet (story 16.F2.4)
    import_jobs: list[legacy_photos.ImportJob] = []

    try:
        with knotify_db.rls_context(conn, user_id, user_sex):
            logger.info("patch_after_rls_enter", extra={"user_id": user_id})
            with conn.cursor() as cur:
                # Step 1: fetch current row with row-lock
                cur.execute(_SELECT_FOR_UPDATE_SQL, (user_id,))
                row = cur.fetchone()
                logger.info("patch_after_select_for_update", extra={"user_id": user_id, "row_found": row is not None})
                if row is None:
                    return _json_response(404, {"error": "not_found"})
                current = _row_to_dict(row, cur.description)

            # Step 2: immutable-field check (Lambda 400 BEFORE DB trigger).
            # Returns the first violating field name or None.
            # Story 15.F7.1: response format changed to { code, field } (singular).
            violation = _check_immutable_fields(patch_data, current)
            if violation is not None:
                return _json_response(
                    400,
                    {"code": "immutable_field", "field": violation},
                )

            # Step 2b: image-key ownership + existence validation (story 15.F8.2).
            # Only runs when the PATCH body contains selfie_key or profile_image_keys.
            if "selfie_key" in patch_data or "profile_image_keys" in patch_data:
                selfie_key_val = patch_data.get("selfie_key")
                photo_keys_val = patch_data.get("profile_image_keys") or []

                # 2b-i: Prefix ownership check (pure, no I/O).
                ownership_err = _validate_image_keys(
                    user_id=user_id,
                    selfie_key=selfie_key_val,
                    profile_image_keys=photo_keys_val,
                )
                if ownership_err is not None:
                    return _json_response(403, ownership_err)

                # 2b-ii: S3 headObject existence check.
                # The bucket is chosen by the user's sex: the PATCH body's sex
                # (already validated) else the DB row's. The JWT claim is NOT
                # used — it is empty until profile completion. The immutable
                # check above guarantees body and DB agree when both are set.
                bucket = _pick_bucket_name(patch_data.get("sex") or current.get("sex"))
                if bucket is None:
                    logger.warning(
                        "image_key_patch_sex_unresolved",
                        extra={"user_id": user_id},
                    )
                    return _json_response(
                        400,
                        {"error": "sex_not_configured", "detail": "user sex must be Male or Female"},
                    )

                # Keys that already became photos have no JPEG left to check
                # (story 16.F2.4: repeating the same keys changes nothing).
                with conn.cursor() as cur:
                    imported_keys = legacy_photos.already_imported(cur, user_id, photo_keys_val)
                new_photo_keys = list(dict.fromkeys(k for k in photo_keys_val if k not in imported_keys))

                all_keys_to_check: list[str] = []
                if selfie_key_val is not None:
                    all_keys_to_check.append(selfie_key_val)
                all_keys_to_check.extend(new_photo_keys)

                missing_key = _check_image_keys_exist(all_keys_to_check, bucket)
                if missing_key is not None:
                    return _json_response(400, {"code": "key_not_uploaded"})

            # Step 2c: legacy photo import (story 16.F2.4). Creates the
            # `processing` rows now, in this transaction; the background job is
            # started after the commit. Over the limit → nothing is written.
            if new_photo_keys:
                try:
                    with conn.cursor() as cur:
                        import_jobs = legacy_photos.start_import(cur, user_id, new_photo_keys)
                except legacy_photos.PhotoLimitReached:
                    return _json_response(
                        409, {"error": "photo_limit_reached", "max": legacy_photos.MAX_PHOTOS}
                    )

            # Step 3: build the proposed post-update row (for completion check)
            proposed = {**current, **patch_data}

            # Step 4: execute the UPDATE
            set_clauses = [f"{col} = %s" for col in patch_data]
            # Wrap dict values (jsonb columns like preferences) in psycopg2.extras.Json
            # so psycopg2 emits valid JSON literals. Without this, psycopg2 raises
            # "can't adapt type 'dict'" at execute time — there is no global Json
            # adapter registered in the knotify_db layer (only register_uuid()).
            set_values = [
                psycopg2.extras.Json(v) if isinstance(v, dict) else v
                for v in patch_data.values()
            ]

            # Story 7.3: when preferences is in the patch body, also write
            # preference_vector in the same UPDATE using an explicit ::vector cast.
            # psycopg2's default list adapter handles the Python list; the ::vector
            # cast coerces it to the pgvector column type — no register_vector() needed.
            if "preferences" in patch_data:
                pref_vector = encode_prefs(patch_data["preferences"])
                set_clauses.append("preference_vector = %s::vector")
                set_values.append(pref_vector)

            # Step 5: flip profile_complete_verified if qualifying
            was_incomplete = not current.get("profile_complete_verified")
            if _should_set_profile_complete(proposed) and was_incomplete:
                set_clauses.append("profile_complete_verified = true")
                flag_flipped = True

            set_clauses.append("updated_at = NOW()")
            update_sql = (
                f"UPDATE users SET {', '.join(set_clauses)} "
                f"WHERE user_id = %s::uuid "
                f"RETURNING *"
            )

            logger.info("patch_before_update_execute", extra={"user_id": user_id, "flag_flipped": flag_flipped, "n_set_clauses": len(set_clauses)})
            with conn.cursor() as cur:
                cur.execute(update_sql, [*set_values, user_id])
                logger.info("patch_after_update_execute", extra={"user_id": user_id})
                updated_row = cur.fetchone()
                logger.info("patch_after_update_fetch", extra={"user_id": user_id})
                updated = _row_to_dict(updated_row, cur.description) if updated_row else proposed

                # Siblings: full replace in the same transaction as the users UPDATE.
                if siblings is not None:
                    _replace_siblings(cur, user_id, siblings)
                updated["siblings"] = _fetch_siblings(cur, user_id)

    except Exception:
        conn.close()
        global _conn
        _conn = None
        raise
    # with conn: block has committed here (rls_context commits on exit)

    # Step 5b: start the background import of legacy photos (story 16.F2.4).
    import_failed = bool(import_jobs) and not _start_photo_imports(user_id, user_sex, bucket, import_jobs)

    # Step 6: best-effort post-commit calls AFTER Aurora commit, only on flag flip.
    # Order: Cognito attribute write first, then refresh Lambda invoke.
    # Both are best-effort; either failure logs a warning and returns HTTP 200.
    if flag_flipped:
        # Pull sex out of the post-update row so the Cognito gender attribute
        # tracks Aurora users.sex; missing/blank values fall through to
        # profile_complete-only (no harm — backfill script covers that case).
        proposed_sex = updated.get("sex") if isinstance(updated, dict) else None
        _write_cognito_profile_complete(user_id, sex=proposed_sex)
        _invoke_refresh_lambda()

    if import_failed:
        # The profile is saved; the same PATCH can simply be sent again, because
        # the failed import left no rows behind.
        return _json_response(503, {"error": "photo_import_unavailable"})
    return _json_response(200, updated)


def _handle_get_profiles_by_username(event: dict, user_id: str, user_sex: str) -> dict:
    """
    GET /v1/profiles?username=<value> — case-insensitive exact username search.

    Returns the deck-view subset for the single matching opposite-sex user, with
    `display_photo` resolved at PUBLIC tier (story 16.F2.7; `photo_url` and
    `chosen_profile_avatar` are no longer returned). Returns 404 when no match or RLS hides the result (same-sex user).
    """
    qs = event.get("queryStringParameters") or {}
    username = qs.get("username", "").strip()
    if not username:
        return _json_response(400, {"error": "username_required"})

    conn = _get_conn()
    try:
        with knotify_db.rls_context(conn, user_id, user_sex):
            with conn.cursor() as cur:
                cur.execute(_SELECT_DECK_BY_USERNAME_SQL, (username,))
                row = cur.fetchone()
                if row is None:
                    return _json_response(404, {"error": "not_found"})
                profile = _filter_to_deck_view(_row_to_dict(row, cur.description))
                photo_visibility.attach_display_photos(
                    cur, [profile], user_id, photo_visibility.Tier.PUBLIC
                )
    except Exception:
        conn.close()
        global _conn
        _conn = None
        raise

    return _json_response(200, profile)


def _handle_get_profiles_by_id(event: dict, user_id: str, user_sex: str) -> dict:
    """
    GET /v1/profiles/{userId} — relationship-gated profile view.

    The relationship between caller and target is resolved in the same RLS
    context as the profile read:
      - blocked (either direction)         -> 404 not_found
      - friends                            -> view "full" (+ phone_number)
      - pending friend request (either way) -> view "request" (no phone_number)
      - anyone else                        -> view "deck" (13 deck fields)
    "full" and "request" also carry `preferences` and `siblings`.
    Returns 404 if the target does not exist or RLS hides it.
    """
    path_params = event.get("pathParameters") or {}
    target_user_id = path_params.get("userId", "").strip()
    if not target_user_id:
        return _json_response(400, {"error": "userId_required"})

    conn = _get_conn()
    try:
        with knotify_db.rls_context(conn, user_id, user_sex):
            with conn.cursor() as cur:
                cur.execute(
                    _SELECT_RELATIONSHIP_SQL,
                    {"caller": user_id, "target": target_user_id},
                )
                blocked, friends, request_pending = cur.fetchone()
                if blocked:
                    return _json_response(404, {"error": "not_found"})

                if friends:
                    view, sql = "full", _SELECT_FRIEND_VIEW_BY_ID_SQL
                elif request_pending:
                    view, sql = "request", _SELECT_FULL_VIEW_BY_ID_SQL
                else:
                    view, sql = "deck", _SELECT_DECK_BY_ID_SQL

                cur.execute(sql, (target_user_id,))
                row = cur.fetchone()
                if row is None:
                    return _json_response(404, {"error": "not_found"})
                profile = _row_to_dict(row, cur.description)
                if view == "deck":
                    profile = _filter_to_deck_view(profile)
                else:
                    profile["siblings"] = _fetch_siblings(cur, target_user_id)
                profile["view"] = view
                # Story 16.F2.8: "full" (friend) resolves at FRIEND tier and may
                # carry `gallery`; "request" and "deck" resolve at PUBLIC tier and
                # never carry a gallery.
                if view == "full":
                    fragment = photo_visibility.resolve_display_photos(
                        cur, [target_user_id], user_id, photo_visibility.Tier.FRIEND
                    ).get(target_user_id)
                    profile.update(
                        fragment or {"display_photo": dict(photo_visibility.DEFAULT_DISPLAY_PHOTO)}
                    )
                else:
                    photo_visibility.attach_display_photos(
                        cur, [profile], user_id, photo_visibility.Tier.PUBLIC
                    )
    except Exception:
        conn.close()
        global _conn
        _conn = None
        raise

    return _json_response(200, profile)


# ---------------------------------------------------------------------------
# Route dispatcher
# ---------------------------------------------------------------------------

_PATH_PROFILE_ME = "/v1/profile/me"
_PATH_PROFILE_FILTERS = "/v1/profile/filters"
_PATH_PROFILES_PREFIX = "/v1/profiles"
_PROFILE_ID_RE = re.compile(r"^/v1/profiles/([0-9a-fA-F-]{36})$")


def _dispatch(event: dict, user_id: str, user_sex: str) -> dict:
    """
    Route the request to the appropriate sub-handler.

    Routes:
      GET  /v1/profile/me              → _handle_get_profile_me
      PATCH /v1/profile/me             → _handle_patch_profile_me
      GET  /v1/profile/filters         → _handle_get_profile_filters
      PATCH /v1/profile/filters        → _handle_patch_profile_filters
      GET  /v1/profiles?username=...   → _handle_get_profiles_by_username
      GET  /v1/profiles/{userId}       → _handle_get_profiles_by_id
    """
    http = event.get("requestContext", {}).get("http", {})
    method: str = http.get("method", "").upper()
    path: str = http.get("path", "")

    if method == "GET" and path == _PATH_PROFILE_ME:
        return _handle_get_profile_me(event, user_id, user_sex)

    if method == "PATCH" and path == _PATH_PROFILE_ME:
        return _handle_patch_profile_me(event, user_id, user_sex)

    if method == "GET" and path == _PATH_PROFILE_FILTERS:
        return _handle_get_profile_filters(event, user_id, user_sex)

    if method == "PATCH" and path == _PATH_PROFILE_FILTERS:
        return _handle_patch_profile_filters(event, user_id, user_sex)

    # GET /v1/profiles?username=...
    if method == "GET" and path == _PATH_PROFILES_PREFIX:
        return _handle_get_profiles_by_username(event, user_id, user_sex)

    # GET /v1/profiles/{userId}
    if method == "GET":
        m = _PROFILE_ID_RE.match(path)
        if m:
            return _handle_get_profiles_by_id(event, user_id, user_sex)

    logger.warning(
        "unmatched_route",
        extra={"method": method, "path": path},
    )
    return _json_response(404, {"error": "not_found"})


# ---------------------------------------------------------------------------
# Lambda entrypoint
# ---------------------------------------------------------------------------

@with_edge_secret
def handler(event: dict, context: object) -> dict:
    """
    knotify-profile Lambda entrypoint.

    Validates the edge secret (via @with_edge_secret decorator), extracts the
    user identity from JWT claims, and dispatches to the appropriate sub-handler.

    Args:
        event:   HTTP API Gateway v2 Lambda event.
        context: Lambda context object (unused).

    Returns:
        HTTP response dict with statusCode, headers, and body.
    """
    try:
        user_id, user_sex = _get_user_id_and_sex(event)
    except (KeyError, TypeError) as exc:
        logger.error(
            "jwt_claims_missing",
            extra={"error": str(exc)},
        )
        return _json_response(401, {"error": "unauthorized"})

    logger.info(
        "profile_request",
        extra={
            "user_id": user_id,
            "method": event.get("requestContext", {}).get("http", {}).get("method"),
            "path": event.get("requestContext", {}).get("http", {}).get("path"),
        },
    )

    return _dispatch(event, user_id, user_sex)
