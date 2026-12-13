"""
Live integration tests for story 16.F2.3 — the photo gallery on the dev stack.

These run only AFTER the phase 16 group A PR is merged and applied to dev
(the routes and the knotify-photos Lambda do not exist before that).

  LIVE-F2.3-1  Full round trip with a real JPEG: presign, upload through the
               presigned POST, complete, poll until ready, set a second photo
               as main, then LIST THE USER'S FOLDER IN S3 and fail on any
               object that is not a .webp with Content-Type image/webp and a
               long cache header (apart from `Incoming/`, which must be empty
               once processing is done).
  LIVE-F2.3-2  Worst case: a JPEG of about 10 MB must be ready well inside the
               50 s budget. The measured time is printed (-s) and is the number
               to record in context.md.
  LIVE-F2.3-3  An upload above 10 MB is rejected by S3 itself (signed
               content-length-range).

Required environment (same as test_uploads_e2e.py):
  KNOTIFY_RUN_INTEGRATION=1, AWS_REGION, DISTRIBUTION_DOMAIN_NAME, EDGE_SECRET,
  MALE_BUCKET_NAME, COGNITO_USER_POOL_ID, COGNITO_INTEGRATION_TEST_CLIENT_ID,
  AURORA_HOST, AURORA_PORT, AURORA_DBNAME, AURORA_MASTER_SECRET_ARN

Run:
    KNOTIFY_RUN_INTEGRATION=1 pytest infrastructure/src/tests/integration/test_photo_gallery_live.py -v -m integration -s
"""

from __future__ import annotations

import hashlib
import io
import os
import time

import pytest

from .test_uploads_e2e import (
    _authed_headers,
    _check_run_gate,
    _create_and_complete_user,
    _require_env,
    _teardown_user,
)

pytestmark = pytest.mark.integration

_PROCESSING_BUDGET_SECONDS = 50
_POLL_INTERVAL_SECONDS = 1.0


def _jpeg(width: int, height: int, quality: int = 90) -> bytes:
    from PIL import Image

    image = Image.linear_gradient("L").resize((width, height)).convert("RGB")
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return out.getvalue()


def _noisy_jpeg_near(limit_bytes: int) -> bytes:
    """A noisy (hard to compress) JPEG just under `limit_bytes`: the worst case."""
    from PIL import Image

    width, height = 3600, 2700
    image = Image.frombytes("RGB", (width, height), os.urandom(width * height * 3))
    for quality in (95, 92, 90, 85, 80, 70, 60, 50, 40):
        out = io.BytesIO()
        image.save(out, "JPEG", quality=quality)
        if out.tell() <= limit_bytes:
            return out.getvalue()
    raise AssertionError("could not build a JPEG under the limit")


class _Api:
    def __init__(self, domain: str, edge_secret: str, token: str) -> None:
        import requests

        self._requests, self._base = requests, f"https://{domain}"
        self._headers = _authed_headers(token, edge_secret)

    def call(self, method: str, path: str):
        return self._requests.request(
            method, self._base + path, headers=self._headers, timeout=30
        )

    def upload(self, image: bytes) -> str:
        """Presign, upload through the presigned POST, complete; return photo id."""
        created = self.call("POST", "/v1/profile/gallery")
        assert created.status_code == 201, created.text
        body = created.json()
        sent = self._requests.post(
            body["upload"]["url"],
            data=body["upload"]["fields"],
            files={"file": ("photo.jpg", image, "image/jpeg")},
            timeout=120,
        )
        assert sent.status_code in (200, 201, 204), sent.text
        done = self.call("POST", f"/v1/profile/gallery/{body['photoId']}/complete")
        assert done.status_code == 202, done.text
        return body["photoId"]

    def wait_ready(self, photo_id: str) -> float:
        """Poll like the app does; return seconds until `ready`."""
        started = time.monotonic()
        while True:
            status = self.call("GET", f"/v1/profile/gallery/{photo_id}").json()
            if status["status"] == "ready":
                return time.monotonic() - started
            assert status["status"] in ("pending", "processing"), status
            assert time.monotonic() - started < 70, f"still {status} after 70 s"
            time.sleep(_POLL_INTERVAL_SECONDS)


@pytest.fixture
def live_user():
    _check_run_gate()
    import boto3

    region = _require_env("AWS_REGION")
    settings = {
        "domain": _require_env("DISTRIBUTION_DOMAIN_NAME"),
        "edge_secret": _require_env("EDGE_SECRET"),
        "bucket": _require_env("MALE_BUCKET_NAME"),
        "pool": _require_env("COGNITO_USER_POOL_ID"),
        "client": _require_env("COGNITO_INTEGRATION_TEST_CLIENT_ID"),
        "aurora": (
            _require_env("AURORA_HOST"),
            int(_require_env("AURORA_PORT")),
            _require_env("AURORA_DBNAME"),
            _require_env("AURORA_MASTER_SECRET_ARN"),
        ),
    }
    cognito = boto3.client("cognito-idp", region_name=region)
    sm = boto3.client("secretsmanager", region_name=region)
    user = _create_and_complete_user(
        cognito_client=cognito,
        integration_client_id=settings["client"],
        user_pool_id=settings["pool"],
        domain=settings["domain"],
        edge_secret=settings["edge_secret"],
        region=region,
        sex="Male",
    )
    api = _Api(settings["domain"], settings["edge_secret"], user["access_token"])
    try:
        yield api, user, boto3.client("s3", region_name=region), settings["bucket"]
    finally:
        api.call("DELETE", "/v1/profile/gallery")
        host, port, dbname, secret = settings["aurora"]
        _teardown_user(
            cognito_client=cognito, sm_client=sm, user_pool_id=settings["pool"],
            email=user["email"], user_sub=user["sub"], aurora_host=host,
            aurora_port=port, aurora_dbname=dbname, master_secret_arn=secret,
        )


def _assert_only_webp(s3, bucket: str, user_sub: str) -> int:
    """The storage rule. Returns the number of .webp objects found."""
    hashed = hashlib.sha256(user_sub.encode()).hexdigest()
    found = 0
    for prefix in (f"{hashed}/", f"Incoming/{hashed}/"):
        listing = s3.list_objects_v2(Bucket=bucket, Prefix=prefix)
        for item in listing.get("Contents", []):
            key = item["Key"]
            assert not key.startswith("Incoming/"), f"original left behind: {key}"
            if "/Selfie/" in key:
                continue
            assert key.endswith(".webp"), f"non-WebP object stored: {key}"
            head = s3.head_object(Bucket=bucket, Key=key)
            assert head["ContentType"] == "image/webp", key
            assert "max-age=31536000" in head["CacheControl"], key
            found += 1
    return found


def test_given_real_jpeg_when_uploaded_and_set_main_then_only_webp_files_in_users_folder(live_user):
    api, user, s3, bucket = live_user
    first = api.upload(_jpeg(1600, 1200))
    api.wait_ready(first)
    second = api.upload(_jpeg(1200, 1600))
    api.wait_ready(second)

    assert _assert_only_webp(s3, bucket, user["sub"]) == 15  # two photos x 5 files + the main copy x 5

    assert api.call("PUT", f"/v1/profile/gallery/{second}/main").status_code == 200
    assert _assert_only_webp(s3, bucket, user["sub"]) == 15

    listed = api.call("GET", "/v1/profile/gallery").json()["photos"]
    assert [p["photoId"] for p in listed] == [second, first]
    import requests

    assert requests.get(listed[0]["urls"]["card"], timeout=20).status_code == 200


def test_given_ten_megabyte_jpeg_when_completed_then_ready_inside_the_50_second_budget(live_user):
    api, _, _, _ = live_user
    image = _noisy_jpeg_near(10 * 1024 * 1024 - 1024)

    photo_id = api.upload(image)
    elapsed = api.wait_ready(photo_id)

    print(f"MEASURED: {len(image) / 1e6:.1f} MB JPEG ready after {elapsed:.1f} s (includes polling)")
    assert elapsed < _PROCESSING_BUDGET_SECONDS


def test_given_upload_above_10mb_then_s3_rejects_it(live_user):
    import requests

    api, _, _, _ = live_user
    created = api.call("POST", "/v1/profile/gallery").json()

    sent = requests.post(
        created["upload"]["url"],
        data=created["upload"]["fields"],
        files={"file": ("photo.jpg", b"\xff\xd8\xff" + b"0" * (11 * 1024 * 1024), "image/jpeg")},
        timeout=120,
    )

    assert sent.status_code == 400  # EntityTooLarge
