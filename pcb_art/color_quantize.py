"""Lab 色彩空间调色板量化（基础方案 §10.3）。

职责边界：把任意 RGB 图归到固定调色板，产出「标签图 + 置信度 + 预览色图」。
本模块**不做**蒙版清理（那是 ``mask_processor``）、**不做**尺寸缩放/裁剪（那是 pipeline
按 ``board`` 尺寸负责的事）、也不写任何文件。

契约见 ``docs/CONTRACT.md`` B 节::

    quantize_lab(rgb, palette, *, max_distance=45.0,
                 boundary_majority=True, boundary_window=3) -> QuantizeResult

四个关键设计决定（改之前先读，改之后记得同步本段）：

1. **用真 CIELAB，不用 RGB 欧氏距离。** ``srgb_to_lab`` 走 cv2 的 **float32** 通道：
   输入先归一到 ``0..1``，输出 ``L ∈ [0,100]``、``a/b ∈ [-127,127]``，即标准 CIELAB。
   绝对不要改用 uint8 通道——那是 0..255 缩放版（``L×2.55``、``a/b+128``），同一个
   ``max_distance`` 在两种表示下的语义完全不同，混用会让阈值彻底失效（见
   ``srgb_to_lab`` 的 docstring 与 ``tests/test_color_quantize.py`` 的缩放断言）。

2. **阈值 45 的来源（实测）**：本调色板下
   - 任意两色调色板色的 50% 混合像素，到最近色板色的 ΔE76 最大为 **44.18**
     （``gold`` #D9A43B ↔ ``black_purple`` #292333 的中点，色对距离 88.36）；
   - 任意两色调色板色之间的最小 ΔE76 为 **47.45**（``red_purple`` ↔ ``black_purple``）。
   ``45`` 恰好夹在两者之间：从 A 到 B 的整条抗锯齿渐变里每一个像素都还能被归类
   （不会有 -1 空洞），同时「不是这四种颜色」的像素仍能被判出来。阈值取 40 会让
   gold↔black_purple 渐变中段的像素掉进 -1（实测 40 时该色对的 50% 混合点已经超出），
   取超过 47.45 则意味着允许像素「离最近色板色比两个色板色之间还远」仍算归类，
   色板外颜色开始被硬塞进某一类；再大一点（如 60）随机 sRGB 里只有 20% 还能判成 -1。

3. **确定性**：调色板键名先排序再建索引；众数投票平票取最小索引；全程无随机数。
   同样的输入必然产出逐字节相同的输出。

4. **-1 的双重含义**：``labels == -1`` 表示「未归类」，既包括距离超阈的不确定像素，
   也包括 ``quantize_file`` 里 alpha < 128 的背景像素（背景不参与投票，也不计入
   ``ambiguous_pixels``）。``color_map`` 对 -1 像素做**强制最近色**映射，只是给叠加
   预览用的观感图；要以 ``labels`` 为准。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import cv2
import numpy as np
from PIL import Image

from .errors import PipelineError

# 调色板颜色：既接受 (r, g, b) 三元组，也接受 "#RRGGBB" 字符串
# （``Config.palette.as_dict()`` 给的就是后者，免得调用方到处写转换）。
ColorLike = tuple[int, int, int] | str
PaletteLike = Mapping[str, ColorLike] | Sequence[tuple[str, ColorLike]]

#: alpha 低于该值的像素在 ``quantize_file`` 里视为背景（-1，不参与调色板匹配）。
ALPHA_BACKGROUND_THRESHOLD = 128

#: 浮点输入自动判定量纲时的容差（见 ``_as_rgb_array``）。
_FLOAT_UNIT_TOLERANCE = 1e-6

_EPS = 1e-6


@dataclass
class QuantizeResult:
    """量化结果。

    Attributes:
        labels: ``(H, W)`` ``int16``，索引指向 ``index_to_name``，``-1`` = 未归类。
        index_to_name: 索引 -> 调色板键名。**键名已按字典序排序**，保证确定性。
        confidence: ``(H, W)`` ``float32``，0..1。最近色贴近度与「与次优色的分离度」
            的乘积；边界投票填充出来的像素最高只给 0.5；未归类像素为 0。
        ambiguous_pixels: **边界处理之前**距离超阈的像素数（不含 alpha 背景）。
        color_map: ``(H, W, 3)`` ``uint8``，量化后的 RGB 预览图。注意 -1 像素在这里
            也被强制涂成最近调色板色，便于与原图肉眼对比；权威结论看 ``labels``。
    """

    labels: np.ndarray
    index_to_name: list[str]
    confidence: np.ndarray
    ambiguous_pixels: int
    color_map: np.ndarray


# --------------------------------------------------------------------------- #
# sRGB -> CIELAB
# --------------------------------------------------------------------------- #


def _as_rgb_array(rgb: np.ndarray, *, what: str = "量化输入") -> np.ndarray:
    """把任意数值型 ``(H, W, 3)`` 数组规范成 ``float32``、值域 ``0..255``。

    - 整型：按 0..255 解释（``uint8`` 是 PIL 的常规输出）。``bool`` 直接拒绝——
      它几乎总是「忘了乘 255」或者「把蒙版传进来了」的信号。
    - 浮点：最大值 ``<= 1.0`` 时按 ``0..1`` 归一化解释，否则按 ``0..255`` 解释；
      超出 ``0..255`` 的值会被 clamp（图像数据越界通常是上游 bug，但这里不抛，
      以免一个越界像素让整张图废掉）。
    - 非有限值（NaN/Inf）按 0 处理，保证结果可复现（NaN 会让 ``argmin`` 结果不可预测）。
    """
    arr = np.asarray(rgb)
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise PipelineError(f"{what}必须是 (H,W,3) 的 RGB 数组，收到形状 {tuple(arr.shape)}")
    if arr.size == 0:
        raise PipelineError(f"{what}为空（H 或 W 为 0），无法量化")
    if arr.dtype == np.bool_:
        raise PipelineError(f"{what}不能是布尔数组，请传 0..255 的 RGB 数据")

    if np.issubdtype(arr.dtype, np.floating):
        a = np.asarray(arr, dtype=np.float32)
        if not np.isfinite(a).all():
            a = np.nan_to_num(a, nan=0.0, posinf=255.0, neginf=0.0)
        peak = float(a.max())
        if peak <= 1.0 + _FLOAT_UNIT_TOLERANCE:
            a = a * 255.0
        np.clip(a, 0.0, 255.0, out=a)
        return a

    a = np.asarray(arr, dtype=np.float32)
    np.clip(a, 0.0, 255.0, out=a)
    return a


def srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """sRGB(0..255) -> CIELAB，返回 ``float32``、``L ∈ [0,100]``、``a/b ∈ [-127,127]``。

    实现走 ``cv2.cvtColor(..., cv2.COLOR_RGB2LAB)`` 的 **float32 分支**：cv2 在该分支下
    会按 sRGB 传递函数做 gamma 线性化，并用 D65 白点，输出就是标准 CIELAB
    （红 ``(255,0,0)`` -> ``(53.24, 80.09, 67.20)``，白 -> ``(100, 0, 0)``）。

    为什么不走 uint8 分支：cv2 的 8 位 Lab 是**缩放版**，``L`` 存 ``L*255/100``、
    ``a/b`` 存 ``值+128``，量纲是「每 1 个 Lab 单位 ≈ 2.55 个灰阶」，与这里
    ``max_distance`` 的 ΔE76 语义差 2.55 倍。量化是一次性的 gamma 换算，float32
    分支既不损失精度也不需要自己处理偏移。

    输入形状可以是 ``(H,W,3)`` 或任意 ``(...,3)``（例如调色板的 ``(K,3)``），
    输出形状与输入一致。
    """
    arr = _as_rgb_array(rgb)
    flat = arr.reshape(-1, 1, 3) / np.float32(255.0)
    lab = cv2.cvtColor(flat, cv2.COLOR_RGB2LAB).reshape(arr.shape)
    return np.ascontiguousarray(lab, dtype=np.float32)


# --------------------------------------------------------------------------- #
# 调色板
# --------------------------------------------------------------------------- #


def _parse_color(name: str, value: ColorLike) -> tuple[int, int, int]:
    """把 ``(r,g,b)`` 或 ``"#RRGGBB"`` 解析成 0..255 的整数三元组。"""
    if isinstance(value, str):
        text = value.strip().lstrip("#")
        if len(text) != 6:
            raise PipelineError(
                f"调色板 {name!r} 的十六进制颜色必须是 #RRGGBB，收到 {value!r}"
            )
        try:
            triple = tuple(int(text[i : i + 2], 16) for i in (0, 2, 4))
        except ValueError as exc:
            raise PipelineError(f"调色板 {name!r} 的颜色不是合法十六进制：{value!r}") from exc
        return triple  # type: ignore[return-value]

    if isinstance(value, np.ndarray):
        value = value.tolist()  # type: ignore[assignment]

    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise PipelineError(
            f"调色板 {name!r} 必须是 (r,g,b) 三元组或 #RRGGBB 字符串，收到 {value!r}"
        )
    out: list[int] = []
    for channel in value:
        try:
            channel_int = int(round(float(channel)))
        except (TypeError, ValueError) as exc:
            raise PipelineError(f"调色板 {name!r} 的通道值不是数字：{value!r}") from exc
        if not 0 <= channel_int <= 255:
            raise PipelineError(f"调色板 {name!r} 的通道值必须落在 0..255，收到 {value!r}")
        out.append(channel_int)
    return (out[0], out[1], out[2])


def palette_to_lab(palette: PaletteLike) -> tuple[list[str], np.ndarray, np.ndarray]:
    """规范化调色板，返回 ``(键名列表, (K,3) uint8 RGB, (K,3) float32 Lab)``。

    键名按字典序排序——这是「同样输入必得同样输出」的前提之一：调用方传进来的
    dict 顺序不同，``labels`` 的索引含义才不会漂移。
    """
    if isinstance(palette, Mapping):
        items = list(palette.items())
    else:
        items = list(palette)
    if not items:
        raise PipelineError("调色板为空：至少需要一个颜色才能量化")

    names: list[str] = []
    for pair in items:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise PipelineError(f"调色板项必须是 (键名, 颜色) 二元组，收到 {pair!r}")
        key = pair[0]
        if not isinstance(key, str) or not key:
            raise PipelineError(f"调色板的键名必须是非空字符串，收到 {key!r}")
        names.append(key)

    items_sorted = sorted(zip(names, (p[1] for p in items)), key=lambda kv: kv[0])
    names = [kv[0] for kv in items_sorted]
    rgb = np.array([_parse_color(n, v) for n, v in items_sorted], dtype=np.uint8)
    lab = srgb_to_lab(rgb.reshape(1, -1, 3)).reshape(-1, 3)
    return names, rgb, lab


# --------------------------------------------------------------------------- #
# 距离与阈值
# --------------------------------------------------------------------------- #


def _validate_max_distance(max_distance: float) -> float:
    try:
        value = float(max_distance)
    except (TypeError, ValueError) as exc:
        raise PipelineError(f"max_distance 必须是正数，收到 {max_distance!r}") from exc
    if not np.isfinite(value) or value <= 0:
        raise PipelineError(f"max_distance 必须是有限正数，收到 {max_distance!r}")
    return value


def _validate_window(boundary_window: int) -> int:
    """边界窗口边长：>=1 的整数；偶数向上取奇（核必须有中心，否则投票不对称）。"""
    try:
        size = int(boundary_window)
    except (TypeError, ValueError) as exc:
        raise PipelineError(f"boundary_window 必须是 >=1 的整数，收到 {boundary_window!r}") from exc
    if size < 1:
        raise PipelineError(f"boundary_window 必须 >= 1，收到 {boundary_window!r}")
    if size % 2 == 0:
        size += 1
    return size


def palette_distances(lab: np.ndarray, palette_lab: np.ndarray) -> np.ndarray:
    """``(H,W,3)`` Lab 到 ``(K,3)`` 调色板 Lab 的 ΔE76（欧氏距离），返回 ``(H,W,K)``。

    CIELAB 在 1976 定义下就是均匀空间，欧氏距离即 ΔE76，不额外加权。
    """
    if lab.ndim != 3 or lab.shape[-1] != 3:
        raise PipelineError(f"Lab 数组必须是 (H,W,3)，收到 {tuple(lab.shape)}")
    k = palette_lab.shape[0]
    dists = np.empty(lab.shape[:2] + (k,), dtype=np.float32)
    for index in range(k):
        delta = lab - palette_lab[index]
        dists[..., index] = np.sqrt(np.einsum("ijk,ijk->ij", delta, delta))
    return dists


def _nearest(dists: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """返回 ``(最近索引, 最近距离, 次近距离)``；只有 1 个候选时次近距离取 +inf。"""
    best = dists.argmin(axis=-1).astype(np.int16)
    d1 = np.take_along_axis(dists, best[..., None], axis=-1)[..., 0]
    if dists.shape[-1] >= 2:
        d2 = np.partition(dists, 1, axis=-1)[..., 1]
    else:
        d2 = np.full_like(d1, np.inf)
    return best, d1, d2


def _confidence(d1: np.ndarray, d2: np.ndarray, *, max_distance: float) -> np.ndarray:
    """置信度 = 绝对贴近度 × 与次优色的分离度，两者都在 0..1。

    - 贴近度 ``1 - d1/max_distance``：离所属色板色越近越高。
    - 分离度 ``2*(d2-d1)/(d2+d1)``：两个候选打平时为 0，``d1 = 0`` 时为 1。
      抗锯齿中点（d1 ≈ d2 ≈ 半个色对距离）因此得到接近 0 的置信度，
      即便它仍然落进了阈值内——这正好把「勉强归类」的区域标出来给质检看。
    """
    closeness = np.clip(1.0 - d1 / max_distance, 0.0, 1.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        margin = 2.0 * (d2 - d1) / (d2 + d1 + _EPS)
    margin = np.where(np.isfinite(margin), np.clip(margin, 0.0, 1.0), 1.0)
    return (closeness * margin).astype(np.float32)


# --------------------------------------------------------------------------- #
# 边界多数票
# --------------------------------------------------------------------------- #


def boundary_majority_fill(
    labels: np.ndarray,
    *,
    window: int,
    valid: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """对 ``labels == -1`` 的像素用 ``window × window`` 窗口内的多数票填充。

    做法：把每个类别拆成一张 ``float32`` 二值图，用 ``cv2.boxFilter``（不加权、
    边界取常量 0）一次性算出窗口内的票数 ``(K, H, W)``，再取 ``argmax``。这样
    整件事是纯向量化的、与像素遍历顺序无关；平票时取最小索引（确定性）。

    只统计**原始已归类**的像素（``valid & labels >= 0``）作为票源，不让填充出来的
    标签再参与下一轮投票——一遍扫描、不级联，避免结果依赖遍历顺序。
    窗口内一个已归类像素都没有的 -1 像素保持 -1。

    Args:
        labels: ``(H,W)`` int16，-1 表示待填。
        window: 奇数窗口边长（>=1）。
        valid: 可选的 ``(H,W)`` bool，False 处不参与（例如 alpha 背景）。

    Returns:
        ``(新标签, 填充像素的置信度)``；置信度 = ``0.5 × 获胜票占比``，
        也就是「借来的标签最多只给半信」。
    """
    if labels.ndim != 2:
        raise PipelineError(f"labels 必须是 (H,W)，收到 {tuple(labels.shape)}")
    size = _validate_window(window)
    out = np.array(labels, dtype=np.int16, copy=True)
    fill_conf = np.zeros(labels.shape, dtype=np.float32)

    pending = out == -1
    if not pending.any():
        return out, fill_conf
    source = out >= 0
    if valid is not None:
        source &= valid
    if not source.any():
        return out, fill_conf

    classes = int(out.max()) + 1
    if size <= 1 or classes <= 0:
        return out, fill_conf

    kernel = (size, size)
    votes = np.empty((classes,) + out.shape, dtype=np.float32)
    for index in range(classes):
        plane = (source & (out == index)).astype(np.float32)
        votes[index] = cv2.boxFilter(
            plane, -1, kernel, normalize=False, borderType=cv2.BORDER_CONSTANT
        )

    winner = votes.argmax(axis=0).astype(np.int16)
    winner_votes = votes.max(axis=0)
    total = votes.sum(axis=0)
    fillable = pending & (winner_votes >= 1.0)
    out[fillable] = winner[fillable]
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = np.where(total > 0, winner_votes / np.maximum(total, _EPS), 0.0)
    fill_conf[fillable] = (0.5 * np.clip(ratio, 0.0, 1.0))[fillable].astype(np.float32)
    return out, fill_conf


# --------------------------------------------------------------------------- #
# 主入口
# --------------------------------------------------------------------------- #


def _quantize(
    rgb: np.ndarray,
    valid: np.ndarray | None,
    palette: PaletteLike,
    *,
    max_distance: float,
    boundary_majority: bool,
    boundary_window: int,
) -> QuantizeResult:
    """内部实现，``valid`` 用来排除 alpha 背景（``quantize_lab`` 传 None）。"""
    threshold = _validate_max_distance(max_distance)
    window = _validate_window(boundary_window)
    arr = _as_rgb_array(rgb)

    names, palette_rgb, palette_lab = palette_to_lab(palette)
    lab = srgb_to_lab(arr)
    dists = palette_distances(lab, palette_lab)
    best, d1, d2 = _nearest(dists)

    # 1) 最近色归类；距离超阈 -> -1
    labels = np.where(d1 > threshold, np.int16(-1), best).astype(np.int16)
    confidence = _confidence(d1, d2, max_distance=threshold)

    if valid is None:
        valid_mask = np.ones(labels.shape, dtype=bool)
    else:
        valid_mask = np.asarray(valid, dtype=bool)
        if valid_mask.shape != labels.shape:
            raise PipelineError(
                f"valid 蒙版形状 {tuple(valid_mask.shape)} 与图像 {tuple(labels.shape)} 不一致"
            )
        labels = np.where(valid_mask, labels, np.int16(-1)).astype(np.int16)

    # 2) 统计「不确定」像素（背景不算）
    ambiguous = int(np.count_nonzero((labels == -1) & valid_mask))
    confidence = np.where(labels >= 0, confidence, np.float32(0.0)).astype(np.float32)

    # 3) 边界多数票
    if boundary_majority and ambiguous:
        labels, fill_conf = boundary_majority_fill(
            labels, window=window, valid=valid_mask
        )
        taken = fill_conf > 0
        confidence[taken] = fill_conf[taken]

    # 4) 预览色图：每个像素（含 -1）都涂最近调色板色，方便与原图叠看
    color_map = palette_rgb[best.astype(np.intp)]

    return QuantizeResult(
        labels=labels,
        index_to_name=list(names),
        confidence=confidence,
        ambiguous_pixels=ambiguous,
        color_map=np.ascontiguousarray(color_map, dtype=np.uint8),
    )


def quantize_lab(
    rgb: np.ndarray,
    palette: PaletteLike,
    *,
    max_distance: float = 45.0,
    boundary_majority: bool = True,
    boundary_window: int = 3,
) -> QuantizeResult:
    """把 RGB 图量化到调色板（CIELAB 距离）。

    Args:
        rgb: ``(H,W,3)``，``uint8`` 0..255（也接受浮点 0..1 或 0..255）。
        palette: ``{键名: (r,g,b) | "#RRGGBB"}``，键名会按字典序排序后成为索引。
        max_distance: ΔE76 阈值，超过则标 -1。默认 45.0 的来历见模块 docstring
            第 2 点。
        boundary_majority: 是否对 -1 像素做窗口多数票填充（减少碎片）。
        boundary_window: 投票窗口边长，偶数自动 +1。

    Returns:
        ``QuantizeResult``；``ambiguous_pixels`` 统计的是**填充之前**的 -1 数。
    """
    return _quantize(
        rgb,
        None,
        palette,
        max_distance=max_distance,
        boundary_majority=boundary_majority,
        boundary_window=boundary_window,
    )


def quantize_file(
    image: Path,
    palette: PaletteLike,
    **kwargs,
) -> QuantizeResult:
    """读取图片文件并量化。

    **尺寸策略：不裁剪、不缩放、不补边。** 返回的 ``labels`` 严格等于图片自身的
    ``(H, W)``。与板子比例（54mm × 86mm）不符的图会原样量化，尺寸/纵横比校验由
    pipeline 负责（``Config.board.width_px × height_px`` 与 ``labels.shape`` 的比对
    放在上游做，本模块只管「这张图有多少像素」）。否则一旦在这里偷偷 resample，
    图层之间的像素对应关系就断了，方案 §10.6 的「严格对齐」无从谈起。

    RGBA 处理：alpha < ``ALPHA_BACKGROUND_THRESHOLD`` 的像素**当作背景**，
    直接标 -1 且不参与调色板匹配与边界投票，也不计入 ``ambiguous_pixels``。
    alpha >= 128 的像素按 RGB 原值参与匹配（半透明像素不做与白底的合成，
    以免凭空造出一片「白色丝印」）。

    Args:
        image: 图片路径（PNG/JPEG/…，PIL 能读的格式）。
        palette: 同 ``quantize_lab``。
        **kwargs: 透传给 ``quantize_lab``。

    Raises:
        PipelineError: 文件不存在、无法解码、或图片缺 RGB 通道。
    """
    path = Path(image)
    if not path.exists():
        raise PipelineError(f"量化输入图片不存在：{path}")

    options: dict[str, object] = {}
    for key, default in (
        ("max_distance", 45.0),
        ("boundary_majority", True),
        ("boundary_window", 3),
    ):
        options[key] = kwargs.pop(key, default)
    if kwargs:
        raise PipelineError(f"quantize_file 收到未知参数：{sorted(kwargs)}")

    try:
        with Image.open(path) as im:
            im.load()
            has_alpha = im.mode in {"RGBA", "LA", "PA", "La", "RGBa"} or (
                "transparency" in im.info
            )
            converted = im.convert("RGBA" if has_alpha else "RGB")
    except PipelineError:
        raise
    except Exception as exc:  # PIL 的异常类型很杂，统一成 PipelineError
        raise PipelineError(f"无法读取图片 {path}：{exc}") from exc

    data = np.asarray(converted, dtype=np.uint8)
    if has_alpha:
        if data.ndim != 3 or data.shape[2] != 4:
            raise PipelineError(f"图片 {path} 的 RGBA 通道异常：{data.shape}")
        alpha = data[..., 3]
        rgb = np.ascontiguousarray(data[..., :3])
        valid = alpha >= ALPHA_BACKGROUND_THRESHOLD
        return _quantize(rgb, valid, palette, **options)  # type: ignore[arg-type]

    return _quantize(np.ascontiguousarray(data[..., :3]), None, palette, **options)  # type: ignore[arg-type]


def render_quantized(
    result: QuantizeResult, *, background: tuple[int, int, int] = (255, 255, 255)
) -> Image.Image:
    """把量化结果渲染成 RGB 预览图。

    已归类像素涂该索引的调色板色（颜色从 ``result.color_map`` 里取，保证与
    ``color_map`` 完全一致），``labels == -1`` 的像素涂 ``background``——这样
    「没被调色板解释的区域」在预览里是显眼的纯色，而不是被悄悄涂成某个色板色。

    Returns:
        ``PIL.Image``（mode ``RGB``），尺寸与 ``labels`` 一致。
    """
    labels = np.asarray(result.labels)
    if labels.ndim != 2:
        raise PipelineError(f"QuantizeResult.labels 必须是 (H,W)，收到 {labels.shape}")
    color_map = np.asarray(result.color_map)
    if color_map.shape != labels.shape + (3,):
        raise PipelineError(
            f"QuantizeResult.color_map 形状 {color_map.shape} 与 labels {labels.shape} 不匹配"
        )
    out = np.empty(labels.shape + (3,), dtype=np.uint8)
    out[...] = np.asarray(background, dtype=np.uint8).reshape(1, 1, 3)
    for index in range(len(result.index_to_name)):
        selected = labels == index
        if not selected.any():
            continue
        # 同一索引在 color_map 中是同一个颜色，取第一个像素即可
        out[selected] = color_map[selected][0]
    return Image.fromarray(out, mode="RGB")


__all__ = [
    "ALPHA_BACKGROUND_THRESHOLD",
    "ColorLike",
    "PaletteLike",
    "QuantizeResult",
    "boundary_majority_fill",
    "palette_distances",
    "palette_to_lab",
    "quantize_file",
    "quantize_lab",
    "render_quantized",
    "srgb_to_lab",
]
