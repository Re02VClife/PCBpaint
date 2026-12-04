"""蒙版 → SVG 填充路径。

职责边界：本模块只做"二维布尔蒙版 → 可被 EDA 解释的填充几何"，
不碰调色板、不碰分层语义、不写 manifest。分层由 ``layer_mapper`` 决定，
清理由 ``mask_processor`` 决定。

输出规范（与 ``docs/CONTRACT.md`` 的 B 节一致）
------------------------------------------------
* ``viewBox="0 0 {width_mm} {height_mm}"``，``width/height`` 带 ``mm`` 单位；
* 只有 ``<path>`` 填充，``fill-rule="evenodd"``，**不使用 stroke**、**不使用 transform**；
* 一个连通块 + 它的全部孔洞合成**同一个** ``<path>`` 的多个子路径；
* 坐标保留最多 4 位小数（去掉末尾 0），避免大蒙版把文件撑到几 MB。

坐标映射（重要，已实测确认）
------------------------------
OpenCV 的轮廓点是 ``(x=col, y=row)``，以**像素索引**为单位。图像 row 0
在最上方，而 SVG 的 y 轴也向下，**两者同向，因此不需要翻转**：
``x_mm = (col + 0.5) / px_per_mm``、``y_mm = (row + 0.5) / px_per_mm``
（``+0.5`` 把像素中心抬到像素角点，配合下面的半像素 buffer，几何才与
PNG 的像素格严格对齐；只做 ``col / px_per_mm`` 会整体偏半个像素）。

验证依据：在蒙版顶部画一个方块（``rows 2..12``），输出的 ``bbox_mm.y``
接近 ``2 / px_per_mm`` 而不是板高减它——若做过 y 翻转，顶部图形会跑到
画布底部。对应测试 ``test_bbox_top_edge_not_flipped``。

半像素边界修正（必做，否则面积系统性偏小）
------------------------------------------
``cv2.findContours`` 给出的是**像素中心**：矩形 ``rows 30..59, cols 40..99``
的轮廓是 ``(40,30)…(99,59)``，跨 59×29 px，而像素实际覆盖 60×30 格。
直接 ``col / px_per_mm`` 会让每个图形比蒙版小一圈（300dpi 下 0.085mm），
孔洞则大一圈——环状图形的环厚会凭空少 2px，细环直接被做没。

所以组装时对外轮廓做 ``buffer(+0.5px)``、对孔洞做 ``buffer(-0.5px)``
（shapely，``join_style="mitre"`` 保持直角、不圆角化、顶点数不膨胀）。
实测：60×30 px 矩形 → 6.0×3.0 mm、面积 18.0mm²，与像素覆盖 1800px²
完全一致；甜甜圈 80×80 减 20×20 → 净面积 60.0mm²。buffer 退化时
（空、MultiPolygon、invalid）静默退回未修正的点，输出仍然有效，
只是精度退回半像素级。

最后一道 :func:`_clamp_pieces` 把坐标压回 ``[0, width_mm] × [0, height_mm]``：
54mm @300dpi 的像素数是 ``round(54/25.4*300)=638``，而 ``638/11.811=54.0173mm``
——整数像素取整天然比板宽多 0.017mm，叠加 buffer 后会顶出 viewBox。
压边界把溢出控制在 0，避免 EDA 导入时被裁。``mask_to_polygons`` /
``mask_to_paths`` 没有画布尺寸参数，不做这一步（它们的坐标最多超 <1px）。

孔洞与 even-odd
---------------
``cv2.findContours(..., cv2.RETR_CCOMP, ...)`` 返回两级层级：外轮廓的
``parent == -1``，孔洞的 ``parent`` 指向它所属的外轮廓索引。把孔洞子路径
追加到同一个 ``<path>`` 的 ``d`` 里，再声明 ``fill-rule="evenodd"``：
even-odd 规则按"射线穿过的子路径条数"决定填充——外轮廓内部、孔洞外部
穿过 1 次（奇数）→ 填充；孔洞内部穿过 2 次（偶数）→ 不填充。因此
**不需要关心孔洞的绕向**（nonzero 规则才需要孔洞反向），挖孔自动正确。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from shapely.geometry import Polygon

from .errors import VectorizeError

__all__ = [
    "VectorizeResult",
    "mask_to_svg",
    "mask_to_polygons",
    "mask_to_paths",
    "svg_dimensions",
    "min_feature_mm",
]

#: 允许的填充色（只接受 #RRGGBB，避免把任意字符串拼进 XML）
_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

#: 简化后面积变化上限；超过就退回更小的 epsilon
_AREA_TOLERANCE = 0.05

#: 坐标保留的小数位
_DECIMALS = 4


# --------------------------------------------------------------------------
# 结果结构
# --------------------------------------------------------------------------


@dataclass
class VectorizeResult:
    """一次矢量化后的几何统计。数值单位除特别说明外都是 mm。"""

    path: Path
    contours: int          # 外轮廓数（= 连通块数，孔洞不计）
    holes: int             # 孔洞数
    vertices: int          # 所有子路径的顶点总数（含孔洞）
    min_feature_mm: float  # 蒙版最窄特征宽度（距离变换近似，偏保守）
    area_mm2: float        # 路径净面积（外轮廓面积 - 孔洞面积）
    bbox_mm: tuple[float, float, float, float]  # x, y, w, h（左上原点）
    self_intersections: int  # 简化过程中检出并已回退的自交次数
    invalid_parts: int       # 最终输出里仍被 shapely 判为无效的部件数


@dataclass
class _Piece:
    """一个连通块：外轮廓 + 它的孔洞，点列均为 mm。"""

    outer: list[tuple[float, float]]
    holes: list[list[tuple[float, float]]]


# --------------------------------------------------------------------------
# 蒙版准备
# --------------------------------------------------------------------------


def _binarize(mask: np.ndarray) -> np.ndarray:
    """把任意二维数组转成 bool 蒙版；形状非法直接抛 VectorizeError。"""

    arr = np.asarray(mask)
    if arr.ndim != 2:
        raise VectorizeError(
            f"蒙版必须是二维数组（H×W），收到 shape={arr.shape}、dtype={arr.dtype}"
        )
    if arr.shape[0] == 0 or arr.shape[1] == 0:
        raise VectorizeError(f"蒙版尺寸不能为 0：shape={arr.shape}")
    if arr.dtype == np.bool_:
        return arr
    return arr != 0


def _require_positive(value: float, name: str) -> None:
    if not (isinstance(value, (int, float)) and math.isfinite(float(value)) and float(value) > 0):
        raise VectorizeError(f"{name} 必须是正数，收到 {value!r}")


# --------------------------------------------------------------------------
# 几何工具
# --------------------------------------------------------------------------


def _shoelace(ring: Any) -> float:
    """多边形面积（任意绕向，返回绝对值）。ring 为点列，闭合点可省略。"""

    pts = list(ring)
    n = len(pts)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x1, y1 = float(pts[i][0]), float(pts[i][1])
        x2, y2 = float(pts[(i + 1) % n][0]), float(pts[(i + 1) % n][1])
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def _is_simple(ring: Any) -> bool:
    """shapely 判断点列构成的环是否简单（无自交、非退化）。"""

    pts = [(float(x), float(y)) for x, y in ring]
    if len(pts) < 3:
        return False
    try:
        return bool(Polygon(pts).is_valid)
    except Exception:  # pragma: no cover - shapely 极少抛异常，防御性保留
        return False


def _simplify_ring(
    pts: np.ndarray, simplify_px: float, stats: dict[str, int]
) -> np.ndarray:
    """``cv2.approxPolyDP`` 简化一个环。

    保证：面积变化不超过 5%、简化结果不自交。任一条件不满足就把 epsilon
    减半重试（最多 3 次），全部失败则**退回原始轮廓**——宁可顶点多，
    也不输出会挖错/自交的几何。
    """

    if simplify_px <= 0 or len(pts) <= 4:
        return pts

    original_area = _shoelace(pts)
    eps = float(simplify_px)
    for _ in range(3):
        approx = cv2.approxPolyDP(
            pts.reshape(-1, 1, 2).astype(np.float32), eps, True
        )
        if len(approx) >= 3:
            ring = approx.reshape(-1, 2).astype(np.float64)
            new_area = _shoelace(ring)
            area_ok = original_area <= 0.0 or (
                abs(new_area - original_area) / original_area <= _AREA_TOLERANCE
            )
            if area_ok:
                if _is_simple(ring):
                    return ring
                # 简化引入了自交：记一笔，换更小的 epsilon 再试
                stats["self_intersections"] = stats.get("self_intersections", 0) + 1
        eps /= 2.0
    return pts


def _to_mm(pts: np.ndarray, px_per_mm: float) -> list[tuple[float, float]]:
    """像素索引 → mm：先平移到"像素角点"，y 不翻转（见模块 docstring）。

    cv2 的轮廓点落在**像素中心**（整数索引 col/row），而像素 (r,c) 覆盖
    ``[c, c+1] × [r, r+1]``。所以映射时 ``+0.5`` 把中心点抬到像素的右下角，
    再配合 :func:`_offset_ring` 的 ±0.5px buffer，几何才与 PNG 的像素格对齐。
    """

    return [
        (
            round((float(x) + 0.5) / px_per_mm, _DECIMALS),
            round((float(y) + 0.5) / px_per_mm, _DECIMALS),
        )
        for x, y in pts
    ]


def _offset_ring(
    ring: list[tuple[float, float]], delta_mm: float
) -> list[tuple[float, float]] | None:
    """把环向外（delta>0）或向内（delta<0）偏移，用于半像素边界修正。

    失败（自交、退化成 MultiPolygon、偏移后为空）返回 ``None``，调用方
    退回未偏移的点——宁可少半像素精度，也不输出坏几何。
    """

    if len(ring) < 3:
        return None
    try:
        polygon = Polygon(ring)
        if not polygon.is_valid:
            return None
        shifted = polygon.buffer(delta_mm, join_style="mitre", mitre_limit=5.0)
        if shifted.is_empty or shifted.geom_type != "Polygon" or not shifted.is_valid:
            return None
        coords = list(shifted.exterior.coords)[:-1]  # shapely 的首尾点是重复的
        if len(coords) < 3:
            return None
        return [(round(float(x), _DECIMALS), round(float(y), _DECIMALS)) for x, y in coords]
    except Exception:  # pragma: no cover - shapely 对退化输入可能抛
        return None


# --------------------------------------------------------------------------
# 最小特征度量（vectorizer 与 validators 共用同一定义）
# --------------------------------------------------------------------------


_SKELETONIZE: Any = None
_SKELETONIZE_READY = False


def _skeletonize_fn() -> Any:
    """惰性导入 skimage.morphology.skeletonize（导入约 1 秒，不放在模块顶层）。"""

    global _SKELETONIZE, _SKELETONIZE_READY
    if _SKELETONIZE_READY:
        return _SKELETONIZE
    _SKELETONIZE_READY = True
    try:  # pragma: no cover - 依赖已安装，保留降级路径
        from skimage.morphology import skeletonize as _fn

        _SKELETONIZE = _fn
    except Exception:  # pragma: no cover
        _SKELETONIZE = None
    return _SKELETONIZE


def _min_width_px(binary: np.ndarray, dist: np.ndarray) -> float:
    """用"距离变换在骨架上的最小值"估算最窄处像素宽度。

    宽度公式 ``2*d - 1``：对奇数宽度的等宽线条精确（1px 线 d=1 → 1px，
    3px 线 d=2 → 3px），对偶数宽度少算 1px（偏保守）。

    只在"非端点"的骨架像素上取最小值：骨架化会在凸角伸出短分支，端点
    的距离值接近 1，若不过滤会把任何大块都误判成 1px 细线。
    """

    skel_fn = _skeletonize_fn()
    if skel_fn is None:  # pragma: no cover - 回退到更宽松的度量
        return max(1.0, 2.0 * float(dist.max()) - 1.0)

    skel = skel_fn(binary)
    if not skel.any():
        return max(1.0, 2.0 * float(dist.max()) - 1.0)

    kernel = np.ones((3, 3), np.uint8)
    kernel[1, 1] = 0
    degree = cv2.filter2D(
        skel.astype(np.uint8), -1, kernel, borderType=cv2.BORDER_CONSTANT
    )
    core = skel & (degree >= 2)
    values = dist[core] if bool(core.any()) else dist[skel]
    if values.size == 0:
        return max(1.0, 2.0 * float(dist.max()) - 1.0)
    return max(1.0, 2.0 * float(values.min()) - 1.0)


def min_feature_mm(mask: np.ndarray, *, px_per_mm: float) -> float:
    """估算蒙版的最窄特征宽度（mm）。

    这是**近似且偏保守**的度量：基于欧氏距离变换 + 骨架，衡量的是"最细
    笔画/最窄颈部"的宽度，不区分是线宽还是间隙。空蒙版返回 0.0。
    ``validators.validate_mask`` 与 ``mask_to_svg`` 用的是同一函数，
    以保证"矢量化和校验对最小特征的判断一致"。
    """

    if not (isinstance(px_per_mm, (int, float)) and float(px_per_mm) > 0):
        raise VectorizeError(f"px_per_mm 必须是正数，收到 {px_per_mm!r}")
    binary = _binarize(mask)
    if not binary.any():
        return 0.0
    dist = cv2.distanceTransform(binary.astype(np.uint8), cv2.DIST_L2, 5)
    return round(_min_width_px(binary, dist) / float(px_per_mm), _DECIMALS)


# --------------------------------------------------------------------------
# 轮廓提取
# --------------------------------------------------------------------------


def _extract_pieces(
    binary: np.ndarray,
    px_per_mm: float,
    min_area_px: float,
    simplify_px: float,
) -> tuple[list[_Piece], dict[str, int]]:
    """从二值蒙版提取"外轮廓 + 孔洞"结构。"""

    stats: dict[str, int] = {"self_intersections": 0, "invalid_parts": 0}
    pieces: list[_Piece] = []
    if not binary.any():
        return pieces, stats

    found = cv2.findContours(
        binary.astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE
    )
    # OpenCV 3/4 返回 (image, contours, hierarchy)，OpenCV 5 返回 (contours, hierarchy)
    contours, hierarchy = found[-2], found[-1]
    if hierarchy is None or len(contours) == 0:
        return pieces, stats

    hier = np.asarray(hierarchy).reshape(-1, 4)

    # ---- 第一遍：外轮廓（RETR_CCOMP 下 parent == -1）----
    outers: dict[int, np.ndarray] = {}
    for idx, contour in enumerate(contours):
        if int(hier[idx, 3]) != -1:
            continue
        if abs(cv2.contourArea(contour)) < min_area_px:
            continue
        pts = contour.reshape(-1, 2).astype(np.float64)
        ring = _simplify_ring(pts, simplify_px, stats)
        if len(ring) >= 3:
            outers[idx] = ring

    # ---- 第二遍：孔洞（parent 指向所属外轮廓）----
    hole_map: dict[int, list[np.ndarray]] = {idx: [] for idx in outers}
    for idx, contour in enumerate(contours):
        parent = int(hier[idx, 3])
        if parent == -1 or parent not in outers:
            continue
        if abs(cv2.contourArea(contour)) < min_area_px:
            # 面积不足以影响制造的孔洞直接忽略：填上比挖掉更安全
            continue
        pts = contour.reshape(-1, 2).astype(np.float64)
        ring = _simplify_ring(pts, simplify_px, stats)
        if len(ring) >= 3:
            hole_map[parent].append(ring)

    # ---- 组装：先映射到 mm，再做半像素边界修正（见模块 docstring）----
    half_px_mm = 0.5 / float(px_per_mm)
    for idx, pts in outers.items():
        outer_mm = _to_mm(pts, px_per_mm)
        if len(outer_mm) < 3:
            continue
        outer_mm = _offset_ring(outer_mm, half_px_mm) or outer_mm

        holes_mm: list[list[tuple[float, float]]] = []
        for raw_hole in hole_map[idx]:
            hole_mm = _to_mm(raw_hole, px_per_mm)
            if len(hole_mm) < 3:
                continue
            # 孔洞轮廓落在孔外侧的前景像素中心上，向内收半像素才是真实孔边界
            holes_mm.append(_offset_ring(hole_mm, -half_px_mm) or hole_mm)

        if not _is_simple(outer_mm):
            stats["invalid_parts"] = stats.get("invalid_parts", 0) + 1
        for hole in holes_mm:
            if not _is_simple(hole):
                stats["invalid_parts"] = stats.get("invalid_parts", 0) + 1
        pieces.append(_Piece(outer=outer_mm, holes=holes_mm))

    # 固定输出顺序：按外轮廓左上角排序，保证同一蒙版每次产出相同的 SVG 文本
    pieces.sort(
        key=lambda p: (
            min(x for x, _ in p.outer),
            min(y for _, y in p.outer),
        )
    )
    return pieces, stats


# --------------------------------------------------------------------------
# 构建结果 / 写文件
# --------------------------------------------------------------------------


def _clamp_pieces(
    pieces: list[_Piece], width_mm: float, height_mm: float
) -> list[_Piece]:
    """把坐标压回 ``[0, width_mm] × [0, height_mm]``。

    板宽 54mm @300dpi 的像素数是 ``round(54/25.4*300) = 638``，但
    ``638 / 11.811 = 54.0173mm``——整数像素取整天然比板宽多 0.017mm。
    再叠加 buffer(+0.5px)，图形会轻微顶出 viewBox；EDA 导入会把越界部分
    裁掉，所以这里直接压到边界（偏差 <1px），保证 SVG 坐标永远合法。
    """

    def _clamp(value: float, upper: float) -> float:
        if value < 0.0:
            return 0.0
        if value > upper:
            return upper
        return value

    def _fix_ring(ring: list[tuple[float, float]]) -> list[tuple[float, float]]:
        fixed: list[tuple[float, float]] = []
        for x, y in ring:
            point = (_clamp(x, width_mm), _clamp(y, height_mm))
            if not fixed or point != fixed[-1]:
                fixed.append(point)
        if len(fixed) > 1 and fixed[0] == fixed[-1]:
            fixed.pop()
        return fixed

    clamped: list[_Piece] = []
    for piece in pieces:
        outer = _fix_ring(piece.outer)
        if len(outer) < 3:
            continue
        holes = [hole for hole in (_fix_ring(h) for h in piece.holes) if len(hole) >= 3]
        clamped.append(_Piece(outer=outer, holes=holes))
    return clamped


def _repair_ring(ring: list[tuple[float, float]]) -> list[tuple[float, float]] | None:
    """把自交/退化的环修成简单环；修不好返回 ``None``（宁可少一块，不输出坏几何）。

    为什么需要这一步：``_extract_pieces`` 里对无效环只记了 ``invalid_parts`` 计数，
    没有修也没有丢；而 ``_clamp_pieces`` 的边界裁剪本身又会制造新的自交
    （一条越界的细长条被压到板边，两侧折回就自交了）。结果就是 SVG 里出现
    "Ring Self-intersection"，``validate_svg`` 判 error 直接卡死整条流水线。

    修法用 ``buffer(0)``——shapely 的标准自交修复：取并集后按有效拓扑重建环。
    拆成多块的取面积最大的那块（一块坏几何变成两块，说明本来就是碎片）。
    """

    from shapely.geometry import MultiPolygon

    if len(ring) < 3:
        return None
    if _is_simple(ring):
        return ring
    try:
        poly = Polygon(ring)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty:
            return None
        if isinstance(poly, MultiPolygon):
            if len(poly.geoms) == 0:
                return None
            poly = max(poly.geoms, key=lambda g: g.area)
        if poly.geom_type != "Polygon" or poly.is_empty:
            return None
        coords = [
            (round(float(x), _DECIMALS), round(float(y), _DECIMALS))
            for x, y in list(poly.exterior.coords)[:-1]
        ]
        return coords if len(coords) >= 3 else None
    except Exception:  # pragma: no cover - shapely 对退化输入可能抛
        return None


def _repair_pieces(
    pieces: list[_Piece], stats: dict[str, int]
) -> list[_Piece]:
    """对裁剪后的每一块做最后一道几何修复，顺手更新 ``invalid_parts``。"""

    out: list[_Piece] = []
    for piece in pieces:
        outer = _repair_ring(piece.outer)
        if outer is None:
            stats["invalid_parts"] = stats.get("invalid_parts", 0) + 1
            continue
        if outer != piece.outer:
            stats["repaired_parts"] = stats.get("repaired_parts", 0) + 1
        holes: list[list[tuple[float, float]]] = []
        for hole in piece.holes:
            fixed = _repair_ring(hole)
            if fixed is not None:
                holes.append(fixed)
        out.append(_Piece(outer=outer, holes=holes))
    return out


def _make_result(
    dest: Path,
    pieces: list[_Piece],
    stats: dict[str, int],
    *,
    min_feature: float,
) -> VectorizeResult:
    contours = len(pieces)
    holes = sum(len(p.holes) for p in pieces)
    vertices = sum(len(p.outer) + sum(len(h) for h in p.holes) for p in pieces)

    area = 0.0
    xs: list[float] = []
    ys: list[float] = []
    for piece in pieces:
        area += _shoelace(piece.outer)
        area -= sum(_shoelace(h) for h in piece.holes)
        for x, y in piece.outer:
            xs.append(x)
            ys.append(y)
    area = max(0.0, area)

    if xs:
        bbox = (
            round(min(xs), _DECIMALS),
            round(min(ys), _DECIMALS),
            round(max(xs) - min(xs), _DECIMALS),
            round(max(ys) - min(ys), _DECIMALS),
        )
    else:
        bbox = (0.0, 0.0, 0.0, 0.0)

    return VectorizeResult(
        path=dest,
        contours=contours,
        holes=holes,
        vertices=vertices,
        min_feature_mm=min_feature,
        area_mm2=round(area, _DECIMALS),
        bbox_mm=bbox,
        self_intersections=stats.get("self_intersections", 0),
        invalid_parts=stats.get("invalid_parts", 0),
    )


def _fmt(value: float) -> str:
    """数字格式化：最多 4 位小数、去掉末尾 0；54.0 → "54"。"""

    text = f"{float(value):.{_DECIMALS}f}".rstrip("0").rstrip(".")
    if text in ("", "-0"):
        return "0"
    return text


def _ring_to_d(ring: list[tuple[float, float]]) -> str:
    if not ring:
        return ""
    parts = [f"M {_fmt(ring[0][0])} {_fmt(ring[0][1])}"]
    for x, y in ring[1:]:
        parts.append(f"L {_fmt(x)} {_fmt(y)}")
    parts.append("Z")
    return " ".join(parts)


def _path_data(pieces: list[_Piece]) -> str:
    """所有子路径拼成一个 d；evenodd 负责挖孔。"""

    chunks: list[str] = []
    for piece in pieces:
        chunks.append(_ring_to_d(piece.outer))
        for hole in piece.holes:
            chunks.append(_ring_to_d(hole))
    return " ".join(c for c in chunks if c)


def _write_svg(
    dest: Path,
    width_mm: float,
    height_mm: float,
    fill_color: str,
    pieces: list[_Piece],
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    width_text = _fmt(width_mm)
    height_text = _fmt(height_mm)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            '<svg xmlns="http://www.w3.org/2000/svg" version="1.1" '
            f'width="{width_text}mm" height="{height_text}mm" '
            f'viewBox="0 0 {width_text} {height_text}">'
        ),
    ]
    data = _path_data(pieces)
    if data:
        # 单个 <path> 承载全部子路径：fill 负责填色，fill-rule=evenodd 负责挖孔；
        # 不写 stroke / transform，避免 EDA 把它解释成描边而不是实体区域。
        lines.append(f'<path d="{data}" fill="{fill_color}" fill-rule="evenodd"/>')
    lines.append("</svg>")
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------
# 公开 API
# --------------------------------------------------------------------------


def mask_to_svg(
    mask: np.ndarray,
    dest: Path,
    *,
    width_mm: float,
    height_mm: float,
    px_per_mm: float,
    min_area_px: float = 4.0,
    simplify_px: float = 0.6,
    fill_color: str = "#FFFFFF",
) -> VectorizeResult:
    """把布尔蒙版写成单个填充路径的 SVG，并返回几何统计。

    参数
    ----
    mask
        ``(H, W)``，``True`` = 该处有内容。非 bool 会按 ``!= 0`` 转换。
    dest
        输出 SVG 路径（父目录自动创建）。
    width_mm / height_mm
        板子物理尺寸，直接写进 ``width/height/viewBox``。
    px_per_mm
        像素密度（300dpi ≈ 11.811）。
    min_area_px
        外轮廓/孔洞的最小面积（像素²），更小的丢弃（噪点过滤）。
    simplify_px
        ``cv2.approxPolyDP`` 的初始 epsilon（像素）。
    fill_color
        ``#RRGGBB``。

    空蒙版不抛异常：写出只有 ``<svg>`` 根的空文件，``contours=0``。
    是否把空层当错误由 ``pipeline`` 用 ``EmptyMaskError`` 决定。
    """

    _require_positive(width_mm, "width_mm")
    _require_positive(height_mm, "height_mm")
    _require_positive(px_per_mm, "px_per_mm")
    if not isinstance(fill_color, str) or not _COLOR_RE.match(fill_color):
        raise VectorizeError(f"fill_color 必须是 #RRGGBB 格式，收到 {fill_color!r}")

    binary = _binarize(mask)
    pieces, stats = _extract_pieces(
        binary, float(px_per_mm), float(min_area_px), float(simplify_px)
    )
    pieces = _clamp_pieces(pieces, float(width_mm), float(height_mm))
    # 裁剪会制造新的自交，所以修复必须放在裁剪之后
    pieces = _repair_pieces(pieces, stats)
    dest_path = Path(dest)
    _write_svg(dest_path, float(width_mm), float(height_mm), fill_color, pieces)
    return _make_result(
        dest_path,
        pieces,
        stats,
        min_feature=min_feature_mm(binary, px_per_mm=px_per_mm),
    )


def mask_to_polygons(
    mask: np.ndarray,
    *,
    px_per_mm: float,
    min_area_px: float = 4.0,
    simplify_px: float = 0.6,
) -> list[list[tuple[float, float]]]:
    """返回外轮廓多边形列表（mm，y 向下，SVG 坐标），不含孔洞。

    用于 EDA 侧 ``pcb.fill.create``：该 action 一次只接受一个多边形，
    孔洞要么由调用方另想办法（铜层通常不需要孔），要么改用
    :func:`mask_to_paths` 拿到带孔结构后自行处理。
    """

    _require_positive(px_per_mm, "px_per_mm")
    binary = _binarize(mask)
    pieces, _ = _extract_pieces(
        binary, float(px_per_mm), float(min_area_px), float(simplify_px)
    )
    return [list(piece.outer) for piece in pieces]


def mask_to_paths(
    mask: np.ndarray,
    *,
    px_per_mm: float,
    min_area_px: float = 4.0,
    simplify_px: float = 0.6,
) -> list[dict]:
    """返回 ``[{"outer": [...], "holes": [[...]]}]``（mm）。

    铜层逐块调用 ``fill.create`` 时用这个：外层按块循环，孔洞自己决定
    是否用反向绕向的第二个多边形表达。
    """

    _require_positive(px_per_mm, "px_per_mm")
    binary = _binarize(mask)
    pieces, _ = _extract_pieces(
        binary, float(px_per_mm), float(min_area_px), float(simplify_px)
    )
    return [{"outer": list(p.outer), "holes": [list(h) for h in p.holes]} for p in pieces]


# --------------------------------------------------------------------------
# 回读
# --------------------------------------------------------------------------


_LENGTH_RE = re.compile(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z%]*)\s*$")


def _parse_length(value: str | None) -> tuple[float, str] | None:
    if value is None:
        return None
    match = _LENGTH_RE.match(value)
    if not match:
        return None
    try:
        number = float(match.group(1))
    except ValueError:  # pragma: no cover - 正则已保证可解析
        return None
    return number, match.group(2).lower()


def svg_dimensions(svg_path: Path) -> tuple[float, float, str] | None:
    """读回 SVG 的尺寸，用于事后核对。

    返回 ``(width, height, marker)``：

    * ``marker == "mm"`` / ``"px"`` / ``"unitless"``：取自根元素的
      ``width`` / ``height`` 属性（带什么单位就报什么）；
    * ``marker == "viewbox"``：根元素没有 width/height，退回 ``viewBox``。

    不是 SVG、不是合法 XML、或既没有 width/height 也没有 viewBox 时返回 ``None``
    （这是"读不出来"，不是"尺寸不对"——尺寸判定交给 validators）。
    """

    import xml.etree.ElementTree as ET

    path = Path(svg_path)
    if not path.exists():
        return None
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return None
    if root.tag.split("}")[-1] != "svg":
        return None

    width = _parse_length(root.get("width"))
    height = _parse_length(root.get("height"))
    if width is not None and height is not None:
        unit = width[1] or "unitless"
        return (round(width[0], _DECIMALS), round(height[0], _DECIMALS), unit)

    raw_viewbox = root.get("viewBox")
    if raw_viewbox:
        parts = re.split(r"[\s,]+", raw_viewbox.strip())
        if len(parts) == 4:
            try:
                vb = [float(p) for p in parts]
            except ValueError:
                return None
            return (round(vb[2], _DECIMALS), round(vb[3], _DECIMALS), "viewbox")
    return None
