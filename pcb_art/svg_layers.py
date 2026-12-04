"""分层 SVG 的解析与坐标换算（单一事实来源）。

原来这套逻辑只长在 `scripts/svg_to_eda.py` 里，`pcb-art to-eda` 又要用一遍，
于是抽成模块。**坐标换算的全部坑都在这里**，改之前先看注释。

SVG 的形状
----------
`pcb_art/vectorizer.py` 产出的是**一个 `<path>`**，`d` 里用空格串起几十上百个
`M x y L x y … Z` 子路径，坐标单位 mm，`viewBox="0 0 board_w board_h"`。

两个必须记住的约束
------------------
1. **Y 轴方向相反**：SVG 向下、EasyEDA 向上，所以 ``y_eda = board_h - y_svg``。
   不翻转图案会上下颠倒，而且在对称图形上完全看不出来。
2. **单位是 mil 不是 mm**：EasyEDA 的 `createPolygon` 吃 mil。混了会整张图缩到
   1/39.37，图形确实画出来了，只是小得看不见。
3. **`L` 模式必须显式闭合**：首点不在末尾重复一次，`createPolygon` 照常返回对象，
   但 `pcb_PrimitiveFill.create` 会抛「无法创建填充图元」。错误只在 fill 阶段
   暴露，极易误判成坐标或尺寸问题。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .eda_bridge import LAYER_TOP_COPPER, LAYER_TOP_SILK, MIL_PER_MM

__all__ = [
    "LAYER_TARGETS",
    "LayerGeometry",
    "area_mm2",
    "load_layer_svg",
    "parse_svg_paths",
    "to_polygon",
]

#: 视觉层名 → 要落到的 EasyEDA 层号（可以多个）。
#:
#: 金色的语义是「**顶层铜 + 顶层阻焊开窗**」：铜在层 1，开窗在层 5。只画铜不画
#: 开窗，板子上就是一块被阻焊盖住的普通铜，不会露金。反之只画开窗不画铜，
#: 那里会是一个露出基板/铜箔的洞。两者必须成对出现。
LAYER_TARGETS: dict[str, tuple[int, ...]] = {
    "white_silkscreen": (LAYER_TOP_SILK,),
    "purple_top_art": (LAYER_TOP_COPPER,),
    "gold_exposed_copper": (LAYER_TOP_COPPER, 5),
}

_VIEWBOX_RE = re.compile(
    r'viewBox="\s*([\d.\-]+)\s+([\d.\-]+)\s+([\d.\-]+)\s+([\d.\-]+)\s*"'
)
_PATH_RE = re.compile(r'<path[^>]*\bd="([^"]+)"')


def parse_svg_paths(svg_text: str) -> tuple[list[list[tuple[float, float]]], tuple[float, float]]:
    """从 SVG 里提出所有闭合子路径，以及 viewBox 尺寸。"""
    m = _VIEWBOX_RE.search(svg_text)
    if not m:
        raise ValueError("SVG 里没有 viewBox")
    board_w, board_h = float(m.group(3)), float(m.group(4))

    d = _PATH_RE.search(svg_text)
    if not d:
        raise ValueError("SVG 里没有 <path d=…>")
    body = d.group(1)

    polys: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    tokens = body.replace(",", " ").split()

    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in ("M", "m", "L", "l"):
            try:
                x = float(tokens[i + 1])
                y = float(tokens[i + 2])
            except (ValueError, IndexError):
                i += 1
                continue
            if tok in ("M", "m"):
                if len(current) >= 3:
                    polys.append(current)
                current = [(x, y)]
            else:
                current.append((x, y))
            i += 3
        elif tok in ("Z", "z"):
            if len(current) >= 3:
                polys.append(current)
            current = []
            i += 1
        else:
            # 裸数字：M 之后连续的点（SVG 允许 M 后面直接跟点，隐式 L）
            try:
                x = float(tokens[i])
                y = float(tokens[i + 1])
                current.append((x, y))
                i += 2
            except (ValueError, IndexError):
                i += 1
    if len(current) >= 3:
        polys.append(current)
    return polys, (board_w, board_h)


def area_mm2(points: list[tuple[float, float]]) -> float:
    """鞋带公式，用来过滤退化和极小的碎片。"""
    s = 0.0
    n = len(points)
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def to_polygon(points: list[tuple[float, float]], board_h: float) -> list:
    """点列 → `TPCB_PolygonSourceArray`（Y 翻转 + mm→mil + 显式闭合）。"""
    flipped = [
        (round(x * MIL_PER_MM, 2), round((board_h - y) * MIL_PER_MM, 2))
        for x, y in points
    ]
    x0, y0 = flipped[0]
    flat: list = [x0, y0, "L"]
    for x, y in flipped[1:]:
        flat += [x, y]
    if flipped[-1] != flipped[0]:
        flat += [x0, y0]
    return flat


def _dilate(points: list[tuple[float, float]], grow_mm: float) -> list[list[tuple[float, float]]]:
    """把多边形向外扩 ``grow_mm``（阻焊开窗补偿用）。

    shade 用 shapely；扩完可能变成多个多边形（细长条会被撑断），所以返回列表。
    """
    return _buffer(points, grow_mm)


def _shrink(points: list[tuple[float, float]], shrink_mm: float) -> list[list[tuple[float, float]]]:
    """把多边形向内缩 ``shrink_mm``（让铜离板框远一点用）。

    缩完可能碎成多块、也可能整块消失（比缩进量还细的feature），所以返回列表。
    """
    return _buffer(points, -shrink_mm)


def _buffer(points: list[tuple[float, float]], delta_mm: float) -> list[list[tuple[float, float]]]:
    from shapely.geometry import Polygon

    poly = Polygon(points)
    if not poly.is_valid:
        poly = poly.buffer(0)
    grown = poly.buffer(delta_mm, join_style=1, mitre_limit=2.0)
    if grown.is_empty:
        return []
    geoms = list(grown.geoms) if hasattr(grown, "geoms") else [grown]
    out: list[list[tuple[float, float]]] = []
    for g in geoms:
        if g.geom_type != "Polygon" or g.is_empty:
            continue
        out.append(list(g.exterior.coords)[:-1])
    return out


@dataclass
class LayerGeometry:
    """一层的可用几何。"""

    name: str
    board_w: float
    board_h: float
    polygons: list[list[tuple[float, float]]]
    dropped: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def count(self) -> int:
        return len(self.polygons)

    def source_arrays(
        self, *, grow_mm: float = 0.0, shrink_mm: float = 0.0
    ) -> list[list]:
        """转成 EasyEDA 的多边形源数组。

        ``grow_mm`` > 0 先外扩（阻焊开窗补偿）；``shrink_mm`` > 0 先内缩
        （让铜离板框远一点）。两个都给时先缩后扩。
        """
        out: list[list] = []
        for pts in self.polygons:
            pieces = [pts]
            if shrink_mm > 0:
                pieces = [p for piece in pieces for p in _shrink(piece, shrink_mm)]
            if grow_mm > 0:
                pieces = [p for piece in pieces for p in _dilate(piece, grow_mm)]
            for piece in pieces:
                if len(piece) >= 3:
                    out.append(to_polygon(piece, self.board_h))
        return out


def load_layer_svg(
    path: Path,
    *,
    name: str | None = None,
    min_area_mm2: float = 0.02,
    limit: int = 0,
) -> LayerGeometry:
    """读一个层 SVG，过滤掉退化碎片，返回几何。"""
    polys, (bw, bh) = parse_svg_paths(path.read_text(encoding="utf-8"))
    kept = [p for p in polys if area_mm2(p) >= min_area_mm2]
    dropped = len(polys) - len(kept)
    if limit:
        kept = kept[:limit]
    return LayerGeometry(
        name=name or path.stem,
        board_w=bw,
        board_h=bh,
        polygons=kept,
        dropped=dropped,
    )


def polygons_json(arrays: list[list]) -> str:
    """生成 JS 字面量。

    **必须用 json.dumps**：`repr()` 会把 `'L'` 写成单引号，JS 里非法，
    整批 `createPolygon` 静默返回 undefined，看上去就是"一个都没画上"。
    """
    return json.dumps(
        [[round(v, 4) if isinstance(v, (int, float)) else v for v in arr] for arr in arrays]
    )
