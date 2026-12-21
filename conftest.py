"""Make the plugin package importable from the repository root.

AstrBot loads plugins by directory path, so the repository itself is the
package only when its parent directory is on ``sys.path``. The checkout is
expected to be named ``astrbot_plugin_opencode_go_dashboard``; this file only
injects the parent path so ``import astrbot_plugin_opencode_go_dashboard`` works
from any working directory.
"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent
if str(_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(_ROOT.parent))
