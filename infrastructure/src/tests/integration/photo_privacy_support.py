"""Helpers for the end-to-end photo privacy test (story 16.F7.2).

Nothing here talks to AWS, so everything in this file is unit tested in CI
(`test_photo_privacy_support.py`) before the live test ever runs:

  * the oracle: the hand-written visibility table of `test_photo_visibility.py`
    (story 16.F2.6), loaded by path so there is ONE table, not a copy that can
    drift from it;
  * the detail measure that tells a blurred picture from a clear one;
  * the checkers that compare one response against the oracle's outcome.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import random
import sys
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

_SRC = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
for _layer in ("observability", "db", "image"):
    _path = os.path.join(_SRC, "layers", _layer)
    if _path not in sys.path:
        sys.path.insert(0, _path)

from knotify_image.photo_variants import BLUR_SOURCE_LONGEST_SIDE  # noqa: E402
from knotify_obs.photo_visibility import Tier  # noqa: E402

# ---------------------------------------------------------------------------
# Oracle
# ---------------------------------------------------------------------------

_TABLE_FILE = os.path.join(
    _SRC, "layers", "observability", "tests", "test_photo_visibility.py"
)
_GRID_ORDER = [
    (public, friends, grant)
    for public in (False, True)
    for friends in (False, True)
    for grant in (False, True)
]


def _load_table() -> dict:
    spec = importlib.util.spec_from_file_location("photo_visibility_oracle_table", _TABLE_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.GRID_ORDER == _GRID_ORDER, "the oracle's column order changed"
    return module.EXPECTED


EXPECTED = _load_table()


def expected_outcome(
    tier: Tier,
    *,
    avatar_active: bool,
    avatar_chosen: bool,
    has_photo: bool,
    public: bool,
    friends: bool,
    grant: bool,
) -> str:
    """One of A (avatar), D (default), B (blurred), C (clear), G (clear + gallery)."""
    key = (tier, (avatar_active, "male3" if avatar_chosen else None), has_photo)
    return EXPECTED[key][_GRID_ORDER.index((public, friends, grant))]


# ---------------------------------------------------------------------------
# Detail measure
# ---------------------------------------------------------------------------

# A blurred file is a 24 px shrink that was enlarged and smoothed, so it holds
# nothing a 24 px picture could not hold. The measure shrinks any picture to
# that size, enlarges it back the same way and returns the root-mean-square
# brightness error (0 to 255) between the picture and that round trip.
# Calibrated on the variants `make_variants` produces: blurred files measure
# about 2, clear ones 6 and more (see the unit test for the margins).
BLUR_SIZE = BLUR_SOURCE_LONGEST_SIDE
BLURRED_MAX_DETAIL = 3.5
CLEAR_MIN_DETAIL = 5.0


def detail_above_blur_size(image_bytes: bytes, blur_size: int = BLUR_SIZE) -> float:
    image = Image.open(io.BytesIO(image_bytes)).convert("L")
    small = image.copy()
    small.thumbnail((blur_size, blur_size), Image.Resampling.LANCZOS)
    restored = small.resize(image.size, Image.Resampling.BICUBIC)
    squared = ImageChops.difference(image, restored).point(lambda value: value * value)
    return ImageStat.Stat(squared).mean[0] ** 0.5


def make_detailed_photo(width: int = 1600, height: int = 1200, seed: int = 7) -> Image.Image:
    """Deterministic test picture full of detail: stripes, hard-edged shapes and grain."""
    rng = random.Random(seed)
    photo = Image.linear_gradient("L").resize((width, height)).convert("RGB")
    draw = ImageDraw.Draw(photo)
    for x in range(0, width, 14):
        draw.line((x, 0, x, height), fill=(30, 30, 30) if (x // 14) % 2 else (225, 225, 225), width=7)
    for _ in range(60):
        x, y = rng.randrange(width), rng.randrange(height)
        size = rng.randrange(20, max(width, height) // 6)
        colour = tuple(rng.randrange(256) for _ in range(3))
        draw.rectangle((x, y, x + size, y + size), fill=colour, outline=(0, 0, 0), width=3)
    grain = Image.frombytes("L", (width, height), rng.randbytes(width * height)).convert("RGB")
    return Image.blend(photo, grain, 0.15).filter(ImageFilter.UnsharpMask(2, 80, 0))


def make_detailed_jpeg(width: int = 1600, height: int = 1200, seed: int = 7) -> bytes:
    out = io.BytesIO()
    make_detailed_photo(width, height, seed).save(out, "JPEG", quality=92)
    return out.getvalue()


# ---------------------------------------------------------------------------
# Response checkers
# ---------------------------------------------------------------------------

FORBIDDEN_FOR_NON_ENTITLED = ("ProfileImages/", "Incoming/", "Selfie/", "clear_")
SIGNED_URL_PARTS = ("Expires", "Signature", "Key-Pair-Id")
SIZES = {"B": {"thumb", "card"}, "C": {"thumb", "card", "full"}, "G": {"thumb", "card", "full"}}


def owner_folder(owner_id: str) -> str:
    return hashlib.sha256(owner_id.encode()).hexdigest()


def collect_urls(value) -> list[str]:
    """Every string in a JSON value that is an https URL."""
    if isinstance(value, str):
        return [value] if value.startswith("https://") else []
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    return [url for item in items for url in collect_urls(item)]


def assert_signed_for_one_path(url: str) -> None:
    """A canned-policy URL: Expires + Signature + Key-Pair-Id, and no `Policy`.

    CloudFront signs the exact URL for a canned policy, so the path cannot be
    changed. A custom `Policy` could carry a wildcard resource, which would
    allow other paths; its absence is what this checks.
    """
    query = parse_qs(urlparse(url).query)
    for part in SIGNED_URL_PARTS:
        assert part in query, f"{part} missing from {url}"
    assert "Policy" not in query, f"custom policy (possible wildcard) in {url}"


def _assert_photo_urls(photo: dict, owner_id: str, folder: str, prefix: str, sizes: set[str]) -> None:
    assert set(photo["urls"]) == sizes, photo["urls"].keys()
    for size, url in photo["urls"].items():
        assert_signed_for_one_path(url)
        expected_path = f"/{owner_folder(owner_id)}/{folder}/{photo['photo_id']}/{prefix}{size}.webp"
        assert urlparse(url).path == expected_path, f"{urlparse(url).path} != {expected_path}"


def assert_outcome(
    code: str,
    fragment: dict,
    *,
    owner_id: str,
    owner_photo_ids: list[str],
    main_photo_id: str,
    avatar_key: str | None,
    gallery_surface: bool,
) -> None:
    """The response fragment (`display_photo` + optional `gallery`) shows outcome `code`.

    `gallery_surface` is True only for the surface that may carry a gallery (a
    friend's full profile). Everywhere else a gallery must be absent.
    """
    photo = fragment["display_photo"]
    gallery = fragment.get("gallery")
    if code == "A":
        assert photo == {"kind": "avatar", "avatar_key": avatar_key}, photo
    elif code == "D":
        assert photo == {"kind": "default"}, photo
    else:
        assert photo["kind"] == "photo" and photo["photo_id"] == main_photo_id, photo
        assert photo["blurred"] is (code == "B"), photo
        prefix = "blur_" if code == "B" else "clear_"
        _assert_photo_urls(photo, owner_id, "MainProfilePic", prefix, SIZES[code])
    if code == "G" and gallery_surface:
        assert gallery is not None and [g["photo_id"] for g in gallery] == owner_photo_ids
        for entry in gallery:
            assert entry["blurred"] is False
            _assert_photo_urls(entry, owner_id, "ProfileImages", "clear_", SIZES["G"])
    else:
        assert gallery is None, "gallery present where the table does not allow it"


def assert_no_clear_material(response_text: str) -> None:
    """For a viewer who is not entitled to a clear photo: nothing clear or raw anywhere."""
    for forbidden in FORBIDDEN_FOR_NON_ENTITLED:
        assert forbidden not in response_text, f"{forbidden!r} leaked in {response_text[:300]}"


def edited_to_clear(url: str) -> str:
    """The same URL, signature untouched, with the file name changed to its `clear_` twin."""
    assert "/blur_" in url
    return url.replace("/blur_", "/clear_")


def without_signature(url: str) -> str:
    return url.split("?", 1)[0]
