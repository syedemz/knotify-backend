"""Unit tests for the helpers of the live photo privacy test (story 16.F7.2).

They run in CI without AWS. They prove two things the live run depends on:
  - the detail measure really separates the blurred files `make_variants`
    produces from the clear ones, with a wide margin on both sides;
  - the checkers accept exactly what the real resolver builds for every cell of
    the visibility table, and reject the leaks they exist to catch.
"""

from __future__ import annotations

import io
import itertools

import pytest
from PIL import Image, ImageFilter

from . import photo_privacy_support as support  # sets up sys.path for the layers; keep first

from knotify_image.photo_variants import make_variants  # noqa: E402
from knotify_obs import photo_visibility as pv  # noqa: E402
from knotify_obs.photo_visibility import OwnerData, Tier  # noqa: E402

OWNER = "22222222-2222-4222-8222-222222222222"
MAIN_PHOTO = "33333333-3333-4333-8333-333333333333"
PHOTOS = [MAIN_PHOTO, "44444444-4444-4444-8444-444444444444"]
AVATAR = "female3"


# ---------------------------------------------------------------------------
# The detail measure, on the real variants
# ---------------------------------------------------------------------------


def _smooth_photo(width: int, height: int) -> bytes:
    """A photo-like picture with soft shapes and little fine detail."""
    from PIL import ImageDraw

    photo = Image.linear_gradient("L").resize((width, height)).convert("RGB")
    draw = ImageDraw.Draw(photo)
    for index in range(12):
        x, y, r = (index * 331) % width, (index * 197) % height, width // 7
        draw.ellipse((x - r, y - r, x + r, y + r), fill=(index * 20 % 256, 90, 255 - index * 15))
    out = io.BytesIO()
    photo.filter(ImageFilter.GaussianBlur(width / 100)).save(out, "JPEG", quality=92)
    return out.getvalue()


@pytest.fixture(scope="module", params=["detailed_landscape", "detailed_portrait", "smooth"])
def variants(request) -> dict[str, bytes]:
    source = {
        "detailed_landscape": lambda: support.make_detailed_jpeg(1600, 1200, seed=7),
        "detailed_portrait": lambda: support.make_detailed_jpeg(1200, 1600, seed=3),
        "smooth": lambda: _smooth_photo(1600, 1200),
    }[request.param]()
    return make_variants(source)


@pytest.mark.parametrize("name", ["blur_thumb", "blur_card"])
def test_given_blurred_variant_then_detail_above_the_blur_size_is_within_the_bound(variants, name):
    assert support.detail_above_blur_size(variants[name]) <= support.BLURRED_MAX_DETAIL


@pytest.mark.parametrize("name", ["clear_thumb", "clear_card", "clear_full"])
def test_given_clear_variant_then_detail_is_above_the_blurred_bound(variants, name):
    assert support.detail_above_blur_size(variants[name]) > support.BLURRED_MAX_DETAIL


@pytest.mark.parametrize("name", ["clear_thumb", "clear_card", "clear_full"])
def test_given_detailed_photo_when_clear_then_detail_reaches_the_clear_minimum(name):
    made = make_variants(support.make_detailed_jpeg())

    assert support.detail_above_blur_size(made[name]) >= support.CLEAR_MIN_DETAIL


def test_given_detailed_photo_then_every_clear_variant_is_at_least_five_times_its_blurred_twin():
    made = make_variants(support.make_detailed_jpeg())
    for size in ("thumb", "card"):
        clear = support.detail_above_blur_size(made[f"clear_{size}"])
        blurred = support.detail_above_blur_size(made[f"blur_{size}"])
        assert clear >= 5 * blurred


def test_given_a_light_blur_of_the_full_photo_then_the_measure_rejects_it():
    """A weak blur (the thing the pipeline avoids) keeps its detail and must fail the check."""
    image = support.make_detailed_photo().filter(ImageFilter.GaussianBlur(2))
    out = io.BytesIO()
    image.save(out, "WEBP", quality=80)

    assert support.detail_above_blur_size(out.getvalue()) > support.BLURRED_MAX_DETAIL


def test_given_flat_picture_then_detail_is_zero():
    out = io.BytesIO()
    Image.new("RGB", (400, 300), (10, 120, 200)).save(out, "WEBP", lossless=True)

    assert support.detail_above_blur_size(out.getvalue()) == pytest.approx(0, abs=0.5)


# ---------------------------------------------------------------------------
# The oracle is the F2.6 table
# ---------------------------------------------------------------------------


def test_oracle_has_every_row_of_the_visibility_table():
    assert len(support.EXPECTED) == 24


@pytest.mark.parametrize(
    "tier, flags, code",
    [
        (Tier.PUBLIC, dict(public=False, friends=True, grant=True), "B"),
        (Tier.PUBLIC, dict(public=True, friends=False, grant=False), "C"),
        (Tier.FRIEND, dict(public=False, friends=False, grant=False), "B"),
        (Tier.FRIEND, dict(public=False, friends=False, grant=True), "G"),
        (Tier.FRIEND, dict(public=False, friends=True, grant=False), "G"),
    ],
)
def test_given_known_prd_rows_then_oracle_answers_as_the_prd(tier, flags, code):
    outcome = support.expected_outcome(
        tier, avatar_active=False, avatar_chosen=False, has_photo=True, **flags
    )
    assert outcome == code


# ---------------------------------------------------------------------------
# The checkers against the real resolver, every cell of the table
# ---------------------------------------------------------------------------


def _sign(key, bucket_owner, expires_epoch=None):
    return f"https://cdn.test/{key}?Expires={expires_epoch}&Signature=sig&Key-Pair-Id=kp"


def _resolve(tier, *, avatar_active, avatar_chosen, has_photo, public, friends, grant):
    owner = OwnerData(
        owner_id=OWNER, sex="Female", public_photos_visible=public, friends_photos_visible=friends,
        avatar_active=avatar_active, avatar_key=AVATAR if avatar_chosen else None,
        main_photo_id=MAIN_PHOTO if has_photo else None, viewer_has_grant=grant,
    )
    decision = pv.decide_for_owner(owner, tier)
    fragment = {"display_photo": pv.build_display_photo(decision, owner, expires_epoch=1, sign=_sign)}
    if decision.gallery:
        fragment["gallery"] = pv.build_gallery(
            decision, owner, [(PHOTOS[0], True), (PHOTOS[1], False)], expires_epoch=1, sign=_sign
        )
    return fragment


CELLS = [
    (tier, active, chosen, photo, *flags)
    for tier in (Tier.PUBLIC, Tier.FRIEND)
    for active, chosen in ((True, True), (True, False), (False, True), (False, False))
    for photo in (True, False)
    for flags in itertools.product([False, True], repeat=3)
]


@pytest.mark.parametrize("cell", CELLS, ids=lambda c: "-".join(str(int(x)) if isinstance(x, bool) else x.value for x in c))
def test_given_real_resolver_output_then_checkers_accept_it_for_every_table_cell(cell):
    tier, active, chosen, photo, public, friends, grant = cell
    flags = dict(avatar_active=active, avatar_chosen=chosen, has_photo=photo,
                 public=public, friends=friends, grant=grant)
    code = support.expected_outcome(tier, **flags)
    fragment = _resolve(tier, **flags)

    support.assert_outcome(
        code, fragment, owner_id=OWNER, owner_photo_ids=PHOTOS, main_photo_id=MAIN_PHOTO,
        avatar_key=AVATAR, gallery_surface=True,
    )
    if code in "ABD":
        support.assert_no_clear_material(str(fragment))
        assert not any("clear_" in url for url in support.collect_urls(fragment))


def _blurred_fragment():
    return _resolve(Tier.PUBLIC, avatar_active=False, avatar_chosen=False, has_photo=True,
                    public=False, friends=False, grant=False)


def _check_blurred(fragment):
    support.assert_outcome(
        "B", fragment, owner_id=OWNER, owner_photo_ids=PHOTOS, main_photo_id=MAIN_PHOTO,
        avatar_key=None, gallery_surface=False,
    )


def test_given_blurred_response_with_a_clear_url_then_checker_rejects_it():
    fragment = _blurred_fragment()
    fragment["display_photo"]["urls"]["card"] = fragment["display_photo"]["urls"]["card"].replace("blur_", "clear_")

    with pytest.raises(AssertionError):
        _check_blurred(fragment)


def test_given_blurred_response_with_a_gallery_then_checker_rejects_it():
    fragment = _blurred_fragment()
    fragment["gallery"] = []

    with pytest.raises(AssertionError):
        _check_blurred(fragment)


def test_given_blurred_response_with_a_full_size_then_checker_rejects_it():
    fragment = _blurred_fragment()
    fragment["display_photo"]["urls"]["full"] = fragment["display_photo"]["urls"]["card"]

    with pytest.raises(AssertionError):
        _check_blurred(fragment)


def test_given_url_of_another_users_folder_then_checker_rejects_it():
    fragment = _blurred_fragment()
    other = support.owner_folder("someone-else")
    url = fragment["display_photo"]["urls"]["thumb"]
    fragment["display_photo"]["urls"]["thumb"] = url.replace(support.owner_folder(OWNER), other)

    with pytest.raises(AssertionError):
        _check_blurred(fragment)


def test_given_url_with_a_custom_policy_then_signature_check_rejects_it():
    with pytest.raises(AssertionError):
        support.assert_signed_for_one_path("https://cdn.test/a/blur_card.webp?Policy=x&Signature=s&Key-Pair-Id=k&Expires=1")


def test_given_unsigned_url_then_signature_check_rejects_it():
    with pytest.raises(AssertionError):
        support.assert_signed_for_one_path("https://cdn.test/a/blur_card.webp")


@pytest.mark.parametrize("leak", ["ProfileImages/", "Incoming/", "Selfie/", "clear_"])
def test_given_a_raw_or_clear_marker_in_a_response_then_scan_rejects_it(leak):
    with pytest.raises(AssertionError):
        support.assert_no_clear_material('{"x": "%sabc"}' % leak)


def test_given_blur_url_then_edit_changes_only_the_file_name_prefix():
    url = "https://cdn.test/h/MainProfilePic/p/blur_card.webp?Expires=1&Signature=s&Key-Pair-Id=k"

    assert support.edited_to_clear(url) == url.replace("blur_card", "clear_card")
    assert support.without_signature(url) == "https://cdn.test/h/MainProfilePic/p/blur_card.webp"


def test_given_nested_json_then_collect_urls_finds_every_url():
    body = {"a": {"urls": {"thumb": "https://x/1"}}, "gallery": [{"urls": {"card": "https://x/2"}}], "n": 3}

    assert sorted(support.collect_urls(body)) == ["https://x/1", "https://x/2"]
