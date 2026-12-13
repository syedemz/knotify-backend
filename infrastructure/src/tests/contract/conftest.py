"""Adds the shared layer sources to sys.path for the photo privacy contract test."""

import os
import sys

_src_root = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
for _p in (os.path.join(_src_root, "layers", "db"), os.path.join(_src_root, "layers", "observability")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
