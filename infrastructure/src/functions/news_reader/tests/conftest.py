"""pytest configuration for the news_reader function tests.

Puts the function directory on sys.path so the handler's sibling imports
(`news_feed`, `news_cache`) resolve from the source tree.
"""

import os
import sys

_function_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if _function_dir not in sys.path:
    sys.path.insert(0, _function_dir)
