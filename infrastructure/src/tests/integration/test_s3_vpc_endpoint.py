"""
Integration tests for story 15.F1.4 — Two sex-partitioned S3 buckets +
VPC Gateway endpoint.

Tests run against the live dev AWS stack.  They require:
  MALE_BUCKET_NAME   — name of the male photo bucket (from TF output)
  FEMALE_BUCKET_NAME — name of the female photo bucket (from TF output)
  AWS_REGION         — e.g. eu-central-1

Skip when these env vars are absent (live dev environment not configured).

Design note — VPC Gateway endpoint validation:
  The S3 VPC Gateway endpoint cannot be exercised from an external test runner
  (the endpoint only routes traffic that originates inside the VPC).  Its
  correctness is proven structurally: the private subnets have NO NAT gateway
  and NO Internet Gateway, so the ONLY path for a VPC-resident Lambda to reach
  S3 is through the Gateway endpoint.  The tftest.hcl plan-mode tests (T13/T14)
  verify that the endpoint and its route-table associations are planned.  The
  _smoke Lambda at infrastructure/src/functions/_smoke/handler.py is a local
  packaging test only and is NOT deployed to AWS.

  The integration tests here verify the two buckets exist and are accessible
  with the correct configuration, which is a sufficient live-stack smoke test
  for the S3 tier of this story.
"""

from __future__ import annotations

import os

import pytest


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(
            f"Required env var {name!r} is not set — "
            "live dev AWS environment not configured.  "
            "Set MALE_BUCKET_NAME, FEMALE_BUCKET_NAME, and AWS_REGION to run."
        )
    return value


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def s3_client():
    """
    Return a boto3 S3 client for the dev region.

    Skips if boto3 is not installed (non-AWS environment).
    """
    try:
        import boto3
    except ImportError:
        pytest.skip("boto3 is not installed — live AWS environment required")

    region = _require_env("AWS_REGION")
    return boto3.client("s3", region_name=region)


@pytest.fixture(scope="module")
def male_bucket_name():
    return _require_env("MALE_BUCKET_NAME")


@pytest.fixture(scope="module")
def female_bucket_name():
    return _require_env("FEMALE_BUCKET_NAME")


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_given_live_dev_stack_when_listing_male_bucket_then_succeeds(
    s3_client, male_bucket_name
):
    """
    Given: live dev S3 stack deployed
    When:  list_objects_v2 is called on the male photo bucket
    Then:  the call succeeds (bucket exists and is accessible with caller credentials)
    """
    response = s3_client.list_objects_v2(Bucket=male_bucket_name)
    assert response["ResponseMetadata"]["HTTPStatusCode"] == 200, (
        f"list_objects_v2 on male bucket {male_bucket_name!r} returned "
        f"HTTP {response['ResponseMetadata']['HTTPStatusCode']}"
    )
    # Empty bucket is expected; just confirm the response shape is correct.
    assert "Contents" in response or "KeyCount" in response, (
        "Response must contain 'Contents' or 'KeyCount' key"
    )


@pytest.mark.integration
def test_given_live_dev_stack_when_listing_female_bucket_then_succeeds(
    s3_client, female_bucket_name
):
    """
    Given: live dev S3 stack deployed
    When:  list_objects_v2 is called on the female photo bucket
    Then:  the call succeeds
    """
    response = s3_client.list_objects_v2(Bucket=female_bucket_name)
    assert response["ResponseMetadata"]["HTTPStatusCode"] == 200, (
        f"list_objects_v2 on female bucket {female_bucket_name!r} returned "
        f"HTTP {response['ResponseMetadata']['HTTPStatusCode']}"
    )
    assert "Contents" in response or "KeyCount" in response


@pytest.mark.integration
def test_given_male_bucket_when_getting_encryption_then_aes256(
    s3_client, male_bucket_name
):
    """
    Given: male photo bucket deployed
    When:  get_bucket_encryption is called
    Then:  SSE algorithm is AES256
    """
    response = s3_client.get_bucket_encryption(Bucket=male_bucket_name)
    rules = response["ServerSideEncryptionConfiguration"]["Rules"]
    assert len(rules) >= 1, "Male bucket must have at least one SSE rule"
    sse_config = rules[0]["ApplyServerSideEncryptionByDefault"]
    assert sse_config["SSEAlgorithm"] == "AES256", (
        f"Male bucket SSE algorithm must be AES256, got {sse_config['SSEAlgorithm']!r}"
    )


@pytest.mark.integration
def test_given_female_bucket_when_getting_encryption_then_aes256(
    s3_client, female_bucket_name
):
    """
    Given: female photo bucket deployed
    When:  get_bucket_encryption is called
    Then:  SSE algorithm is AES256
    """
    response = s3_client.get_bucket_encryption(Bucket=female_bucket_name)
    rules = response["ServerSideEncryptionConfiguration"]["Rules"]
    assert len(rules) >= 1, "Female bucket must have at least one SSE rule"
    sse_config = rules[0]["ApplyServerSideEncryptionByDefault"]
    assert sse_config["SSEAlgorithm"] == "AES256", (
        f"Female bucket SSE algorithm must be AES256, got {sse_config['SSEAlgorithm']!r}"
    )


@pytest.mark.integration
def test_given_male_bucket_when_getting_versioning_then_enabled(
    s3_client, male_bucket_name
):
    """
    Given: male photo bucket deployed
    When:  get_bucket_versioning is called
    Then:  versioning status is 'Enabled'
    """
    response = s3_client.get_bucket_versioning(Bucket=male_bucket_name)
    assert response.get("Status") == "Enabled", (
        f"Male bucket versioning must be Enabled, got {response.get('Status')!r}"
    )


@pytest.mark.integration
def test_given_female_bucket_when_getting_versioning_then_enabled(
    s3_client, female_bucket_name
):
    """
    Given: female photo bucket deployed
    When:  get_bucket_versioning is called
    Then:  versioning status is 'Enabled'
    """
    response = s3_client.get_bucket_versioning(Bucket=female_bucket_name)
    assert response.get("Status") == "Enabled", (
        f"Female bucket versioning must be Enabled, got {response.get('Status')!r}"
    )


@pytest.mark.integration
def test_given_male_bucket_when_checking_public_access_block_then_all_blocked(
    s3_client, male_bucket_name
):
    """
    Given: male photo bucket deployed
    When:  get_public_access_block is called
    Then:  all four public-access-block flags are True
    """
    response = s3_client.get_public_access_block(Bucket=male_bucket_name)
    cfg = response["PublicAccessBlockConfiguration"]
    assert cfg["BlockPublicAcls"] is True, "Male bucket BlockPublicAcls must be True"
    assert cfg["BlockPublicPolicy"] is True, "Male bucket BlockPublicPolicy must be True"
    assert cfg["IgnorePublicAcls"] is True, "Male bucket IgnorePublicAcls must be True"
    assert cfg["RestrictPublicBuckets"] is True, "Male bucket RestrictPublicBuckets must be True"


@pytest.mark.integration
def test_given_female_bucket_when_checking_public_access_block_then_all_blocked(
    s3_client, female_bucket_name
):
    """
    Given: female photo bucket deployed
    When:  get_public_access_block is called
    Then:  all four public-access-block flags are True
    """
    response = s3_client.get_public_access_block(Bucket=female_bucket_name)
    cfg = response["PublicAccessBlockConfiguration"]
    assert cfg["BlockPublicAcls"] is True, "Female bucket BlockPublicAcls must be True"
    assert cfg["BlockPublicPolicy"] is True, "Female bucket BlockPublicPolicy must be True"
    assert cfg["IgnorePublicAcls"] is True, "Female bucket IgnorePublicAcls must be True"
    assert cfg["RestrictPublicBuckets"] is True, "Female bucket RestrictPublicBuckets must be True"


@pytest.mark.integration
def test_given_male_bucket_when_getting_lifecycle_then_has_delete_orphans_rule(
    s3_client, male_bucket_name
):
    """
    Given: male photo bucket deployed
    When:  get_bucket_lifecycle_configuration is called
    Then:  a 'delete-orphans' rule exists that expires uploads/staging/ objects after 1 day
    """
    response = s3_client.get_bucket_lifecycle_configuration(Bucket=male_bucket_name)
    rules = response["Rules"]
    matching = [
        r for r in rules
        if r.get("ID") == "delete-orphans"
        and r.get("Filter", {}).get("Prefix") == "uploads/staging/"
        and r.get("Expiration", {}).get("Days") == 1
        and r.get("Status") == "Enabled"
    ]
    assert len(matching) == 1, (
        f"Male bucket must have a 'delete-orphans' lifecycle rule expiring "
        f"uploads/staging/ objects after 1 day.  Found rules: {rules!r}"
    )


@pytest.mark.integration
def test_given_female_bucket_when_getting_lifecycle_then_has_delete_orphans_rule(
    s3_client, female_bucket_name
):
    """
    Given: female photo bucket deployed
    When:  get_bucket_lifecycle_configuration is called
    Then:  a 'delete-orphans' rule exists that expires uploads/staging/ objects after 1 day
    """
    response = s3_client.get_bucket_lifecycle_configuration(Bucket=female_bucket_name)
    rules = response["Rules"]
    matching = [
        r for r in rules
        if r.get("ID") == "delete-orphans"
        and r.get("Filter", {}).get("Prefix") == "uploads/staging/"
        and r.get("Expiration", {}).get("Days") == 1
        and r.get("Status") == "Enabled"
    ]
    assert len(matching) == 1, (
        f"Female bucket must have a 'delete-orphans' lifecycle rule expiring "
        f"uploads/staging/ objects after 1 day.  Found rules: {rules!r}"
    )


@pytest.mark.integration
def test_given_male_bucket_when_getting_lifecycle_then_has_intelligent_tiering_rule(
    s3_client, male_bucket_name
):
    """
    Given: male photo bucket deployed
    When:  get_bucket_lifecycle_configuration is called
    Then:  an 'intelligent-tiering' rule exists transitioning to STANDARD_IA after 30 days
    """
    response = s3_client.get_bucket_lifecycle_configuration(Bucket=male_bucket_name)
    rules = response["Rules"]
    matching = [
        r for r in rules
        if r.get("ID") == "intelligent-tiering"
        and r.get("Status") == "Enabled"
        and any(
            t.get("Days") == 30 and t.get("StorageClass") == "STANDARD_IA"
            for t in r.get("Transitions", [])
        )
    ]
    assert len(matching) == 1, (
        f"Male bucket must have an 'intelligent-tiering' lifecycle rule "
        f"transitioning to STANDARD_IA after 30 days.  Found rules: {rules!r}"
    )


@pytest.mark.integration
def test_given_female_bucket_when_getting_lifecycle_then_has_intelligent_tiering_rule(
    s3_client, female_bucket_name
):
    """
    Given: female photo bucket deployed
    When:  get_bucket_lifecycle_configuration is called
    Then:  an 'intelligent-tiering' rule exists transitioning to STANDARD_IA after 30 days
    """
    response = s3_client.get_bucket_lifecycle_configuration(Bucket=female_bucket_name)
    rules = response["Rules"]
    matching = [
        r for r in rules
        if r.get("ID") == "intelligent-tiering"
        and r.get("Status") == "Enabled"
        and any(
            t.get("Days") == 30 and t.get("StorageClass") == "STANDARD_IA"
            for t in r.get("Transitions", [])
        )
    ]
    assert len(matching) == 1, (
        f"Female bucket must have an 'intelligent-tiering' lifecycle rule "
        f"transitioning to STANDARD_IA after 30 days.  Found rules: {rules!r}"
    )


@pytest.mark.integration
def test_given_male_bucket_name_when_checking_name_pattern_then_matches_sex_partition(
    male_bucket_name
):
    """
    Given: male bucket name from TF output
    When:  the name is inspected
    Then:  it starts with 'knotify-photos-male-' confirming sex partitioning
    """
    assert male_bucket_name.startswith("knotify-photos-male-"), (
        f"Male bucket name {male_bucket_name!r} must start with 'knotify-photos-male-'"
    )


@pytest.mark.integration
def test_given_female_bucket_name_when_checking_name_pattern_then_matches_sex_partition(
    female_bucket_name
):
    """
    Given: female bucket name from TF output
    When:  the name is inspected
    Then:  it starts with 'knotify-photos-female-' confirming sex partitioning
    """
    assert female_bucket_name.startswith("knotify-photos-female-"), (
        f"Female bucket name {female_bucket_name!r} must start with 'knotify-photos-female-'"
    )
