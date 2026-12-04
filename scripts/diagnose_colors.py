"""诊断：AI 出图的实际用色 vs 调色板，看量化把哪些颜色判给了谁。

    python scripts/diagnose_colors.py projects/project_002/final/approved.png
"""

import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pcb_art.config import load_config
from pcb_art.pipeline import _hex_to_rgb


def srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    arr = np.clip(rgb.astype(np.float32) / 255.0, 0, 1).reshape(-1, 1, 3)
    lab = cv2.cvtColor(arr, cv2.COLOR_RGB2LAB).reshape(-1, 3)
    return lab


def main() -> int:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("projects/project_002/final/approved.png")
    cfg = load_config()
    palette = cfg.palette.as_dict()

    img = Image.open(src).convert("RGB")
    rgb = np.asarray(img, dtype=np.uint8)
    h, w = rgb.shape[:2]
    print(f"图: {src}  {w}x{h}")

    # 1) 量化到 16 色看主导色
    small = cv2.resize(rgb, (w // 2, h // 2), interpolation=cv2.INTER_NEAREST)
    data = small.reshape(-1, 3).astype(np.float32)
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    _, labels, centers = cv2.kmeans(data, 12, None, criteria, 3, cv2.KMEANS_PP_CENTERS)
    counts = np.bincount(labels.ravel(), minlength=12)
    order = np.argsort(-counts)
    total = counts.sum()
    print("\n实际主导色（k-means 12 色，按占比）:")
    names = list(palette)
    pal_lab = {k: srgb_to_lab(np.array([_hex_to_rgb(v)], dtype=np.uint8))[0] for k, v in palette.items()}
    for idx in order:
        c = centers[idx]
        share = counts[idx] / total
        if share < 0.004:
            continue
        lab = srgb_to_lab(np.array([c], dtype=np.uint8))[0]
        dists = {k: float(np.linalg.norm(lab - v)) for k, v in pal_lab.items()}
        best = min(dists, key=dists.get)
        print(f"  #{int(c[0]):02X}{int(c[1]):02X}{int(c[2]):02X}  {share*100:5.1f}%  "
              f"-> {best:<12} (ΔE {dists[best]:5.1f} | 次近 {sorted(dists.values())[1]:5.1f})")

    # 2) 看调色板本身在图中占多少（距离阈值 30）
    print("\n调色板贴合度（ΔE<30 的像素占比）:")
    flat = rgb.reshape(-1, 3)
    lab_all = srgb_to_lab(flat)
    for k, v in palette.items():
        d = np.linalg.norm(lab_all - pal_lab[k], axis=1)
        print(f"  {k:<12} {v}  命中 {(d < 30).mean()*100:5.1f}%   最近距离中位数 {np.median(d):5.1f}")

    # 3) 头发高光带那个位置的取样
    print("\n中心竖线取样（x=50%，每 5% 高度一个点）:")
    for frac in np.arange(0.05, 0.55, 0.05):
        y = int(h * frac)
        x = w // 2
        c = rgb[y, x]
        lab = srgb_to_lab(c.reshape(1, 3))[0]
        dists = {k: float(np.linalg.norm(lab - vv)) for k, vv in pal_lab.items()}
        best = min(dists, key=dists.get)
        print(f"  y={frac*100:4.0f}%  #{c[0]:02X}{c[1]:02X}{c[2]:02X}  -> {best}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
