"""蒙版清理与几何统计（基础方案 §10.4）。

信号量约定（``docs/CONTRACT.md`` 通用约定）：蒙版一律 ``np.ndarray`` ``dtype=bool``、
形状 ``(H, W)``、``True`` = 该处有内容（丝印墨 / 铜 / 负空间）。

契约::

    clean_mask(mask, *, kind, px_per_mm, min_island_mm2, opening_mm, closing_mm) -> ndarray
    mask_stats(mask, px_per_mm) -> MaskStats

方案 §10.4 明确要求「不要对所有图层使用相同的形态学参数」：丝印要保文字笔画，
裸铜要严格清孤立小岛，负空间只做轻微闭运算以免与其它层的边界错位。实现方式是把
调用方给的名义毫米参数（``opening_mm`` / ``closing_mm`` / ``min_island_mm2``）乘上
每种 ``kind`` 的缩放系数，见 ``KIND_PROFILES``。

单位换算全部走传入的 ``px_per_mm``，**不写死 300dpi**。毫米 -> 像素的两个换算：
核尺寸 ``k = round(mm × px_per_mm)``（并强制奇数）；面积 ``px² = mm² × px_per_mm²``。

空蒙版（全 False、甚至 ``(0,0)``）一律**不抛异常**：``clean_mask`` 原样返回全 False，
``mask_stats`` 给出全零统计。是否把「某层量化后为空」判成错误由上层 pipeline 决定
（那里抛 ``EmptyMaskError``）。
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from .errors import EmptyMaskError, PipelineError

#: 各 kind 的形态学缩放系数（乘在调用方给的名义毫米参数上）。
#:
#: - ``silkscreen``（opening 0.5× / closing 1.0× / island 0.75×）
#:   文字与细笔画最先被 opening 吃掉，所以开运算只按名义值的一半做；
#:   closing 保持名义值把针孔补掉（丝印不能有漏点）；丝印点阵（网点、句号、
#:   高光点）是合法艺术元素，孤岛面积阈值比铜层放宽到 0.75×。
#: - ``copper``（opening 1.0× / closing 0.5× / island 1.0×）
#:   铜是大色块，按名义值做开运算不会伤到主体；孤立铜（浮铜）没有任何
#:   电气用途，严格按名义 min_island 清掉；closing 只做一半，免得把
#:   validation.min_gap_mm 要求的间隙糊住。
#: - ``negative``（opening 0× / closing 0.5× / island 0，即关闭）
#:   负空间只是布尔运算依据（方案 §10.2）：做 opening 会把其它层的边界
#:   啃出豁口，直接不做；只留轻微 closing 补针孔；小岛是合法内容，
#:   不能按面积删，否则和其它层的包含关系就对不上了。
KIND_PROFILES: dict[str, dict[str, float]] = {
    "silkscreen": {"opening_scale": 0.5, "closing_scale": 1.0, "island_scale": 0.75},
    "copper": {"opening_scale": 1.0, "closing_scale": 0.5, "island_scale": 1.0},
    "negative": {"opening_scale": 0.0, "closing_scale": 0.5, "island_scale": 0.0},
}

#: ``kind`` 的别名。``docs/CONTRACT.md`` 的 LAYER_SPECS 里负空间写的是
#: ``negative_space``，调用方直接透传层类型时不该炸。
_KIND_ALIASES = {"negative_space": "negative"}

#: 距离变换的掩码尺寸。5 对应 5×5 近似欧氏距离，相对误差约 2%；
#: 对「最小特征宽度」这种 ±1px 量级的估计够用，且比 DIST_MASK_PRECISE 快得多。
_DISTANCE_MASK = 5


@dataclass
class MaskStats:
    """单张蒙版的几何统计。

    Attributes:
        pixels: 前景像素数。
        coverage: 前景占比 0..1（相对整张画布）。
        fragments: 连通块数量（8 连通）；空蒙版为 0。
        largest_fragment: 最大连通块的像素面积；空蒙版为 0。
        min_feature_mm: 最小特征宽度（mm），距离变换估计：每个连通块取
            ``2 × max(DT) - 1`` 像素作为等效宽度，再对连通块取最小。离散化
            偏差 ±1px（300dpi 下约 0.085mm）：奇数宽度精确，偶数宽度少算 1px。
        touches_border: 是否有前景像素贴到画布四条边之一（通常是输入图带边框
            或裁切不齐的信号）。
        width_px: 画布宽（``mask.shape[1]``）。
        height_px: 画布高（``mask.shape[0]``）。
    """

    pixels: int
    coverage: float
    fragments: int
    largest_fragment: int
    min_feature_mm: float
    touches_border: bool
    width_px: int
    height_px: int


# --------------------------------------------------------------------------- #
# 输入规范化与参数校验
# --------------------------------------------------------------------------- #


def _as_bool_mask(mask: np.ndarray, *, what: str = "蒙版") -> np.ndarray:
    """转成 ``bool`` 的 ``(H,W)`` 数组。

    用 ``!= 0`` 而不是 ``astype(bool)``：两者对 0/1/255 结果相同，但显式写「非零即
    前景」能一眼看出没有把 ``uint8`` 的 255 当成 1 之外的东西。任意数值 dtype
    （uint8 0/255、float 0.0/1.0、bool）都接受。
    """
    arr = np.asarray(mask)
    if arr.ndim != 2:
        raise PipelineError(f"{what}必须是二维 (H,W)，收到形状 {tuple(arr.shape)}")
    if arr.dtype == np.bool_:
        return arr
    if not (np.issubdtype(arr.dtype, np.integer) or np.issubdtype(arr.dtype, np.floating)):
        raise PipelineError(f"{what}的 dtype 必须是 bool 或数值型，收到 {arr.dtype}")
    return arr != 0


def _check_px_per_mm(px_per_mm: float) -> float:
    try:
        value = float(px_per_mm)
    except (TypeError, ValueError) as exc:
        raise PipelineError(f"px_per_mm 必须是正数，收到 {px_per_mm!r}") from exc
    if not np.isfinite(value) or value <= 0:
        raise PipelineError(f"px_per_mm 必须是有限正数，收到 {px_per_mm!r}")
    return value


def _check_mm(name: str, value: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError) as exc:
        raise PipelineError(f"{name} 必须是非负数（mm），收到 {value!r}") from exc
    if not np.isfinite(out) or out < 0:
        raise PipelineError(f"{name} 必须是非负数（mm），收到 {value!r}")
    return out


def _resolve_kind(kind: str) -> dict[str, float]:
    key = str(kind).strip().lower()
    key = _KIND_ALIASES.get(key, key)
    try:
        return KIND_PROFILES[key]
    except KeyError:
        allowed = " / ".join(sorted(KIND_PROFILES))
        raise PipelineError(f"未知的蒙版类型 kind={kind!r}，只支持 {allowed}") from None


def mm_to_kernel_px(mm: float, px_per_mm: float) -> int:
    """把「特征宽度（mm）」换算成椭圆结构元的**直径**（px，奇数，1 = 不做运算）。

    形态学 opening 用直径 ``k`` 的椭圆核，会抹掉宽度小于 ``k`` 的结构；所以把
    ``opening_mm`` 直接当「希望被去掉的最大特征宽度」解释，换算后取最近的奇数。
    偶数核没有唯一中心，腐蚀/膨胀会不对称，所以统一向上取奇（直径 2 与 1 在
    0.5px 量级上本来就是同一件事）。
    """
    radius_px = _check_mm("特征宽度", mm) * _check_px_per_mm(px_per_mm)
    size = int(round(radius_px))
    if size < 1:
        return 1
    return size if size % 2 == 1 else size + 1


def ellipse_kernel(size_px: int) -> np.ndarray:
    """直径 ``size_px`` 的椭圆结构元（``MORPH_ELLIPSE``）。

    用椭圆而不是方形：方形核会让 opening/closing 沿对角线偏强，文字笔画和圆弧
    会被切出直角。椭圆核各向同性，更接近真实的丝印/蚀刻成形。
    """
    size = max(1, int(size_px))
    if size % 2 == 0:
        size += 1
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


# --------------------------------------------------------------------------- #
# 连通域工具
# --------------------------------------------------------------------------- #


def _components(mask: np.ndarray) -> tuple[int, np.ndarray, np.ndarray]:
    """8 连通标记。返回 ``(块数(含背景), 标签图, stats)``；空蒙版返回 ``(0, 空, 空)``。"""
    if mask.size == 0 or not mask.any():
        return 0, np.zeros(mask.shape, dtype=np.int32), np.zeros((0, 5), dtype=np.int32)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        mask.astype(np.uint8), connectivity=8
    )
    return count, labels, stats


def _remove_small(mask: np.ndarray, min_area_px: float) -> np.ndarray:
    """删除像素面积小于 ``min_area_px`` 的连通块。"""
    if min_area_px <= 1 or not mask.any():
        return mask
    count, labels, stats = _components(mask)
    if count <= 1:
        return mask
    areas = stats[1:, cv2.CC_STAT_AREA]
    keep = np.zeros(count, dtype=bool)
    keep[1:] = areas >= min_area_px
    return keep[labels]


# --------------------------------------------------------------------------- #
# 清理
# --------------------------------------------------------------------------- #


def clean_mask(
    mask: np.ndarray,
    *,
    kind: str,
    px_per_mm: float,
    min_island_mm2: float,
    opening_mm: float,
    closing_mm: float,
) -> np.ndarray:
    """按图层语义清理蒙版：开运算 -> 闭运算 -> 小岛面积过滤。

    Args:
        mask: ``(H,W)``，``True`` = 有内容；``uint8``/``float`` 也可（非零即前景）。
        kind: ``"silkscreen" | "copper" | "negative"``（另接受 ``"negative_space"``
            别名）。三者的系数见 ``KIND_PROFILES``。
        px_per_mm: 像素/毫米（300dpi 下 11.811），**不要写死**。
        min_island_mm2: 名义最小孤岛面积（mm²）。
        opening_mm: 名义开运算特征宽度（mm），「小于该宽度的结构会被抹掉」。
        closing_mm: 名义闭运算特征宽度（mm），「小于该宽度的缝隙会被填上」。

    Returns:
        新的 ``bool`` 数组，形状与输入一致；输入为空（``size == 0`` 或全 False）时
        返回同形状全 False，**不抛异常**（是否算错误由上层判定）。

    Raises:
        PipelineError: ``kind`` 不认识、``px_per_mm`` 非正、毫米参数为负。
    """
    profile = _resolve_kind(kind)
    scale = _check_px_per_mm(px_per_mm)
    island_mm2 = _check_mm("min_island_mm2", min_island_mm2)
    open_mm = _check_mm("opening_mm", opening_mm)
    close_mm = _check_mm("closing_mm", closing_mm)

    source = _as_bool_mask(mask)
    if source.size == 0 or not source.any():
        return np.zeros(source.shape, dtype=bool)

    out = source
    # 1) Opening：抹掉窄于名义宽度的凸起与噪点。
    open_px = mm_to_kernel_px(open_mm * profile["opening_scale"], scale)
    if open_px > 1:
        out = cv2.morphologyEx(out.astype(np.uint8), cv2.MORPH_OPEN, ellipse_kernel(open_px)) != 0

    # 2) Closing：填掉窄于名义宽度的缝隙与针孔。
    close_px = mm_to_kernel_px(close_mm * profile["closing_scale"], scale)
    if close_px > 1:
        out = cv2.morphologyEx(out.astype(np.uint8), cv2.MORPH_CLOSE, ellipse_kernel(close_px)) != 0

    # 3) 孤岛面积过滤：mm² -> px²。
    island_px = island_mm2 * profile["island_scale"] * scale * scale
    if island_px > 1:
        out = _remove_small(out, island_px)

    return np.ascontiguousarray(out, dtype=bool)


# --------------------------------------------------------------------------- #
# 统计
# --------------------------------------------------------------------------- #


def _per_component_max_distance(dist: np.ndarray, labels: np.ndarray, count: int) -> np.ndarray:
    """每个连通块内距离变换的最大值。

    用「按标签排序 + ``np.maximum.reduceat``」做分组归约：等价于逐块遍历，但完全
    向量化。``np.maximum.at`` 语义相同却慢一个数量级（2M 像素要好几秒）。
    """
    if count <= 1:
        return np.zeros(max(count - 1, 0), dtype=np.float64)
    flat_labels = labels.ravel()
    order = np.argsort(flat_labels, kind="stable")
    flat_dist = dist.ravel()[order]
    sorted_labels = flat_labels[order]
    starts = np.searchsorted(sorted_labels, np.arange(1, count), side="left")
    # 每个标签必然至少有一个像素，reduceat 不会碰到空段
    return np.maximum.reduceat(flat_dist, starts).astype(np.float64)


def mask_stats(mask: np.ndarray, px_per_mm: float) -> MaskStats:
    """计算蒙版的几何统计（像素数、覆盖率、连通块、最小特征、是否触边）。

    Args:
        mask: ``(H,W)``，``True`` = 有内容。
        px_per_mm: 像素/毫米，用于把像素换算成毫米。

    Returns:
        ``MaskStats``；空蒙版给出全零统计且 ``fragments = 0``。

    Raises:
        PipelineError: 形状不是二维、``px_per_mm`` 非正。
    """
    scale = _check_px_per_mm(px_per_mm)
    source = _as_bool_mask(mask)
    height, width = source.shape
    total = int(source.size)
    pixels = int(np.count_nonzero(source))

    if total == 0 or pixels == 0:
        return MaskStats(
            pixels=0,
            coverage=0.0,
            fragments=0,
            largest_fragment=0,
            min_feature_mm=0.0,
            touches_border=False,
            width_px=width,
            height_px=height,
        )

    count, labels, stats = _components(source)
    areas = stats[1:, cv2.CC_STAT_AREA].astype(np.int64)
    fragments = int(count - 1)
    largest = int(areas.max()) if fragments > 0 else 0

    dist = cv2.distanceTransform(source.astype(np.uint8), cv2.DIST_L2, _DISTANCE_MASK)
    # 边界情况：整张图全是前景时，画布里根本没有「背景像素」可以量距离，cv2 会返回
    # FLT_MAX（3.4e38）。内切半径不可能超过较短边的一半，用这个上界钳一下，
    # 得到「铺满画布」的合理估计而不是天文数字。
    limit = max(min(source.shape) / 2.0, 1.0)
    dist = np.minimum(dist, np.float32(limit))
    per_block = _per_component_max_distance(dist, labels, count)
    if per_block.size:
        # 单个像素的 DT 值为 1（到最近背景像素的距离），2×1-1 = 1px，正好是它的宽度
        widths_px = 2.0 * per_block - 1.0
        min_feature_px = float(max(widths_px.min(), 1.0))
    else:
        min_feature_px = 0.0

    border = bool(
        source[0].any() or source[-1].any() or source[:, 0].any() or source[:, -1].any()
    )

    return MaskStats(
        pixels=pixels,
        coverage=pixels / total,
        fragments=fragments,
        largest_fragment=largest,
        min_feature_mm=min_feature_px / scale,
        touches_border=border,
        width_px=width,
        height_px=height,
    )


# --------------------------------------------------------------------------- #
# 可选辅助
# --------------------------------------------------------------------------- #


def remove_border_touching(
    mask: np.ndarray,
    *,
    px_per_mm: float,
    min_area_mm2: float = 0.0,
) -> tuple[np.ndarray, int]:
    """删除触及画布边缘的连通块，返回 ``(新蒙版, 被删除的块数)``。

    用途：输入图带边框、导出的裁切不齐、或 AI 图四周有暗角时，这些贴边块会在
    SVG 里变成一条沿板边跑的长条。默认删掉**所有**贴边块（``min_area_mm2 = 0``）；
    如果希望「大面积的贴边背景」留下，把 ``min_area_mm2`` 设成阈值，只有面积
    小于它的贴边块才会被删。

    Args:
        mask: ``(H,W)``，``True`` = 有内容。
        px_per_mm: 像素/毫米，把 ``min_area_mm2`` 换成像素面积。
        min_area_mm2: 只删除面积小于该值（mm²）的贴边块；0 = 不限面积。

    Returns:
        ``(清理后的 bool 蒙版, 删除的连通块数量)``。
    """
    scale = _check_px_per_mm(px_per_mm)
    area_mm2 = _check_mm("min_area_mm2", min_area_mm2)
    source = _as_bool_mask(mask)
    if source.size == 0 or not source.any():
        return np.zeros(source.shape, dtype=bool), 0

    height, width = source.shape
    count, labels, stats = _components(source)
    if count <= 1:
        return np.array(source, dtype=bool, copy=True), 0

    max_area_px = area_mm2 * scale * scale if area_mm2 > 0 else np.inf
    keep = np.ones(count, dtype=bool)
    keep[0] = False
    removed = 0
    for index in range(1, count):
        left = int(stats[index, cv2.CC_STAT_LEFT])
        top = int(stats[index, cv2.CC_STAT_TOP])
        right = left + int(stats[index, cv2.CC_STAT_WIDTH])
        bottom = top + int(stats[index, cv2.CC_STAT_HEIGHT])
        touches = left == 0 or top == 0 or right == width or bottom == height
        area = float(stats[index, cv2.CC_STAT_AREA])
        if touches and area < max_area_px:
            keep[index] = False
            removed += 1
    if removed == 0:
        return np.array(source, dtype=bool, copy=True), 0
    return np.ascontiguousarray(keep[labels], dtype=bool), removed


def require_non_empty(mask: np.ndarray, *, layer_name: str = "") -> np.ndarray:
    """空蒙版视为错误：返回规范化后的 ``bool`` 蒙版，空则抛 ``EmptyMaskError``。

    ``clean_mask`` / ``mask_stats`` 对空输入是宽容的（它们只是几何工具，空就是空）；
    「某个颜色层量化后一个像素都没有」属于**流程错误**（通常意味着调色板或输入图
    有问题），按契约由上层抛 ``EmptyMaskError``。这个函数把那条判断固化下来，
    免得每个调用点各写一遍 ``if not mask.any(): raise``。

    Args:
        mask: ``(H,W)``，``True`` = 有内容。
        layer_name: 写进异常信息的层名，便于定位是哪一层空了。

    Returns:
        规范化后的 ``bool`` 蒙版（与输入形状相同）。

    Raises:
        EmptyMaskError: 蒙版为空（``size == 0`` 或全 False）。
    """
    out = _as_bool_mask(mask)
    if not out.any():
        name = f"图层 {layer_name} " if layer_name else ""
        raise EmptyMaskError(f"{name}量化后没有任何前景像素：检查调色板与输入图是否匹配")
    return out


def islands(mask: np.ndarray) -> list[np.ndarray]:
    """按面积降序返回各连通块（8 连通）的布尔蒙版。

    面积相同时按标记顺序（即从上到下、从左到右的扫描顺序）排序，保证确定性。
    每块都是**整幅画布大小**的 ``bool`` 数组（``True`` 仅在该块内），便于直接
    喂给 ``cv2.connectedComponents`` 之外的逐块处理（放大、单独矢量化等）；
    块数很多时注意内存。

    Args:
        mask: ``(H,W)``，``True`` = 有内容。

    Returns:
        布尔蒙版列表；空蒙版返回 ``[]``。
    """
    source = _as_bool_mask(mask, what="islands 输入")
    if source.size == 0 or not source.any():
        return []
    count, labels, stats = _components(source)
    if count <= 1:
        return []
    areas = stats[1:, cv2.CC_STAT_AREA].astype(np.int64)
    order = np.lexsort((np.arange(count - 1), -areas))
    return [np.ascontiguousarray(labels == (int(index) + 1)) for index in order]


__all__ = [
    "KIND_PROFILES",
    "MaskStats",
    "clean_mask",
    "ellipse_kernel",
    "islands",
    "mask_stats",
    "mm_to_kernel_px",
    "remove_border_touching",
    "require_non_empty",
]
