"""基线方案：全局形态学膨胀（当前 pipeline 用的就是这套）。

用途：给其它方案当对照组——它的问题正是"加粗会吃掉缝隙"，别的方案必须
在指标上明显优于它才算赢。

    apply(mask, px_per_mm, target_min_mm) -> mask

* ``target_min_mm`` 在这里被解释为"要把细于此宽度的地方抬上来"，
  但简单膨胀没有这个能力，所以直接用 0.1mm 的固定增量（与 pipeline 一致）。
"""

from __future__ import annotations

import cv2
import numpy as np


def _kernel(size: int) -> np.ndarray:
    size = max(3, size if size % 2 else size + 1)
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def apply(mask: np.ndarray, px_per_mm: float, target_min_mm: float) -> np.ndarray:
    if not mask.any():
        return mask
    diameter = int(round(0.1 * px_per_mm))  # 与 pipeline 的 line_gain_mm=0.1 对齐
    return cv2.dilate(mask.astype(np.uint8), _kernel(diameter + 1)) != 0
