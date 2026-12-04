"""骨架重建加粗：从**中线**重画蒙版，而不是对整张蒙版统一膨胀。

问题（``dilate_baseline``／``pipeline`` 现做法）
-----------------------------------------------
全局形态学膨胀对每个像素一视同仁地外扩 N 像素，于是：
细线只被抬到 ``w + 2N``（常常仍低于制造下限），大色块、粗笔画跟着一起变胖
（覆盖率失控、轮廓失真），本来就窄的缝被两侧同时啃掉——手指、花瓣之间的
分隔线就是这样消失的。

本方案的核心
------------
1. ``skimage.morphology.skeletonize`` 取蒙版的中线（骨架）；
2. 在**每个骨架点**上画一个半径 = 目标半宽 ``h`` 的圆盘，这些圆盘的并集
   就是重建结果；再与原蒙版取并（``mask | ⋃disk``）。
3. 粗的地方因此**一个像素都不会变**：若骨架点处的局部半宽 ``r >= h``，
   半径 ``h`` 的圆盘必然整个落在原蒙版里（``r`` 的定义就是"以该点为圆心、
   完全落在蒙版内的最大圆盘半径"），取并等于什么都没加。等价的写法是
   "每个骨架点画半径 ``max(h, r)`` 的圆盘"，也就是用距离变换反算每个骨架
   点应有的半径——两种写法结果逐像素相同，本文件采用前者（一次 ``dilate``，
   快一个数量级）。

大色块为什么不退化（本方案的关键）
----------------------------------
朴素的"骨架 + 固定线宽"会把实心块啃成一根树干，因为重建时**丢了**块内部
的半径信息。上面的第 3 条正是解药：块越粗，其骨架点上的 ``r`` 越大
（``r >= h`` 时加出来的是空集），所以大块、粗笔画被**精确保留**，被重画的
只有 ``r < h`` 的细部。这一点不是调参调出来的，是构造上的恒等式：

    mask ∪ ⋃_{s∈骨架} disk(s, h)  ==  mask ∪ ⋃_{s∈骨架} disk(s, max(h, r_s))

右边是"用距离变换反算每点半径"的写法，左边是本文件的实际实现。

已知局限
--------
* 缝不会被本方案额外保护：细线两侧若本来就只有 2~4px 的缝，把线抬到目标
  宽度仍会把缝吃掉。这是"加粗"本身的零和性，不是实现缺陷；``_GAP_KEEP_FRAC``
  提供了可选的缝隙保护（见下），但那样绝大多数细线就抬不到目标宽度了。
* 尖端与粗细变化会丢：细线的圆头、锐角会被半径 ``h`` 的圆盘抹圆。
* 孤立噪点（1~2px 的量化碎屑）默认**不放大**（见 ``_MIN_COMPONENT_MM2``）。
* 线宽只能落在奇数像素上：542dpi 下相邻档差 2px ≈ 0.094mm，目标 0.35mm 会
  落到 9px ≈ 0.422mm（宁可超一档，也不留一条刚好不够的线）。

实测（bench: 5 图 × 3 层，target 0.35mm，全部为 ``evaluate.py`` 的均值口径）
--------------------------------------------------------------------------
========================  ========  ========  ========  ========  =======
配置                      线宽 p10  线宽 p50  缝宽 p10  覆盖Δ     IoU
========================  ========  ========  ========  ========  =======
``dilate_baseline``       0.087     0.476     0.212     +0.0237   0.803
本文件（默认，碎屑不放大）    0.171     0.627     0.179     +0.0312   0.751
本文件 + ``_MIN_COMPONENT_MM2=0``（碎屑也放大）
                          0.290     0.634     0.319     +0.0502   0.650
本文件 + 摘除碎屑（对照口径：面积 < 45px² 的连通块直接丢弃）
                          0.343     0.670     0.471     +0.0292   0.728
========================  ========  ========  ========  ========  =======

"大块原样保留"是可验证的，不是估计：对 200×200 的实心方块、80px 宽的长条，
本方案新增像素数都是 **0**。
"""

from __future__ import annotations

import cv2
import numpy as np

__all__ = ["apply"]

#: 目标线宽低于这个像素数就认为"没有可做的事"（``2r-1`` 在 <3px 时已无分辨率）
_MIN_TARGET_PX = 3.0

#: 单个骨架点最多外扩多少像素（防御异常输入：目标宽得离谱时也不至于卡死）
_MAX_RADIUS_PX = 64.0

#: 额外的线宽余量（像素）。0 = 恰好落在目标档位；见 :func:`_target_half_px`
_SAFETY_PX = 0.0

#: 参与重建的最小连通块面积（mm²）。小于它的连通块**原样保留、不放大**。
#:
#: 为什么需要它：542dpi 的量化结果里有大量 1~2px 的孤立碎屑（抗锯齿边、
#: 相邻色块的边缘像素）。把它们也放大到目标线宽，会得到一堆直径 ``2h`` 的
#: 圆点——面积刚好落在 pipeline 自己的 ``min_island_mm2=0.1`` 附近，等于
#: 用"指标虚高"换覆盖率：bench 上 ``线宽 p10`` 从 0.17 涨到 0.29，但真实
#: 板子上这些点要么被下游 ``min_island`` 滤掉、要么变成随机麻点。
#:
#: 0.1 与 ``config.yaml: validation.min_island_mm2`` 取值一致：**不参与重建
#: 的碎屑，正是最终不会出现在板子上的那些**。设成 0 可以关掉这个策略，
#: 得到"碎屑也放大"的对照数字。
_MIN_COMPONENT_MM2 = 0.1

#: 缝隙保护系数（0 = 关闭）。>0 时，背景像素只有在"留给这条缝的余量还够"
#: 时才会被填充，见 :func:`_gap_allow_mask`。
#:
#: 实测（bench 5 图 × 3 层，target 0.35mm，含碎屑放大的配置下）：
#: ``0`` → 线宽 p10 0.290 / IoU 0.650；``0.25`` → 0.054 / 0.858；
#: ``0.5`` → 0.054 / 0.900。真正的原因不是参数没调好：这批线稿的
#: **每条细节边界附近 2~3px 内都有一条窄缝的中轴**（线稿本质上就是
#: "细线 + 细缝"交替），任何"不许吃缝"的判据都会把加粗一起禁掉。
#: 所以默认关闭，把它作为"宁可不达标也不毁图"的可选档位。
_GAP_KEEP_FRAC = 0.0


def _disk(radius: float) -> np.ndarray:
    """半径 ``radius`` 的圆盘结构元（整数偏移，``|v| <= radius``）。"""
    k = int(np.ceil(max(radius, 0.0)))
    yy, xx = np.mgrid[-k : k + 1, -k : k + 1]
    return ((xx * xx + yy * yy) <= radius * radius + 1e-9).astype(np.uint8)


def _target_half_px(px_per_mm: float, target_min_mm: float) -> float:
    """目标半宽（像素）。

    ``+1`` 是为了对齐评测口径 ``width = 2*r - 1``（见
    ``bench/evaluate.py::_width_percentiles``）：画半径 ``h`` 的圆盘后，重建
    出来的线在骨架上量到的 ``r`` 约为 ``h``，于是 ``2h - 1 == target_px``，
    也就是**量出来的线宽恰好等于目标**，而不是差一档。
    """
    target_px = float(target_min_mm) * float(px_per_mm)
    return float(min((target_px + 1.0) / 2.0 + _SAFETY_PX, _MAX_RADIUS_PX))


def _gap_allow_mask(mask: np.ndarray, h: float, keep: float) -> np.ndarray:
    """哪些背景像素允许被填（缝隙保护的判据）。

    做法：先取**背景**的中线（缝的中轴），再把每个背景像素映射到离它最近的
    中轴点，取那一点的 ``bd`` 作为"这条缝的半宽 ``g``"。前景里凹进去的缝、
    两块铜之间的窄通道都有各自的 ``g``；而孤立细线旁边的开阔背景 ``g`` 很大，
    于是不会限制它的正常加粗。

    允许填充的条件是 ``bd <= g - keep``：从两侧各吃掉 ``keep`` 的余量之后，
    缝中线附近的 ``keep`` 宽度仍保留在原蒙版之外。
    """

    bd = cv2.distanceTransform((~mask).astype(np.uint8), cv2.DIST_L2, 5).astype(np.float32)
    bg = ~mask
    bg_skel = _skeletonize(bg)
    if not bg_skel.any():
        return np.ones(mask.shape, dtype=bool)

    _, labels = cv2.distanceTransformWithLabels(
        (~bg_skel).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL
    )
    # DIST_LABEL_PIXEL：每个零像素一个从 1 开始的编号（行优先），0 表示"无归属"
    flat_idx = np.flatnonzero(bg_skel)
    lut = np.zeros(flat_idx.size + 1, dtype=np.float32)
    lut[1:] = bd.reshape(-1)[flat_idx]
    lab = labels.astype(np.int64).ravel()
    local_g = np.full(lab.size, np.inf, dtype=np.float32)
    ok = (lab >= 1) & (lab <= flat_idx.size)
    local_g[ok] = lut[lab[ok]]

    allow_bg = bd.ravel() <= np.maximum(0.0, local_g - np.float32(keep))
    return (allow_bg.reshape(mask.shape)) | mask


def _skeletonize(binary: np.ndarray) -> np.ndarray:
    """骨架化（惰性导入：skimage 首次导入约 1 秒，别拖慢模块载入）。"""
    from skimage.morphology import skeletonize

    return np.asarray(skeletonize(binary), dtype=bool)


def _rebuildable(mask: np.ndarray, min_area_px: float) -> np.ndarray:
    """筛出"值得重建"的连通块：面积 >= ``min_area_px`` 的那些。

    小碎屑不删也不放大——原样留在结果里（本函数只用来决定**重建的区域**，
    最终输出始终是 ``mask | 重建结果``，所以永远不丢内容）。
    """

    if min_area_px <= 0:
        return mask
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        mask.astype(np.uint8), connectivity=8
    )
    if count <= 1:
        return mask
    keep = np.zeros(count, dtype=bool)
    keep[np.arange(count)] = stats[:, cv2.CC_STAT_AREA] >= min_area_px
    keep[0] = False  # 0 号是背景
    return keep[labels]


def apply(mask: np.ndarray, px_per_mm: float, target_min_mm: float) -> np.ndarray:
    """把细于 ``target_min_mm`` 的结构抬到该宽度；已达标的区域原样保留。

    参数
    ----
    mask
        ``(H, W)`` bool 蒙版，``True`` = 该处有材料。空蒙版原样返回。
    px_per_mm
        像素密度（542dpi ≈ 21.34 px/mm）。
    target_min_mm
        期望的最小线宽（mm）。

    返回
    ----
    ``(H, W)`` bool，形状与 ``mask`` 相同，且是原蒙版的**超集**（只加不减）；
    面积小于 ``_MIN_COMPONENT_MM2`` 的孤立碎屑原样保留。
    """

    binary = np.asarray(mask)
    if binary.ndim != 2 or binary.size == 0 or not binary.any():
        return mask

    try:
        scale = float(px_per_mm)
        target_px = float(target_min_mm) * scale
    except (TypeError, ValueError):
        return mask
    if not np.isfinite(scale) or scale <= 0 or not np.isfinite(target_px):
        return mask
    if target_px < _MIN_TARGET_PX:
        return mask  # 目标比像素还小，加粗没有意义

    binary = binary.astype(bool, copy=False)
    h = _target_half_px(scale, target_min_mm)

    subject = _rebuildable(binary, _MIN_COMPONENT_MM2 * scale * scale)
    if not subject.any():
        return binary
    skeleton = _skeletonize(subject)
    if not skeleton.any():  # 理论上不会发生；保险起见原样返回
        return binary

    rebuilt = cv2.dilate(skeleton.astype(np.uint8), _disk(h)) != 0
    if _GAP_KEEP_FRAC > 0:
        rebuilt &= _gap_allow_mask(binary, h, _GAP_KEEP_FRAC * h)
    return binary | rebuilt
