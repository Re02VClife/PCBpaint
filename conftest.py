"""pytest 引导：把仓库根加入 sys.path（本工程不强制 ``pip install -e``）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
