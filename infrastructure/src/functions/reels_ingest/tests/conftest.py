"""pytest configuration for the reels_ingest tests.

Puts the function directory and src/shared (for `safe_fetch`) on sys.path so the
handler's sibling imports resolve from the source tree.
"""

import os
import sys

import pytest

_function_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
_shared_dir = os.path.normpath(os.path.join(_function_dir, "..", "..", "shared"))
for _path in (_function_dir, _shared_dir, os.path.dirname(os.path.abspath(__file__))):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import reel_fakes  # noqa: E402  (needs the paths set above)


@pytest.fixture
def fixture_bytes():
    return reel_fakes.fixture_bytes
