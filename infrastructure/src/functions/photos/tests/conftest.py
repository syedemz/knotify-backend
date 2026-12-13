"""pytest configuration for the knotify-photos function tests.

Puts the shared layer sources and the function directory on sys.path so the
handler's imports (`knotify_db`, `knotify_image`, `photo_storage`, ...) resolve
from the source tree without packaging.
"""

import os
import sys

_function_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
_src_root = os.path.normpath(os.path.join(_function_dir, "..", ".."))

for _path in (
    os.path.join(_src_root, "layers", "db"),
    os.path.join(_src_root, "layers", "image"),
    _function_dir,
):
    if _path not in sys.path:
        sys.path.insert(0, _path)
