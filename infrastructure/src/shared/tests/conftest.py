"""Puts src/shared on sys.path so the tests import `safe_fetch` as the functions do."""

import os
import sys

_shared_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if _shared_dir not in sys.path:
    sys.path.insert(0, _shared_dir)
