"""pytest configuration for the news_ingest function tests.

Puts the function directory (and src/shared, for `safe_fetch`) on sys.path so the
handler's sibling imports resolve from the source tree.
"""

import os
import sys
from pathlib import Path

import pytest

_function_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if _function_dir not in sys.path:
    sys.path.insert(0, _function_dir)

# safe_fetch is shared with the reels ingest and lives in src/shared.
_shared_dir = os.path.normpath(os.path.join(_function_dir, "..", "..", "shared"))
if _shared_dir not in sys.path:
    sys.path.insert(0, _shared_dir)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixture_bytes():
    def load(name: str) -> bytes:
        return (FIXTURES / name).read_bytes()

    return load
