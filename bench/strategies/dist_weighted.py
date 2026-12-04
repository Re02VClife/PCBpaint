"""距离变换加权加粗：只把**细**的地方抬到目标线宽，粗的地方一个像素都不动。

为什么不是全局膨胀（``dilate_baseline``）
-----------------------------------------
全局膨胀对整张蒙版一视同仁地外扩 N 像素，三个后果都很要命：

* 细线只被抬到 ``N+1`` px，仍然低于丝印下限（1~2px 的碎线抬完还是细的）；
* 大色块、粗笔画跟着一起变胖——覆盖率失控、轮廓整体失真；
* 本来就窄的缝被两侧同时啃掉：手指、花瓣之间的分隔线就是这样没的。

真正想要的是"**不够宽的抬到够宽，够宽的一个像素都不动**"，这需要知道每个
位置的局部宽度，而不是一个全局常量。距离变换给的正是这个量。

算法（``apply`` 里按顺序五步）
------------------------------
1. **局部半宽**：``cv2.distanceTransform`` 给出每个前景像素到背景的距离。
   **只在骨架上取值**——骨架点的距离就是该处最大内切圆半径 ``r``，
   而色块边缘的距离值天然是 1（贴着边界），拿它判断会把每个色块都当成细线。
2. **细结构判据（关键一步）**：``r`` 小并不等于"这里有一条细线"——一条嵌在
   色块里的窄槽，它的骨架同样贴着两侧壁、``r`` 也小，但那是**缝**不是线。
   区分办法用形态学粒度：圆盘半径为 ``h`` 的开运算能覆盖到的材料，说明它
   周围有 ``≥2h`` 的实心区域，是"大块的边角/窄槽"；覆盖不到的才是真正的
   细结构。只有后者参与加粗（``_GAP_GUARD``）。
3. **骨架剪枝**：反复剥掉端点 ``_PRUNE_PX`` 次，剪掉 ≤3px 的短枝（凹角、
   圆盘接缝的毛刺）。在它们身上铺圆盘只会把凹角从一个位置推到另一个位置。
4. **按半宽补足**：``need = ceil(h - r)``，``r >= h`` 的点 ``need = 0``、完全
   不参与。新增材料 = 以各骨架点为圆心、半径为其 ``need`` 的圆盘之并
   （逐级实现：``need >= k`` 的点用半径 k 的圆盘膨胀一次再并起来）。
5. **（可选）1px 收尾**：``_POST_CLOSE_PX`` 设 1 时再补一次 1px 闭运算，填掉
   圆形接缝留下的 1px 窄缝。1px 在 542dpi 下是 0.047mm，板厂既印不出也蚀不出；
   但那些窄缝里也有画面本来就画的分隔线，所以默认**关**（=0），只留开关。

为什么这样能保住缝
------------------
两条粗结构之间的缝，两侧骨架点的 ``r`` 都很大、``need = 0``，一个像素也不会
往缝里长——这是与全局膨胀最本质的差别（膨胀会从两侧各啃掉 N 像素）。嵌在色块
里的窄槽由第 2 步的开运算判据挡掉：那里能放下半径 ``h`` 的圆盘，说明是实心
区域的边角，不是细线。

实测（``bench/evaluate.py --only dist_weighted,dilate_baseline``，
5 张图 × 3 个正空间层求均值，目标 0.35mm；基线 = 0.1mm 全局膨胀）
---------------------------------------------------------------------
| 策略 | 线宽 p10 | 线宽 p50 | 缝生还率 | 覆盖Δ | IoU |
|---|---|---|---|---|---|
| dilate_baseline | 0.087 | 0.476 | 0.224 | +0.0237 | 0.803 |
| dist_weighted | 0.136 | 0.435 | 0.628 | +0.0147 | 0.847 |

线宽 p10 抬到 1.56×，而**缝生还率是基线的 2.8×**（0.628 vs 0.224）、覆盖Δ 少花
38% 材料、IoU 反而更高。线宽 p50 比基线**低**（0.435 < 0.476）是好事：粗的地方
一个像素都没被推胖，中位数自然不涨——基线是"所有地方都变粗"换来的 p50。

把 ``_POST_CLOSE_PX`` 设成 1 会更激进：p10 0.193、p50 0.611、覆盖Δ +0.0179、
IoU 0.831，代价是缝生还率掉到 0.394（1px 窄缝被填平）。

已知局限
--------
* **线宽与缝天生对立**：要抬粗一条细线，材料只能往两边长，而两边往往就是
  缝的壁。窄缝两侧的楔形材料在骨架上贴着缝壁、半宽恒为 1px，所以"保缝"就
  等于放弃这些骨架点——这就是线宽 p10 停在 0.136mm 而不是目标 0.35mm 的
  根本原因（本方案的选择是：能抬的抬上去，抬不动的不硬来）。
* **宽度是量化的**：``2r-1`` 口径下相邻可达档位差 2px。542dpi 下 1px 线只能
  落到 7px（0.33mm）或 9px（0.42mm），0.35mm 落在两档之间，这里取更近的
  7px（低 6%）。要"绝不低于目标"把 ``_HALF_BIAS_PX`` 调到 0.5。
* **判据本身有代价**：``_GAP_GUARD`` 依赖"圆盘装不进去"来判断细结构，所以
  细线**接到大色块的那一小段**（长度 ≈ h）会被判成粗结构的边角而不加粗；
  密集细纹区域（头发丝、蕾丝）整片都判成"可覆盖"，基本不加粗——那里的
  线宽 p10 上不去，但正是这些地方一旦加粗就糊成一团。
* **窄于约 0.1mm 的缝仍会被填**（圆盘接缝的 1px 残留）。这类缝在工艺上本来
  就不存在，但视觉上确实是细节损失；``_POST_CLOSE_PX = 0`` 已经把这项损失
  压到最小。
* **层间会互相侵占**：本函数只看单层蒙版，不理会别的层。长出来的材料可能
  压到别的层的面积上，需要流水线在之后重做互斥裁决（pipeline 的 negative
  space 就是干这个的），否则会出现两层同时占同一块面积。
* **成本**：``skeletonize`` + ``distanceTransform`` + 一次开运算是主要开销，
  1152×1835 的蒙版单次约 0.45s，比全局膨胀（约 0.01s）慢一个数量级。
"""

from __future__ import annotations

import cv2
import numpy as np

__all__ = ["apply"]

#: 半宽口径（像素）：0 = 按真实半宽补足；0.5 = 按 ``2r-1`` 口径补足（绝不低于目标）
_HALF_BIAS_PX = 0.0

#: 骨架剪枝长度（像素）：≤ 这个长度的短枝视为凹角/接缝毛刺，不在上面铺圆盘
_PRUNE_PX = 3

#: 收尾闭运算半径（像素）：1 = 填掉 1px 窄缝/接缝（线宽 p10 更高，但会吃掉
#: 一部分窄缝）；0 = 完全不碰背景（窄缝存活率最高，默认）
_POST_CLOSE_PX = 0

#: 是否启用"嵌在色块里的窄槽"保护（见模块 docstring 第 2 步）
_GAP_GUARD = True

#: 单个骨架点最多外扩多少像素，兜住逐级膨胀的循环上限（正常目标只需 3~5）
_MAX_GROW_PX = 32

#: 目标线宽低于这个像素数就认为没有可做的事（<3px 时 2r-1 的分辨率失效）
_MIN_TARGET_PX = 3.0


def _disc(radius: int) -> np.ndarray:
    """半径 ``radius`` 的近似圆盘结构元（OpenCV 的椭圆核）。"""
    size = 2 * int(radius) + 1
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def _padded_opening(mask: np.ndarray, radius: int) -> np.ndarray:
    """带背景填充的开运算：结果 = 能装下半径 ``radius`` 圆盘的那部分材料。

    用来做形态学粒度判据：装得下 h 的圆盘 = 周围有 ≥2h 的实心区域（大色块的
    内部与边角）；装不下 = 细线。必须补背景再算——``cv2.morphologyEx`` 的
    默认边界会把画布外当"未知"，贴着画布边缘的粗区域会算不准。
    """

    pad = int(radius) + 1
    padded = np.pad(mask, ((pad, pad), (pad, pad)), mode="constant", constant_values=False)
    opened = cv2.morphologyEx(
        np.ascontiguousarray(padded).astype(np.uint8), cv2.MORPH_OPEN, _disc(radius)
    ) != 0
    return np.ascontiguousarray(opened[pad:-pad, pad:-pad])


def _padded_close(mask: np.ndarray, radius: int) -> np.ndarray:
    """带背景填充的闭运算：填掉半径 ``radius`` 的圆盘进不去的窄缝/针孔。

    闭运算是**扩张**的（结果 ⊇ 输入），不会丢材料。同样要补背景，理由同上。
    """

    if radius < 1 or not mask.any():
        return mask
    pad = int(radius) + 1
    padded = np.pad(mask, ((pad, pad), (pad, pad)), mode="constant", constant_values=False)
    closed = cv2.morphologyEx(padded.astype(np.uint8), cv2.MORPH_CLOSE, _disc(radius)) != 0
    return np.ascontiguousarray(closed[pad:-pad, pad:-pad])


def _medial_axis(binary: np.ndarray) -> np.ndarray:
    """蒙版的骨架（1px 宽的脊线），尽量与评测指标用同一个实现。

    优先 ``skimage.morphology.skeletonize``（``bench/evaluate.py`` 与
    ``vectorizer._min_width_px`` 量线宽时用的就是它，口径对齐才谈得上"把
    被量的那段抬上去"）；环境里没有 skimage 时退回 ``cv2.ximgproc.thinning``，
    再不行退回距离变换的 3×3 局部极大值（近似中轴，平台区会略胖，仅兜底）。
    """

    try:  # pragma: no cover - 依赖已安装，保留降级路径
        from skimage.morphology import skeletonize

        return np.asarray(skeletonize(binary), dtype=bool)
    except Exception:  # pragma: no cover
        pass

    try:  # pragma: no cover
        thinning = getattr(getattr(cv2, "ximgproc", None), "thinning", None)
        if thinning is not None:
            return thinning(binary.astype(np.uint8), cv2.THRESH_BINARY) != 0
    except Exception:  # pragma: no cover
        pass

    dist = cv2.distanceTransform(binary.astype(np.uint8), cv2.DIST_L2, 5)
    ridge = dist >= cv2.dilate(dist, np.ones((3, 3), np.uint8))
    return ridge & binary


def _prune(skeleton: np.ndarray, length: int) -> np.ndarray:
    """反复剥掉骨架端点 ``length`` 次，剪掉所有 ≤length 的短枝。

    凹角尖端会派生一条几像素的短枝（距离值 1~2），圆盘接缝也会派生同样的
    毛刺。它们不代表"这里有一条细线"，却会让算法在那儿铺一个大圆盘，把
    凹角从一个位置推到另一个位置——面积花掉、线宽没涨。剪掉更干净。
    """

    if length <= 0 or not skeleton.any():
        return skeleton
    kernel = np.ones((3, 3), np.uint8)
    kernel[1, 1] = 0
    pruned = skeleton
    for _ in range(int(length)):
        degree = cv2.filter2D(pruned.astype(np.uint8), -1, kernel, borderType=cv2.BORDER_CONSTANT)
        endpoints = pruned & (degree <= 1)
        if not endpoints.any():
            break
        pruned = pruned & ~endpoints
    return pruned


def _grow_by_need(need: np.ndarray) -> np.ndarray:
    """``need``（每个骨架点要补的半径）→ 这些圆盘的并集。

    逐级做：半径 ≥ k 的点用半径 k 的圆盘膨胀一次再并起来，等价于"每个点按
    自己的半径画圆盘"。层级只有几个、种子稀少，比逐点循环快几个数量级。
    """

    grown = np.zeros(need.shape, dtype=bool)
    largest = int(need.max()) if need.size else 0
    for radius in range(1, min(largest, _MAX_GROW_PX) + 1):
        seeds = (need >= radius).astype(np.uint8)
        if not seeds.any():  # 各点的高度不连续，中间层可能整层为空
            continue
        grown |= cv2.dilate(seeds, _disc(radius)) != 0
    return grown


def apply(mask: np.ndarray, px_per_mm: float, target_min_mm: float) -> np.ndarray:
    """把细于 ``target_min_mm`` 的地方补到目标宽度，其余部分原样保留。

    参数
    ----
    mask
        ``(H, W)`` bool 蒙版，``True`` = 该处有材料。**空蒙版原样返回**
        （不抛异常、不返回空的新数组）。
    px_per_mm
        像素密度（542dpi ≈ 21.34 px/mm）。
    target_min_mm
        期望的最小线宽（mm）。

    返回
    ----
    ``(H, W)`` bool，形状与 ``mask`` 相同，且是原蒙版的**超集**
    （只加材料、不删材料）。落点与目标的偏差见模块 docstring 的"已知局限"。
    """

    binary = np.asarray(mask)
    if binary.ndim != 2 or binary.size == 0 or not binary.any():
        return mask  # 空蒙版 / 非法形状：原样返回，不崩

    try:
        scale = float(px_per_mm)
        target_px = float(target_min_mm) * scale
    except (TypeError, ValueError):
        return mask
    if not np.isfinite(scale) or scale <= 0.0 or not np.isfinite(target_px):
        return mask
    if target_px < _MIN_TARGET_PX:
        return mask  # 目标比像素还小，加粗没有意义

    binary = binary.astype(bool, copy=False)
    half_target = target_px * 0.5 + _HALF_BIAS_PX

    # 1) 局部半宽：只在中轴（骨架）上取值，色块边缘的小距离值不参与
    dist = cv2.distanceTransform(binary.astype(np.uint8), cv2.DIST_L2, 5)

    # 2) 细结构判据：装得下半径 h 圆盘的材料是"大块"，它的边角与窄槽不加粗
    skeleton = _prune(_medial_axis(binary), _PRUNE_PX)
    if _GAP_GUARD:
        thick = _padded_opening(binary, max(1, int(round(half_target))))
        skeleton = skeleton & ~thick
    if not skeleton.any():  # 全是粗结构 / 蒙版太小：没有可抬的东西
        return binary.copy()

    # 3) 每个骨架点还差多少：r 已经够粗的点 need = 0，一个像素都不动
    need = np.zeros(binary.shape, dtype=np.int32)
    shortage = np.ceil(half_target - dist[skeleton])
    need[skeleton] = np.clip(shortage, 0, _MAX_GROW_PX).astype(np.int32)
    if not need.any():  # 已经全部够粗
        return binary.copy()

    # 4) 圆盘之并；5) 需要时再补一次 1px 收尾，填掉圆形接缝留下的窄缝
    grown = binary | _grow_by_need(need)
    return _padded_close(grown, _POST_CLOSE_PX) if _POST_CLOSE_PX > 0 else grown
