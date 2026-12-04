"""网点 / 排线纹理：把大面积实心破开成可制造的网纹。

为什么必须破开（工艺原因，不是审美原因）：

* **铜**：整片实心铜在蚀刻时，大面积区域的药水交换差 —— 边缘过蚀、中心残铜，
  蚀刻不均还会让板子在冷却后翘曲。行业做法是把大铜面做成网格 / 排线
  （hatch），保留连通性同时让药水穿透。
* **丝印**：整片实心油墨在刮刀下容易"糊版"（油墨堆在网孔里、边缘晕开），
  干燥时还会开裂。用网点（halftone）既省墨又能表达灰度。

所以本模块的产物不是"更好看的图"，而是**能过板厂工艺的几何**：每个点/每根线
都要够大、间隙要够宽，且整层覆盖率不能退化成实心。

三个关键实现决定：

1. **旋转网格用连续坐标判定，不旋转位图。**
   印刷标准网角是 45°（0°/90° 会与像素栅格同相，产生摩尔纹与阶梯块）。
   做法是把像素内的子采样点映射到旋转坐标系 (u, v)，再按 ``pitch`` 取整得到
   格号、算出到格中心的偏移，用距离/带宽判据决定是否落墨。
   全程不重采样、不插值：既没有灰边，也没有"整片 45° 阶梯块"。
   每个像素取 2×2 个子采样点、覆盖率过半才落墨（见 ``_SUBSAMPLE``），
   这样占空比与解析公式一致，小点也不会因相位不同而忽大忽小或整颗消失。

2. **纹理必须被限制在蒙版内。**
   所有返回值都做 ``& mask``，保证 ``result.mask & ~mask == 0`` 逐像素成立
   （方案 §10.5："不能让网点跨越角色轮廓或其他颜色区域"）。

3. **保边（edge protection）。**
   网点若直接打在 0.25mm 的文字笔画上，笔画会被"啃"成虚线甚至整条消失。
   因此先算距离变换，把离轮廓不足一个最小特征（或 1/4 网距）的像素保持实心：
   轮廓线完整、内部才是网纹，这也符合丝印"实边 + 网底"的常规做法。

所有函数都是纯函数、无随机数：同样输入必然得到逐像素相同的输出。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import cv2
import numpy as np

from . import layer_specs
from .errors import PipelineError

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# 工艺常量
# --------------------------------------------------------------------------

#: 印刷标准网角。0°/90° 与像素栅格同相，会产生可见的条纹与阶梯块。
ANGLE_DEFAULT: float = 45.0

#: 默认最小间隙（mm）。低于它网点/排线在 300dpi 下只剩 2~3px 的空隙，
#: 板厂蚀刻不出来、丝印也会连片（即"糊死"）。可由 config.validation.min_gap_mm 覆盖。
MIN_GAP_MM_DEFAULT: float = 0.20

#: 每像素每轴的子采样数。2 → 每像素 4 个样本，覆盖率按 1/4 像素量化再阈值化。
#: 为什么值得多花 4 倍时间：只按"像素中心落在圆内"判定时，一颗 0.25mm（≈3px）
#: 的网点会因相位不同变成 2×2 / 3×3 / 十字等不同形状，同一层里点径看起来忽大忽小；
#: 按面积覆盖率判定后，点形与占空比都稳定，也和解析公式对得上。
_SUBSAMPLE: int = 2

#: 保边带宽 = max(最小特征, 网距 × 该系数)。0.25 约等于一个最小特征，
#: 既保住轮廓，又不至于把中等色块整块保护成实心。
EDGE_PROTECT_FACTOR: float = 0.25

#: 纹理后覆盖率 ≥ 原蒙版的该比例 → 认为"没破开/糊死"，交给 safe_apply 重试。
DUTY_SOLID_RATIO: float = 0.95

#: 纹理后覆盖率 < 理论占空比的该比例 → 认为"网点被吃掉"，交给 safe_apply 重试。
DUTY_YIELD_MIN: float = 0.40

#: safe_apply 重试时的参数放大倍数。
RETRY_FACTOR: float = 1.6

#: 视觉层 kind → 纹理策略。负空间（无铜区）不加纹理，见 :func:`texture_for`。
TEXTURE_BY_KIND: dict[str, str] = {
    "silkscreen": "halftone",
    "copper": "lines",
    "negative": "none",
}


# --------------------------------------------------------------------------
# 结果
# --------------------------------------------------------------------------


@dataclass
class TextureResult:
    """一次纹理处理的结果。

    前 8 个字段是对外契约（pipeline / manifest 直接读）；
    后面三个带默认值的字段是给回退判定和报告用的补充信息，
    缺省值保证老调用方按旧字段访问不会出错。
    """

    mask: np.ndarray                 # (H,W) bool，叠纹理后的蒙版（一定是原蒙版的子集）
    texture_type: str                # "halftone" | "lines" | "crosshatch" | "none"
    coverage_before: float
    coverage_after: float
    dot_count: int
    pitch_mm: float
    min_feature_mm: float
    #: 理论覆盖率（保边区按实心算、纹理区按占空比算），用于判断"糊死/被吃掉"
    coverage_expected: float = 0.0
    #: 人类可读的处理说明与告警（中文）
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# 内部工具
# --------------------------------------------------------------------------


def _as_mask(mask: np.ndarray) -> np.ndarray:
    """把输入规整成二维 bool 数组（容错接受 0/1、0/255 的整型蒙版）。"""
    arr = np.asarray(mask)
    if arr.ndim != 2:
        raise PipelineError(f"蒙版必须是二维 (H,W) 数组，收到 shape={arr.shape}")
    if arr.dtype != np.bool_:
        arr = arr.astype(bool)
    return arr


def _require_positive(name: str, value: float) -> None:
    if not np.isfinite(value) or value <= 0:
        raise PipelineError(f"纹理参数 {name} 必须是正数，收到 {value!r}")


def _to_px(mm: float, px_per_mm: float) -> float:
    return float(mm) * float(px_per_mm)


def _none(
    mask: np.ndarray,
    *,
    pitch_mm: float = 0.0,
    feature_mm: float = 0.0,
    notes: list[str] | None = None,
) -> TextureResult:
    """不做纹理：原样返回蒙版，texture_type="none"。"""
    out = np.array(mask, dtype=bool, copy=True)
    cov = float(out.mean()) if out.size else 0.0
    return TextureResult(
        mask=out,
        texture_type="none",
        coverage_before=cov,
        coverage_after=cov,
        dot_count=0,
        pitch_mm=float(pitch_mm),
        min_feature_mm=float(feature_mm),
        coverage_expected=cov,
        notes=list(notes or []),
    )


def _rotated_grid(
    shape: tuple[int, int], angle_deg: float, pitch_px: float,
    offset: tuple[float, float] = (0.0, 0.0),
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """按角度把像素中心映射到旋转网格，返回 (cu, cv, iu, iv)。

    * ``u`` 沿网线方向、``v`` 垂直网线方向，单位像素；
    * ``iu/iv`` 是格号，``cu/cv`` 是像素中心到所在格中心的偏移（±pitch/2）。

    这里只做坐标变换和取整，**不对位图做旋转插值**，所以不会出现
    "旋转后边缘发虚"或"45° 网格变成阶梯块"。
    """
    h, w = shape
    theta = np.deg2rad(float(angle_deg))
    c = np.float32(np.cos(theta))
    s = np.float32(np.sin(theta))
    ox, oy = np.float32(offset[0]), np.float32(offset[1])
    xs = np.arange(w, dtype=np.float32) + ox
    ys = np.arange(h, dtype=np.float32)[:, None] + oy
    u = xs * c + ys * s
    v = ys * c - xs * s
    p = np.float32(pitch_px)
    iu_f = np.rint(u / p)
    iv_f = np.rint(v / p)
    cu = u - iu_f * p
    cv = v - iv_f * p
    return cu, cv, iu_f.astype(np.int32), iv_f.astype(np.int32)


def _sample_offsets(sub: int) -> list[tuple[float, float]]:
    """一个像素内的子采样点（以像素左上角为原点，取值在 0~1）。"""
    step = 1.0 / float(sub)
    return [((i + 0.5) * step, (j + 0.5) * step) for j in range(sub) for i in range(sub)]


def _vote_ink(count: np.ndarray, sub: int) -> np.ndarray:
    """覆盖率投票：像素内过半子采样点命中 → 该像素上墨。

    等价于"圆盘/线条覆盖了该像素一半以上面积"，因此占空比与解析公式一致，
    不会出现"点径 3px 时整颗消失"或"同层点形随相位忽大忽小"。
    """
    return count >= ((sub * sub + 1) // 2)


def _disk_ink(
    shape: tuple[int, int], angle_deg: float, pitch_px: float, radius_px: float,
    sub: int = _SUBSAMPLE,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """圆点网格的覆盖率判定，返回 (ink, iu, iv)。"""
    count = np.zeros(shape, dtype=np.uint8)
    r2 = np.float32(radius_px * radius_px)
    iu = iv = np.zeros(shape, dtype=np.int32)
    for off in _sample_offsets(sub):
        cu, cv, iu, iv = _rotated_grid(shape, angle_deg, pitch_px, off)
        count += ((cu * cu + cv * cv) <= r2).astype(np.uint8)
    return _vote_ink(count, sub), iu, iv


def _band_ink(
    shape: tuple[int, int], angle_deg: float, pitch_px: float, half_width_px: float,
    sub: int = _SUBSAMPLE,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """单方向排线的覆盖率判定，返回 (ink, cv, iv)。"""
    count = np.zeros(shape, dtype=np.uint8)
    half_w = np.float32(half_width_px)
    cv = np.zeros(shape, dtype=np.float32)
    iv = np.zeros(shape, dtype=np.int32)
    for off in _sample_offsets(sub):
        _cu, cv, _iu, iv = _rotated_grid(shape, angle_deg, pitch_px, off)
        count += (np.abs(cv) <= half_w).astype(np.uint8)
    return _vote_ink(count, sub), cv, iv


def _cross_ink(
    shape: tuple[int, int], angle_deg: float, pitch_px: float, half_width_px: float,
    sub: int = _SUBSAMPLE,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """交叉排线的覆盖率判定，返回 (ink, cu, cv, iu, iv)。"""
    count = np.zeros(shape, dtype=np.uint8)
    half_w = np.float32(half_width_px)
    cu = np.zeros(shape, dtype=np.float32)
    cv = np.zeros(shape, dtype=np.float32)
    iu = np.zeros(shape, dtype=np.int32)
    iv = np.zeros(shape, dtype=np.int32)
    for off in _sample_offsets(sub):
        cu, cv, iu, iv = _rotated_grid(shape, angle_deg, pitch_px, off)
        hit = (np.abs(cv) <= half_w) | (np.abs(cu) <= half_w)
        count += hit.astype(np.uint8)
    return _vote_ink(count, sub), cu, cv, iu, iv


def _edge_protection(mask: np.ndarray, protect_px: float) -> np.ndarray:
    """离轮廓不足 ``protect_px`` 的蒙版像素 → True（这些像素保持实心）。

    用欧氏距离变换（DIST_L2）。细线/文字的最大内切半径不足保护带，
    于是整条保持实心 —— 这是有意的：网点吃掉 0.25mm 的笔画比不做纹理更糟。
    """
    dist = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5)
    return dist < np.float32(protect_px)


def _count_cells(iu: np.ndarray, iv: np.ndarray, ink: np.ndarray) -> int:
    """统计真正落墨的网格单元数（＝网点数 / 线条数）。"""
    if not ink.any():
        return 0
    key = iu[ink].astype(np.int64) * np.int64(1 << 20) + iv[ink].astype(np.int64)
    return int(np.unique(key).size)


def _finish(
    src: np.ndarray,
    ink: np.ndarray,
    *,
    texture_type: str,
    pitch_mm: float,
    feature_mm: float,
    expected_cov: float,
    dot_count: int,
    notes: list[str],
) -> TextureResult:
    out = ink & src
    return TextureResult(
        mask=out,
        texture_type=texture_type,
        coverage_before=float(src.mean()) if src.size else 0.0,
        coverage_after=float(out.mean()) if out.size else 0.0,
        dot_count=int(dot_count),
        pitch_mm=float(pitch_mm),
        min_feature_mm=float(feature_mm),
        coverage_expected=float(expected_cov),
        notes=list(notes),
    )


def _expected_coverage(
    src: np.ndarray, protect: np.ndarray, duty: float
) -> float:
    """理论覆盖率：保边区 100%、纹理区按占空比。"""
    if src.size == 0:
        return 0.0
    solid = int(np.count_nonzero(src & protect))
    textured = int(np.count_nonzero(src & ~protect))
    return (solid + duty * textured) / float(src.size)


def _validate_common(*, px_per_mm: float, pitch_mm: float, feature_mm: float, label: str) -> None:
    """三种纹理共用的参数校验。NaN / 0 / 负数都直接报错，不做"静默修正"。"""
    _require_positive("px_per_mm", px_per_mm)
    _require_positive("pitch_mm", pitch_mm)
    _require_positive(label, feature_mm)


# --------------------------------------------------------------------------
# 网点
# --------------------------------------------------------------------------


def apply_halftone(
    mask: np.ndarray,
    *,
    px_per_mm: float,
    pitch_mm: float,
    dot_mm: float,
    angle_deg: float = ANGLE_DEFAULT,
    min_dot_mm: float | None = None,
    min_gap_mm: float | None = None,
) -> TextureResult:
    """旋转网点（halftone）：按 ``pitch_mm`` 的旋转方阵排布直径 ``dot_mm`` 的圆点。

    参数
    ----
    px_per_mm : float
        画布分辨率（300dpi ≈ 11.811 px/mm）。
    pitch_mm, dot_mm : float
        网距与点径，来自 ``config.texture``。
    angle_deg : float
        网角，默认 45°。
    min_dot_mm : float | None
        最小可制造点径，默认取 ``config.validation.min_feature_mm``。
        点径小于它时**抬高**而不是丢弃（见下方注释）。
    min_gap_mm : float | None
        最小间隙，默认 0.20mm（``MIN_GAP_MM_DEFAULT``）；传 0 可关闭该检查。

    关于 `min_dot_mm` 的取舍（题目要求说明理由）
    --------------------------------------------
    一层网点里所有点的**设计直径是统一的**。所以"丢弃小于最小特征的点"在这里
    等于把整层纹理全部删掉：结果蒙版覆盖率归零，下游 ``pipeline`` 会抛
    ``EmptyMaskError``，等于这一层没产出。因此采用**抬高**（把点径提到下限）：
    网纹结构保留、每个点都可制造，代价是色调变深（覆盖率上升）。
    抬高后若连间隙都不满足，则由间隙检查退化成 ``texture_type="none"``，
    不会产出"看起来是网点、实际是实心"的假纹理。
    """
    src = _as_mask(mask)
    _validate_common(px_per_mm=px_per_mm, pitch_mm=pitch_mm, feature_mm=dot_mm, label="dot_mm")
    feature_eff = float(dot_mm)
    notes: list[str] = []

    if min_dot_mm is not None and feature_eff < float(min_dot_mm) - 1e-9:
        notes.append(
            f"点径 {dot_mm:.3f}mm 小于最小可制造特征 {float(min_dot_mm):.3f}mm，"
            f"已抬高到 {float(min_dot_mm):.3f}mm（丢弃会让整层网点消失）。"
        )
        feature_eff = float(min_dot_mm)

    if not src.any():
        return _none(src, pitch_mm=pitch_mm, feature_mm=feature_eff,
                     notes=["蒙版为空，无需纹理。"])

    # ---- 退化检查 1：点比间距大/相等 → 连成整片实心 ----
    if feature_eff >= float(pitch_mm) - 1e-9:
        msg = (f"网点直径 {feature_eff:.3f}mm ≥ 网距 {pitch_mm:.3f}mm，"
               f"网点会连成整片实心（糊死），已退回原蒙版、不做纹理。")
        logger.warning(msg)
        return _none(src, pitch_mm=pitch_mm, feature_mm=feature_eff, notes=[msg])

    # ---- 退化检查 2：间隙小于工艺下限 → 同样糊死 ----
    gap_mm = float(pitch_mm) - feature_eff
    gap_limit = MIN_GAP_MM_DEFAULT if min_gap_mm is None else float(min_gap_mm)
    if gap_limit > 0 and gap_mm < gap_limit - 1e-9:
        msg = (f"网点间隙 {gap_mm:.3f}mm 小于最小间隙 {gap_limit:.3f}mm："
               f"{feature_eff:.3f}mm 点 / {pitch_mm:.3f}mm 网距在 300dpi 下只剩很少像素，"
               f"丝印会连片、蚀刻也做不出来，已退回原蒙版。")
        logger.warning(msg)
        return _none(src, pitch_mm=pitch_mm, feature_mm=feature_eff, notes=[msg])

    # ---- 栅格化：像素内的面积覆盖率 ≥ 50% 才算落墨 ----
    pitch_px = _to_px(pitch_mm, px_per_mm)
    dot_px = _to_px(feature_eff, px_per_mm)
    grid_ink, iu, iv = _disk_ink(src.shape, angle_deg, pitch_px, dot_px / 2.0)

    protect_px = max(1.0, _to_px(feature_eff, px_per_mm) * 0.5,
                     pitch_px * EDGE_PROTECT_FACTOR)
    protect = _edge_protection(src, protect_px)
    ink = grid_ink | (src & protect)

    # 占空比：圆面积 / 格面积（子采样判定下与解析值一致）
    duty = min(1.0, float(np.pi) / 4.0 * (dot_px / pitch_px) ** 2)
    expected = _expected_coverage(src, protect, duty)

    return _finish(
        src,
        ink,
        texture_type="halftone",
        pitch_mm=pitch_mm,
        feature_mm=feature_eff,
        expected_cov=expected,
        dot_count=_count_cells(iu, iv, grid_ink & src),
        notes=notes,
    )


# --------------------------------------------------------------------------
# 平行排线 / 交叉排线
# --------------------------------------------------------------------------


def apply_lines(
    mask: np.ndarray,
    *,
    px_per_mm: float,
    pitch_mm: float,
    line_mm: float,
    angle_deg: float = ANGLE_DEFAULT,
    min_line_mm: float | None = None,
    min_gap_mm: float | None = None,
) -> TextureResult:
    """单方向平行排线（hatch）：沿 ``angle_deg`` 方向布线，线宽 ``line_mm``。

    铜层首选排线而不是网点：排线是连通的（不会变成孤岛铜），蚀刻时药水
    沿沟槽流动，比孤立圆点更稳定；丝印则更适合网点。
    """
    src = _as_mask(mask)
    _validate_common(px_per_mm=px_per_mm, pitch_mm=pitch_mm, feature_mm=line_mm, label="line_mm")
    feature_eff = float(line_mm)
    notes: list[str] = []

    if min_line_mm is not None and feature_eff < float(min_line_mm) - 1e-9:
        notes.append(
            f"线宽 {line_mm:.3f}mm 小于最小可制造特征 {float(min_line_mm):.3f}mm，"
            f"已抬高到 {float(min_line_mm):.3f}mm。"
        )
        feature_eff = float(min_line_mm)

    if not src.any():
        return _none(src, pitch_mm=pitch_mm, feature_mm=feature_eff,
                     notes=["蒙版为空，无需纹理。"])

    if feature_eff >= float(pitch_mm) - 1e-9:
        msg = (f"线宽 {feature_eff:.3f}mm ≥ 布线间距 {pitch_mm:.3f}mm，"
               f"排线会连成实心，已退回原蒙版。")
        logger.warning(msg)
        return _none(src, pitch_mm=pitch_mm, feature_mm=feature_eff, notes=[msg])

    gap_mm = float(pitch_mm) - feature_eff
    gap_limit = MIN_GAP_MM_DEFAULT if min_gap_mm is None else float(min_gap_mm)
    if gap_limit > 0 and gap_mm < gap_limit - 1e-9:
        msg = (f"排线间隙 {gap_mm:.3f}mm 小于最小间隙 {gap_limit:.3f}mm，"
               f"无法蚀刻/丝印出来，已退回原蒙版。")
        logger.warning(msg)
        return _none(src, pitch_mm=pitch_mm, feature_mm=feature_eff, notes=[msg])

    pitch_px = _to_px(pitch_mm, px_per_mm)
    line_px = _to_px(feature_eff, px_per_mm)
    grid_ink, _cv, iv = _band_ink(src.shape, angle_deg, pitch_px, line_px / 2.0)

    protect_px = max(1.0, _to_px(feature_eff, px_per_mm) * 0.5,
                     pitch_px * EDGE_PROTECT_FACTOR)
    protect = _edge_protection(src, protect_px)
    ink = grid_ink | (src & protect)

    duty = min(1.0, line_px / pitch_px)
    expected = _expected_coverage(src, protect, duty)

    return _finish(
        src,
        ink,
        texture_type="lines",
        pitch_mm=pitch_mm,
        feature_mm=feature_eff,
        expected_cov=expected,
        dot_count=int(np.unique(iv[grid_ink & src]).size) if grid_ink.any() else 0,
        notes=notes,
    )


def apply_crosshatch(
    mask: np.ndarray,
    *,
    px_per_mm: float,
    pitch_mm: float,
    line_mm: float,
    min_line_mm: float | None = None,
    min_gap_mm: float | None = None,
) -> TextureResult:
    """交叉排线：两组互相垂直的排线（+45° / -45°）叠加成菱形网格。

    优点是不依赖方向性（斜向构图不会被"顺纹"吃掉），缺点是占空比更高、
    交叉点会形成较多孤岛，故线宽通常取得比单方向排线更细。
    """
    src = _as_mask(mask)
    _validate_common(px_per_mm=px_per_mm, pitch_mm=pitch_mm, feature_mm=line_mm, label="line_mm")
    feature_eff = float(line_mm)
    notes: list[str] = []

    if min_line_mm is not None and feature_eff < float(min_line_mm) - 1e-9:
        notes.append(
            f"线宽 {line_mm:.3f}mm 小于最小可制造特征 {float(min_line_mm):.3f}mm，"
            f"已抬高到 {float(min_line_mm):.3f}mm。"
        )
        feature_eff = float(min_line_mm)

    if not src.any():
        return _none(src, pitch_mm=pitch_mm, feature_mm=feature_eff,
                     notes=["蒙版为空，无需纹理。"])

    if feature_eff >= float(pitch_mm) - 1e-9:
        msg = (f"线宽 {feature_eff:.3f}mm ≥ 网距 {pitch_mm:.3f}mm，"
               f"交叉排线会连成实心，已退回原蒙版。")
        logger.warning(msg)
        return _none(src, pitch_mm=pitch_mm, feature_mm=feature_eff, notes=[msg])

    gap_mm = float(pitch_mm) - feature_eff
    gap_limit = MIN_GAP_MM_DEFAULT if min_gap_mm is None else float(min_gap_mm)
    if gap_limit > 0 and gap_mm < gap_limit - 1e-9:
        msg = (f"交叉排线的间隙 {gap_mm:.3f}mm 小于最小间隙 {gap_limit:.3f}mm，"
               f"菱形孔会被蚀刻糊住，已退回原蒙版。")
        logger.warning(msg)
        return _none(src, pitch_mm=pitch_mm, feature_mm=feature_eff, notes=[msg])

    pitch_px = _to_px(pitch_mm, px_per_mm)
    line_px = _to_px(feature_eff, px_per_mm)
    grid_ink, cu, cv, iu, iv = _cross_ink(src.shape, ANGLE_DEFAULT, pitch_px, line_px / 2.0)

    protect_px = max(1.0, _to_px(feature_eff, px_per_mm) * 0.5,
                     pitch_px * EDGE_PROTECT_FACTOR)
    protect = _edge_protection(src, protect_px)
    ink = grid_ink | (src & protect)

    p = min(1.0, line_px / pitch_px)
    duty = min(1.0, 2.0 * p - p * p)          # 两组线并集的占空比
    expected = _expected_coverage(src, protect, duty)
    # 交叉点：两组排线都命中的像素（只用来数"节点"个数）
    half_w = np.float32(line_px / 2.0)
    crossings = (np.abs(cv) <= half_w) & (np.abs(cu) <= half_w) & src

    return _finish(
        src,
        ink,
        texture_type="crosshatch",
        pitch_mm=pitch_mm,
        feature_mm=feature_eff,
        expected_cov=expected,
        dot_count=_count_cells(iu, iv, crossings),
        notes=notes,
    )


def apply_hatch(
    mask: np.ndarray,
    *,
    px_per_mm: float,
    pitch_mm: float,
    line_mm: float,
) -> TextureResult:
    """排线的语义别名（默认 45° 单向）。

    单独保留这个名字，是因为 ``texture_for`` 对铜层要表达"排线"这个工艺意图，
    而不是"某某角度的线"；实现与 :func:`apply_lines` 完全相同。
    """
    return apply_lines(
        mask, px_per_mm=px_per_mm, pitch_mm=pitch_mm, line_mm=line_mm,
        angle_deg=ANGLE_DEFAULT,
    )


# --------------------------------------------------------------------------
# 质量兜底
# --------------------------------------------------------------------------


def _quality_problem(result: TextureResult) -> str | None:
    """返回 ``"solid"`` / ``"thin"`` / ``None``（正常）。

    "coverage 低于 40% 或高于 95%" 这两个阈值**只能按比例理解**：
    1.2mm 网距 / 0.5mm 点的标准工艺占空比只有约 19%，若按绝对覆盖率卡 40%，
       正常网点每次都会被判成不合格 —— 所以这里用
       "实际覆盖率 / 理论覆盖率" < 40% 判"被吃掉"，
       "实际覆盖率 / 原覆盖率" > 95% 判"没破开/糊死"。
    """
    if result.coverage_before <= 0:
        return None
    solid_ratio = result.coverage_after / result.coverage_before
    if solid_ratio >= DUTY_SOLID_RATIO:
        return "solid"
    if result.coverage_after <= 0.0:
        return "thin"
    if result.coverage_expected > 0:
        yield_ratio = result.coverage_after / result.coverage_expected
        if yield_ratio < DUTY_YIELD_MIN:
            return "thin"
    return None


def safe_apply(fn, mask: np.ndarray, **kw) -> TextureResult:
    """带兜底的纹理调用。

    判定见 :func:`_quality_problem`：糊死/没破开 → 放大网距重试一次；
    被吃掉 → 放大点径/线宽重试一次；仍不合格则**返回原蒙版**并标
    ``texture_type="none"``，绝不放一个工艺上不成立的纹理出去。

    ``fn`` 是 ``apply_halftone`` / ``apply_lines`` / ``apply_crosshatch``
    之一（任何签名为 ``fn(mask, **kw) -> TextureResult`` 的可调用对象都行）。
    """
    src = _as_mask(mask)
    first = fn(src, **kw)
    if first.texture_type == "none" or first.coverage_before <= 0:
        return first

    problem = _quality_problem(first)
    if problem is None:
        return first

    # ---- 重试一次：只放大一个参数，避免同时改两项后无法解释结果 ----
    retry_kw = dict(kw)
    pitch = float(retry_kw.get("pitch_mm", first.pitch_mm) or first.pitch_mm)
    if problem == "solid":
        retry_kw["pitch_mm"] = pitch * RETRY_FACTOR
        action = f"网距 {pitch:.3f}→{pitch * RETRY_FACTOR:.3f}mm"
    else:
        action_parts = []
        for key in ("dot_mm", "line_mm"):
            if key in retry_kw:
                old = float(retry_kw[key])
                new = min(old * RETRY_FACTOR, pitch * 0.7)
                retry_kw[key] = new
                action_parts.append(f"{key} {old:.3f}→{new:.3f}mm")
        action = "、".join(action_parts) or "特征尺寸"

    logger.warning(
        "纹理质量不合格（%s）：覆盖率 %.4f→%.4f（理论 %.4f），用 %s 重试一次。",
        "糊死/未破开" if problem == "solid" else "网点被吃掉",
        first.coverage_before, first.coverage_after, first.coverage_expected, action,
    )
    second = fn(src, **retry_kw)
    if second.texture_type != "none" and _quality_problem(second) is None:
        second.notes.append(f"首次纹理质量不合格（{action}），已自动重试并通过。")
        return second

    reason = ("网点糊死成实心" if problem == "solid" else "网点被细节吃掉")
    msg = (f"纹理重试后仍不合格（{reason}），已回退为原蒙版、texture_type=none；"
           f"覆盖率保持 {first.coverage_before:.4f}。")
    logger.warning(msg)
    return _none(
        src,
        pitch_mm=first.pitch_mm,
        feature_mm=first.min_feature_mm,
        notes=[msg, *first.notes],
    )


# --------------------------------------------------------------------------
# 按图层选策略
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class _TextureSettings:
    """从 Config 或 pipeline.PipelineOptions 里抽出的纹理参数（鸭子类型）。"""

    enabled: bool
    pitch_mm: float
    dot_mm: float
    layers: tuple[str, ...]
    min_feature_mm: float
    min_gap_mm: float


def _resolve_settings(config) -> _TextureSettings:
    """兼容两种调用方。

    * ``Config``：参数在 ``config.texture`` 下（workspace 里 CLI 走这条）。
    * ``pipeline.PipelineOptions``：参数是扁平字段（``texture_enabled`` 等），
      没有 ``texture.layers`` —— 此时不加白名单限制，按 kind 决定。
    """
    tex = getattr(config, "texture", None)
    if tex is not None:
        enabled = bool(getattr(tex, "enabled", True))
        pitch = float(getattr(tex, "halftone_pitch_mm", 1.2))
        dot = float(getattr(tex, "halftone_dot_mm", 0.5))
        raw_layers = getattr(tex, "layers", None)
        layers = tuple(str(x) for x in raw_layers) if raw_layers else ()
    else:
        enabled = bool(getattr(config, "texture_enabled", True))
        pitch = float(getattr(config, "halftone_pitch_mm", 1.2))
        dot = float(getattr(config, "halftone_dot_mm", 0.5))
        layers = ()

    validation = getattr(config, "validation", None)
    min_feature = float(getattr(validation, "min_feature_mm", 0.25)) if validation else 0.25
    min_gap = float(getattr(validation, "min_gap_mm", MIN_GAP_MM_DEFAULT)) if validation else MIN_GAP_MM_DEFAULT
    return _TextureSettings(
        enabled=enabled,
        pitch_mm=pitch,
        dot_mm=dot,
        layers=layers,
        min_feature_mm=min_feature,
        min_gap_mm=min_gap,
    )


def texture_for(layer_key: str, mask: np.ndarray, *, config, px_per_mm: float) -> TextureResult:
    """按 ``layer_specs`` 的 kind + ``config.texture`` 给某一层选纹理策略。

    * ``silkscreen``（white）→ 45° 旋转网点：油墨量可控、不糊版。
    * ``copper``（gold / red_purple）→ 45° 排线：铜保持连通、蚀刻均匀。
    * ``negative``（black_purple）→ **不加纹理**：它是"无铜"的布尔依据，
      本身不落层，给它打点只会让审阅图与实际铜层对不上（见 notes）。
    * 未在 ``layer_specs`` 里的键、``texture.enabled=false``、
      或不在 ``config.texture.layers`` 白名单里的层 → 原样返回 ``none``。
    """
    src = _as_mask(mask)
    spec = layer_specs.LAYER_SPECS.get(layer_key)
    settings = _resolve_settings(config)

    if spec is None:
        msg = f"图层 {layer_key!r} 不在 layer_specs 中，不做纹理。"
        logger.warning(msg)
        return _none(src, notes=[msg])
    if not settings.enabled:
        return _none(src, notes=["config.texture.enabled = false，跳过纹理。"])
    if settings.layers and layer_key not in settings.layers:
        return _none(src, notes=[f"图层 {layer_key} 不在 config.texture.layers 白名单中，跳过纹理。"])
    if not src.any():
        return _none(src, pitch_mm=settings.pitch_mm, notes=["蒙版为空，无需纹理。"])

    pitch = settings.pitch_mm
    kind = spec.kind
    strategy = TEXTURE_BY_KIND.get(kind, "none")

    if strategy == "halftone":
        dot = min(settings.dot_mm, pitch - settings.min_gap_mm)
        dot = max(settings.min_feature_mm, dot)
        return safe_apply(
            apply_halftone,
            src,
            px_per_mm=px_per_mm,
            pitch_mm=pitch,
            dot_mm=dot,
            angle_deg=ANGLE_DEFAULT,
            min_dot_mm=settings.min_feature_mm,
            min_gap_mm=settings.min_gap_mm,
        )

    if strategy == "lines":
        # 铜层排线取 45% 左右的占空比：既明显破开实心，又保证铜还连着、
        # 蚀刻后仍能读到原来的色调（低于 ~30% 的铜在工艺上很容易断线）。
        line = min(0.5 * pitch, max(settings.min_feature_mm, 0.45 * pitch))
        return safe_apply(
            apply_lines,
            src,
            px_per_mm=px_per_mm,
            pitch_mm=pitch,
            line_mm=line,
            angle_deg=ANGLE_DEFAULT,
            min_line_mm=settings.min_feature_mm,
            min_gap_mm=settings.min_gap_mm,
        )

    msg = (f"图层 {layer_key}（kind={kind}）是负空间/未知类型，纹理对它没有物理意义："
           f"无铜区无法靠加点变深，加了只会让审阅图与铜层不一致。")
    logger.info(msg)
    return _none(src, pitch_mm=pitch, notes=[msg])


__all__ = [
    "ANGLE_DEFAULT",
    "MIN_GAP_MM_DEFAULT",
    "TEXTURE_BY_KIND",
    "TextureResult",
    "apply_crosshatch",
    "apply_halftone",
    "apply_hatch",
    "apply_lines",
    "safe_apply",
    "texture_for",
]
