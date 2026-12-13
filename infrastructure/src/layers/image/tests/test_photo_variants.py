"""Unit tests for knotify_image.photo_variants (story 16.F2.2)."""

from __future__ import annotations

import io
import random
import struct

import pytest
from PIL import Image, ImageChops, ImageCms, ImageDraw, ImageFilter, ImageStat

from knotify_image import photo_variants
from knotify_image.photo_variants import InvalidImage, make_variants

EXIF_ORIENTATION = 0x0112
EXIF_GPS_IFD = 0x8825
FORBIDDEN_CHUNKS = {b"EXIF", b"XMP ", b"ICCP"}
BUDGET_BYTES = {
    "clear_thumb": 25 * 1024,
    "blur_thumb": 25 * 1024,
    "clear_card": 120 * 1024,
    "blur_card": 120 * 1024,
    "clear_full": 300 * 1024,
}
EXPECTED_LONGEST_SIDE = {
    "clear_thumb": 200,
    "blur_thumb": 200,
    "clear_card": 800,
    "blur_card": 800,
    "clear_full": 1440,
}


def make_sample_photo(width: int, height: int, seed: int) -> Image.Image:
    """Deterministic photo-like image: smooth colour field, soft shapes, light grain."""
    rng = random.Random(seed)
    base = Image.linear_gradient("L").resize((width, height))
    photo = Image.merge(
        "RGB",
        [base.point(lambda v, k=k: (v * k) // 255 + 40) for k in (200, 160, 120)],
    )
    draw = ImageDraw.Draw(photo)
    for _ in range(25):
        x, y = rng.randrange(width), rng.randrange(height)
        r = rng.randrange(max(width, height) // 20, max(width, height) // 5)
        colour = tuple(rng.randrange(256) for _ in range(3))
        draw.ellipse((x - r, y - r, x + r, y + r), fill=colour)
    photo = photo.filter(ImageFilter.GaussianBlur(max(width, height) / 150))
    grain = Image.frombytes("L", (width, height), rng.randbytes(width * height))
    grain = grain.point(lambda v: 118 + v // 12).convert("RGB")
    return Image.blend(photo, grain, 0.04)


def to_jpeg(image: Image.Image, **save_args) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=92, **save_args)
    return buffer.getvalue()


def webp_chunk_names(data: bytes) -> set[bytes]:
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    names, offset = set(), 12
    while offset < len(data):
        names.add(data[offset : offset + 4])
        (size,) = struct.unpack("<I", data[offset + 4 : offset + 8])
        offset += 8 + size + (size % 2)
    return names


@pytest.fixture(scope="module")
def landscape_jpeg() -> bytes:
    return to_jpeg(make_sample_photo(4000, 3000, seed=1))


@pytest.fixture(scope="module")
def portrait_jpeg() -> bytes:
    return to_jpeg(make_sample_photo(3000, 4000, seed=2))


@pytest.fixture(scope="module")
def landscape_variants(landscape_jpeg) -> dict[str, bytes]:
    return make_variants(landscape_jpeg)


def longest_side(webp: bytes) -> int:
    return max(Image.open(io.BytesIO(webp)).size)


def test_given_a_photo_when_variants_made_then_exactly_five_named_webp_files(
    landscape_variants,
):
    assert set(landscape_variants) == set(EXPECTED_LONGEST_SIDE)
    for data in landscape_variants.values():
        assert Image.open(io.BytesIO(data)).format == "WEBP"


@pytest.mark.parametrize("name", sorted(EXPECTED_LONGEST_SIDE))
def test_given_a_large_photo_when_variants_made_then_longest_side_matches_spec(
    landscape_variants, name
):
    assert longest_side(landscape_variants[name]) == EXPECTED_LONGEST_SIDE[name]


def test_given_a_portrait_photo_when_variants_made_then_aspect_ratio_is_kept(
    portrait_jpeg,
):
    variants = make_variants(portrait_jpeg)
    width, height = Image.open(io.BytesIO(variants["clear_card"])).size
    assert height == 800
    assert width == 600


def test_given_a_small_photo_when_variants_made_then_it_is_never_enlarged():
    variants = make_variants(to_jpeg(make_sample_photo(150, 100, seed=3)))
    for name, data in variants.items():
        assert Image.open(io.BytesIO(data)).size == (150, 100), name


@pytest.mark.parametrize("seed", [1, 4, 5])
def test_given_sample_photos_when_variants_made_then_every_file_is_within_budget(
    seed,
):
    variants = make_variants(to_jpeg(make_sample_photo(4000, 3000, seed=seed)))
    for name, data in variants.items():
        assert len(data) <= BUDGET_BYTES[name], f"{name} is {len(data)} bytes"


def test_given_a_grainy_photo_that_exceeds_budget_at_quality_80_when_variants_made_then_quality_drops_to_fit():
    width, height = 1600, 1200
    grain = Image.frombytes(
        "RGB", (width, height), random.Random(11).randbytes(width * height * 3)
    )
    grainy = Image.blend(make_sample_photo(width, height, seed=11), grain, 0.2)
    at_quality_80 = io.BytesIO()
    grainy.resize((1440, 1080)).save(at_quality_80, format="WEBP", quality=80)
    assert at_quality_80.tell() > BUDGET_BYTES["clear_full"], "fixture must need step-down"

    variants = make_variants(to_jpeg(grainy))

    for name, data in variants.items():
        assert len(data) <= BUDGET_BYTES[name], f"{name} is {len(data)} bytes"


def test_given_an_over_budget_file_when_encoding_then_quality_steps_down_but_not_below_60(
    monkeypatch,
):
    qualities = []
    real_save = Image.Image.save

    def spy_save(self, fp, format=None, **params):
        qualities.append(params["quality"])
        return real_save(self, fp, format=format, **params)

    monkeypatch.setattr(Image.Image, "save", spy_save)
    image = make_sample_photo(400, 400, seed=7)

    result = photo_variants._encode_within_budget(image, budget_bytes=1)

    assert qualities == [80, 75, 70, 65, 60]
    assert len(result) > 1


def test_given_a_file_within_budget_when_encoding_then_quality_stays_at_80(monkeypatch):
    qualities = []
    real_save = Image.Image.save

    def spy_save(self, fp, format=None, **params):
        qualities.append(params["quality"])
        return real_save(self, fp, format=format, **params)

    monkeypatch.setattr(Image.Image, "save", spy_save)

    photo_variants._encode_within_budget(Image.new("RGB", (50, 50), "grey"), 10**6)

    assert qualities == [80]


def test_given_a_blurred_variant_then_it_carries_no_more_detail_than_a_24px_shrink(
    landscape_jpeg,
):
    variants = make_variants(landscape_jpeg)
    blurred = Image.open(io.BytesIO(variants["blur_card"])).convert("L")
    clear = Image.open(io.BytesIO(variants["clear_card"])).convert("L")

    # A 24 px source cannot hold fine detail: after shrinking the blurred file
    # back to 24 px and enlarging it again, almost nothing changes. The clear
    # file loses far more under the same round trip.
    def roundtrip_error(image: Image.Image) -> float:
        tiny = image.resize((24, 18), Image.Resampling.BOX)
        back = tiny.resize(image.size, Image.Resampling.BICUBIC)
        return ImageStat.Stat(ImageChops.difference(image, back)).mean[0]

    assert roundtrip_error(blurred) < 3
    assert roundtrip_error(clear) > 3 * roundtrip_error(blurred)


def test_given_a_text_like_sharp_photo_then_blur_cannot_reveal_edges():
    sharp = Image.new("RGB", (1000, 1000), "white")
    ImageDraw.Draw(sharp).rectangle((480, 0, 520, 1000), fill="black")

    blurred = Image.open(
        io.BytesIO(make_variants(to_jpeg(sharp))["blur_card"])
    ).convert("L")

    steepest = max(
        abs(blurred.getpixel((x + 1, 400)) - blurred.getpixel((x, 400)))
        for x in range(blurred.width - 1)
    )
    assert steepest < 12


def test_given_exif_orientation_when_variants_made_then_orientation_is_applied():
    exif = Image.Exif()
    exif[EXIF_ORIENTATION] = 6  # rotate 90 degrees clockwise to display
    source = to_jpeg(make_sample_photo(600, 400, seed=8), exif=exif)

    variants = make_variants(source)

    assert Image.open(io.BytesIO(variants["clear_card"])).size == (400, 600)


def test_given_a_jpeg_with_gps_exif_icc_and_xmp_when_variants_made_then_no_metadata_in_any_output():
    exif = Image.Exif()
    exif[EXIF_ORIENTATION] = 3
    exif[0x010F] = "SecretCameraMaker"
    gps = exif.get_ifd(EXIF_GPS_IFD)
    gps[1], gps[2] = "N", (34.0, 5.0, 12.0)
    gps[3], gps[4] = "E", (74.0, 47.0, 36.0)
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    source = to_jpeg(
        make_sample_photo(900, 700, seed=9),
        exif=exif,
        icc_profile=icc,
        xmp=b"<x:xmpmeta>SecretXmpMarker</x:xmpmeta>",
    )
    reread = Image.open(io.BytesIO(source))
    assert reread.getexif().get_ifd(EXIF_GPS_IFD), "fixture must contain GPS data"

    variants = make_variants(source)

    for name, data in variants.items():
        image = Image.open(io.BytesIO(data))
        assert not (webp_chunk_names(data) & FORBIDDEN_CHUNKS), name
        assert len(image.getexif()) == 0, name
        assert not {"exif", "icc_profile", "xmp"} & set(image.info), name
        assert b"SecretCameraMaker" not in data, name
        assert b"SecretXmpMarker" not in data, name


def test_given_a_png_with_transparency_when_variants_made_then_it_is_flattened_to_white():
    transparent = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
    buffer = io.BytesIO()
    transparent.save(buffer, format="PNG")

    variants = make_variants(buffer.getvalue())

    pixel = Image.open(io.BytesIO(variants["clear_thumb"])).convert("RGB").getpixel((5, 5))
    assert min(pixel) > 240


def test_given_bytes_that_are_not_an_image_when_variants_made_then_invalid_image():
    with pytest.raises(InvalidImage):
        make_variants(b"this is not a picture")


def test_given_empty_bytes_when_variants_made_then_invalid_image():
    with pytest.raises(InvalidImage):
        make_variants(b"")


def test_given_an_unsupported_image_format_when_variants_made_then_invalid_image():
    buffer = io.BytesIO()
    Image.new("RGB", (20, 20)).save(buffer, format="GIF")

    with pytest.raises(InvalidImage, match="unsupported format"):
        make_variants(buffer.getvalue())


def test_given_a_truncated_jpeg_when_variants_made_then_invalid_image(landscape_jpeg):
    with pytest.raises(InvalidImage, match="truncated"):
        make_variants(landscape_jpeg[: len(landscape_jpeg) // 2])


def test_given_a_truncated_png_when_variants_made_then_invalid_image():
    buffer = io.BytesIO()
    make_sample_photo(800, 800, seed=10).save(buffer, format="PNG")
    data = buffer.getvalue()

    with pytest.raises(InvalidImage):
        make_variants(data[: len(data) // 2])


def test_given_more_than_40_megapixels_when_variants_made_then_rejected_before_decode(
    monkeypatch,
):
    buffer = io.BytesIO()
    Image.new("L", (7000, 6000)).save(buffer, format="PNG")  # 42 MP, tiny file

    def decoding_must_not_happen(self, *args, **kwargs):
        raise AssertionError("pixel data was decoded")

    monkeypatch.setattr("PIL.ImageFile.ImageFile.load", decoding_must_not_happen)

    with pytest.raises(InvalidImage, match="exceeds"):
        make_variants(buffer.getvalue())


def test_given_exactly_40_megapixels_when_variants_made_then_accepted():
    buffer = io.BytesIO()
    Image.new("L", (8000, 5000)).save(buffer, format="PNG")

    assert set(make_variants(buffer.getvalue())) == set(EXPECTED_LONGEST_SIDE)
