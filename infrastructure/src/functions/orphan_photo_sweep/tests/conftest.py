"""Puts the function directory, src/shared and the db layer on sys.path, like the Lambda zip layout."""

import os
import sys

_function_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
_shared_dir = os.path.normpath(os.path.join(_function_dir, "..", "..", "shared"))
_layers = os.path.normpath(os.path.join(_function_dir, "..", "..", "layers"))
for _path in (_function_dir, _shared_dir, os.path.join(_layers, "db"), os.path.join(_layers, "observability")):
    if _path not in sys.path:
        sys.path.insert(0, _path)
