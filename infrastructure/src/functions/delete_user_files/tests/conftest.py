"""Puts the function directory and src/shared on sys.path, like the Lambda zip layout."""

import os
import sys

_function_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
_shared_dir = os.path.normpath(os.path.join(_function_dir, "..", "..", "shared"))
for _path in (_function_dir, _shared_dir):
    if _path not in sys.path:
        sys.path.insert(0, _path)
