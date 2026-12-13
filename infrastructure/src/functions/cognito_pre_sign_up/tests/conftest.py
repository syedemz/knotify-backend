"""Puts the observability layer source on sys.path so `import knotify_obs` resolves."""

import os
import sys

_layer = os.path.normpath(
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "..", "..", "..", "layers", "observability",
    )
)
if _layer not in sys.path:
    sys.path.insert(0, _layer)
