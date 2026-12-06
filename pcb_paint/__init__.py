"""PCB 艺术画批量插件（可编辑色号库）。"""

from __future__ import annotations

from .palette import (
    CARD_PALETTES,
    FIELDS,
    FIELD_LABELS,
    DEFAULT_LIBRARY,
    PaletteLibrary,
    PcbPalette,
)
from .worker import BatchResult, render_outputs, run_batch, run_one

__version__ = "0.1.0"

__all__ = [
    "CARD_PALETTES",
    "DEFAULT_LIBRARY",
    "FIELDS",
    "FIELD_LABELS",
    "PaletteLibrary",
    "PcbPalette",
    "BatchResult",
    "render_outputs",
    "run_batch",
    "run_one",
]
