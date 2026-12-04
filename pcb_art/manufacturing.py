"""几何与可制造性测量（V1.1 §7 / Gate D 的数值来源）。

为什么不靠 DRC
--------------
EasyEDA 的 DRC 按"不同网络之间"判定，而艺术图的填充 `net` 全为空，
netless 填充互相之间根本不检查。实测：两个 5×5mm 铜填充相隔 0.02mm
（JLCPCB 要求 ≥0.127mm），`check(true,false,true)` 仍返回空数组。
所以可制造性必须自己量。

测什么
------
* **局部线宽**：距离变换的中轴，中轴点上 `2×到背景距离` 就是该处线宽。
* **局部间隙**：背景的中轴，`2×到铜距离` 就是该处间隙。
* **窄面积占比**：用半径 `min_width/2` 的圆盘做形态学开运算，
  被啃掉的面积 = 宽度不足 min_width 的面积。**这是能给板厂看的数字。**
* **板边到铜距离**：shapely 算铜并集到板框边界的最近距离。

按面积算而不是按中轴采样算，是因为中轴采样会把"一根发丝"放大成
和"一整片色块"一样的权重；实际制造关心的是"多少面积会做坏"。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as ndi

__all__ = [
    "LayerMeasurement",
    "narrow_area",
    "rasterize_polys",
    "measure_mask",
    "measure_svg",
    "min_edge_clearance_mm",
    "luminance_assets",
]

ALGORITHM_VERSION = "manufacturing-1.1.0"

#: 栅格化分辨率（px/mm）。40 ≈ 1016dpi，0.127mm 有 5 个像素，够量。
DEFAULT_PX_PER_MM = 40.0


@dataclass
class LayerMeasurement:
    """一层的测量结果。字段按 V1.1 §7.2.1 要求，分子分母都要写出来。"""

    layer: str
    unit: str = "mm"
    px_per_mm: float = DEFAULT_PX_PER_MM
    algorithm: str = ALGORITHM_VERSION
    coverage_pct: float = 0.0
    min_width_mm: float | None = None
    p5_width_mm: float | None = None
    median_width_mm: float | None = None
    min_gap_mm: float | None = None
    p5_gap_mm: float | None = None
    #: 窄于阈值的面积（px）与总面积（px）——分母必须一起给出
    narrow_area_px: int = 0
    total_area_px: int = 0
    narrow_area_ratio: float = 0.0
    threshold_mm: float = 0.127
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["narrow_area_ratio_pct"] = round(self.narrow_area_ratio * 100, 3)
        return d


def rasterize_polys(
    polys: list[list[tuple[float, float]]],
    board_w: float,
    board_h: float,
    px_per_mm: float = DEFAULT_PX_PER_MM,
) -> np.ndarray:
    """把多边形列表栅格化成布尔蒙版。

    **不翻 Y**：SVG 的 y 已经是"自上而下"，与图片数组同向。
    （写进 EasyEDA 时才翻，因为 EDA 的 y 向上。）
    """
    w = max(1, int(round(board_w * px_per_mm)))
    h = max(1, int(round(board_h * px_per_mm)))
    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)
    for poly in polys:
        pts = [(x * px_per_mm, y * px_per_mm) for x, y in poly]
        if len(pts) >= 3:
            draw.polygon(pts, fill=255)
    return np.asarray(img) > 0


def _disk(radius_px: int) -> np.ndarray:
    r = max(1, int(radius_px))
    y, x = np.ogrid[-r:r + 1, -r:r + 1]
    return (x * x + y * y) <= r * r


def _medial_widths(mask: np.ndarray, px_per_mm: float) -> np.ndarray:
    from skimage.morphology import medial_axis

    if not mask.any():
        return np.array([])
    skel, dist = medial_axis(mask, return_distance=True)
    return 2.0 * dist[skel] / px_per_mm


def _gap_widths(mask: np.ndarray, px_per_mm: float) -> np.ndarray:
    from skimage.morphology import medial_axis

    if not mask.any():
        return np.array([])
    skel_bg, dist_bg = medial_axis(~mask, return_distance=True)
    widths = 2.0 * dist_bg[skel_bg] / px_per_mm
    # 只看"夹在铜之间"的缝；板面大片留白的距离不是间隙
    return widths[widths < 5.0]


def narrow_area(mask: np.ndarray, px_per_mm: float, min_width_mm: float) -> tuple[int, int]:
    """返回 (窄面积 px, 总面积 px)。

    开运算把"放得下半径 min_width/2 圆盘"的部分保留下来；被啃掉的就是
    宽度不足 min_width 的部分。半径至少 1 px。
    """
    from skimage.morphology import opening

    total = int(mask.sum())
    if not total:
        return 0, 0
    r = max(1, int(round(min_width_mm / 2.0 * px_per_mm)))
    opened = opening(mask, _disk(r))
    return int((mask & ~opened).sum()), total


def measure_mask(
    mask: np.ndarray,
    *,
    layer: str,
    px_per_mm: float = DEFAULT_PX_PER_MM,
    min_width_mm: float = 0.127,
) -> LayerMeasurement:
    if not mask.any():
        return LayerMeasurement(layer=layer, px_per_mm=px_per_mm, threshold_mm=min_width_mm,
                                notes=["空层"])
    w = _medial_widths(mask, px_per_mm)
    g = _gap_widths(mask, px_per_mm)
    narrow_px, total_px = narrow_area(mask, px_per_mm, min_width_mm)
    m = LayerMeasurement(
        layer=layer,
        px_per_mm=px_per_mm,
        coverage_pct=round(float(mask.mean()) * 100, 3),
        min_width_mm=round(float(w.min()), 4) if w.size else None,
        p5_width_mm=round(float(np.percentile(w, 5)), 4) if w.size else None,
        median_width_mm=round(float(np.median(w)), 4) if w.size else None,
        min_gap_mm=round(float(g.min()), 4) if g.size else None,
        p5_gap_mm=round(float(np.percentile(g, 5)), 4) if g.size else None,
        narrow_area_px=narrow_px,
        total_area_px=total_px,
        narrow_area_ratio=round(narrow_px / total_px, 6) if total_px else 0.0,
        threshold_mm=min_width_mm,
    )
    return m


def measure_svg(
    path: Path,
    *,
    px_per_mm: float = DEFAULT_PX_PER_MM,
    min_width_mm: float = 0.127,
) -> LayerMeasurement:
    from .svg_layers import parse_svg_paths

    polys, (bw, bh) = parse_svg_paths(Path(path).read_text(encoding="utf-8"))
    mask = rasterize_polys(polys, bw, bh, px_per_mm)
    return measure_mask(mask, layer=Path(path).stem, px_per_mm=px_per_mm,
                        min_width_mm=min_width_mm)


def min_edge_clearance_mm(
    polys: list[list[tuple[float, float]]],
    board_w: float,
    board_h: float,
) -> float:
    """铜几何到板框边界的最近距离（mm）。

    0 表示有铜贴到板边；负数不可能（这里用边界环而不是矩形面）。
    """
    from shapely.geometry import LineString, MultiPolygon, Polygon
    from shapely.ops import unary_union

    if not polys:
        return float("inf")
    shapes = []
    for pts in polys:
        if len(pts) < 3:
            continue
        p = Polygon(pts)
        if not p.is_valid:
            p = p.buffer(0)
        if not p.is_empty:
            shapes.append(p)
    if not shapes:
        return float("inf")
    copper = unary_union(shapes)
    edge = LineString([
        (0.0, 0.0), (board_w, 0.0), (board_w, board_h),
        (0.0, board_h), (0.0, 0.0),
    ])
    return float(copper.distance(edge))


def luminance_assets(image: Path, width_px: int, height_px: int) -> dict:
    """给 Gate A 用的辅助信息（当前只需要尺寸与哈希一致性的入口）。"""
    from .hashing import sha256_file

    return {
        "path": str(image),
        "sha256": sha256_file(image),
        "width_px": width_px,
        "height_px": height_px,
    }


def dump(measurements: list[LayerMeasurement], dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "algorithm": ALGORITHM_VERSION,
        "layers": [m.as_dict() for m in measurements],
    }
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return dest
