"""Adds the layer root to sys.path so `import knotify_image` resolves from source."""

import os
import sys

_layer_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _layer_root not in sys.path:
    sys.path.insert(0, _layer_root)
