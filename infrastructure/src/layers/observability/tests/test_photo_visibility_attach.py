"""attach_display_photos (story 16.F2.7): the list-surface helper over the resolver."""

from __future__ import annotations

from unittest.mock import patch

from knotify_obs import photo_visibility as pv

_A = "aaaaaaaa-0000-4000-8000-00000000000a"
_B = "bbbbbbbb-0000-4000-8000-00000000000b"


def test_every_row_gets_its_own_display_photo_and_never_a_gallery():
    rows = [{"user_id": _A}, {"user_id": _B}]
    resolved = {
        _A: {"display_photo": {"kind": "avatar", "avatar_key": "male1"}, "gallery": [{"x": 1}]},
        _B: {"display_photo": {"kind": "default"}},
    }
    with patch.object(pv, "resolve_display_photos", return_value=resolved) as resolve:
        pv.attach_display_photos(object(), rows, "viewer", pv.Tier.PUBLIC)

    assert resolve.call_count == 1
    assert resolve.call_args.args[1] == [_A, _B]
    assert rows[0]["display_photo"] == {"kind": "avatar", "avatar_key": "male1"}
    assert rows[1]["display_photo"] == {"kind": "default"}
    assert all("gallery" not in row for row in rows)


def test_row_missing_from_result_gets_default_and_custom_key_is_used():
    rows = [{"actor_user_id": _A}]
    with patch.object(pv, "resolve_display_photos", return_value={}):
        pv.attach_display_photos(
            object(), rows, "viewer", pv.Tier.FRIEND,
            id_key="actor_user_id", out_key="actor_display_photo",
        )
    assert rows[0]["actor_display_photo"] == {"kind": "default"}


def test_no_rows_means_no_query():
    with patch.object(pv, "resolve_display_photos") as resolve:
        pv.attach_display_photos(object(), [], "viewer", pv.Tier.PUBLIC)
    resolve.assert_not_called()
