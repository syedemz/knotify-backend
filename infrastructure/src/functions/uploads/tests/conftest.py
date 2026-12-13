"""
pytest configuration for the knotify-uploads function unit tests.

Adds the shared Lambda layer source directories to sys.path so that
`import knotify_db` and `import knotify_obs` resolve from the source tree
without requiring the layers to be packaged into zips first.
"""

import os
import sys

# Functions live at: infrastructure/src/functions/uploads/tests/  (this file)
# Layers live at:    infrastructure/src/layers/{db,observability}/
# Path traversal: tests/ -> uploads/ -> functions/ -> src/
_src_root = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")
)

_function_dir = os.path.normpath(os.path.join(_src_root, "functions", "uploads"))

_layer_paths = [
    _function_dir,
    os.path.join(_src_root, "shared"),
    os.path.join(_src_root, "layers", "db"),
    os.path.join(_src_root, "layers", "observability"),
]

for _p in _layer_paths:
    if _p not in sys.path:
        sys.path.insert(0, _p)
