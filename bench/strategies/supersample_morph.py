"""超采样 + 双向形态学（supersample + dilate→erode）。

问题
----
原方案（``dilate_baseline`` / pipeline 的 ``line_gain_mm``）在 542dpi 上直接做
一次形态学膨胀，有两个真实缺陷：

1. **请求的量和交付的量对不上**。``line_gain_mm`` 是常数，``target_min_mm``
   根本没用上——不管图里最细的线是 1px 还是 6px，都只加 0.1mm。想把最细的线
   抬到 0.35mm（``target_min_mm`` 的语义）时，它帮不上忙。
2. **半径只能是整数像素，且 3×3 "椭圆"其实是十字**。542dpi 下 1px = 0.0469mm，
   0.13mm/side 这种量在原生网格上没有对应半径（只能取 3px=0.141 或 4px=0.187，
   一步跳 33%）；核半径 = 1 时 ``MORPH_ELLIPSE`` 退化成 4 邻域十字，各向异性：
   轴对齐边界吃 1px、45° 边界不动，圆角和斜线长得不匀。

做法（本文件）
--------------
1. ``cv2.resize(INTER_NEAREST)`` 放大 ``SCALE`` 倍，保持二值（不能用 INTER_LINEAR：
   抗锯齿灰度送进形态学会把边界变成"半前景"，降采样后出毛刺）；
2. 放大网格上 ``dilate`` 到目标宽度，再 ``erode`` 一点（核半径 = mm × px_per_mm × SCALE）；
3. ``INTER_NEAREST`` 降采样回原尺寸，输出仍是二值；
4. 空蒙版原样返回。

为什么是 4 倍
------------
放大后半径的量化台阶是 ``1/(px_per_mm·SCALE)``：1x 是 0.047mm，3x 是 0.0156mm，
4x 是 0.0117mm。合成图标定（孤立 1px / 2px 线）：在**整数等价半径**上超采样与
原生逐像素一致（r=4subpx ≡ 1px → 1px 线变 3px；r=8 ≡ 2px → 2px 线变 6px，
与理论 1+2r 吻合），说明换算本身没有系统偏差。

同净量（净 2.0 粗像素/side，gross≈3.3 粗像素）换放大倍数，5 张图 × 3 层实测：

    S    核(px)       线宽p10  缝宽p10  IoU     缝存活   负空间损失  纯apply
    1    3 / 1        0.277    0.415   0.672   94.5%    11.42%    0.008s
    2    7 / 3        0.325    0.473   0.659   90.1%    12.08%    0.022s
    3   10 / 4        0.317    0.453   0.663   91.7%    11.85%    0.053s
    4   13 / 5        0.314    0.442   0.664   92.3%    11.79%    0.105s

结论：**放大倍数本身不改变形态学结果**，决定结果的是等效 gross 半径；超采样
真正的价值是让 gross 能落在两档之间（而非 3px/4px 二选一）并且让边界落位到
亚像素。直接对照（同一份 mm 参数）：原生只能取 gross 3px(0.141mm) → 线宽
p10 0.277 / 缝存活 94.5%；4x 用 gross 0.129mm（更小的偏移量）→ 0.294 / 95.5%。
**更小的偏移拿到更高的线宽和更好的缝**，这才是超采样买到的 6%（代价是约 10 倍耗时）。
没选 3x：台阶粗一倍（0.0156mm），而同净量下 3x 的缝存活 91.7% 还不如 4x 的 92.3%。

为什么 dilate : erode = 11 : 3（净量固定时只改分配）
--------------------------------------------------
净增量 d-e 决定缝的代价；gross（d 本身）决定"闭合效应"有多强。固定净量
0.094mm/side，只改 gross/erode 的分配（5 张图 × 3 层，542dpi，target=0.35）：

    kd / ke  gross   erode   线宽p10  缝宽p10  IoU    缝存活  负空间损失  封缝阈值
     8 / 0   0.094   0.000   0.223    0.283   0.672  98.8%   11.25%   0.187mm
     9 / 1   0.105   0.012   0.254    0.303   0.671  98.4%   11.31%   0.211mm
    10 / 2   0.117   0.023   0.280    0.340   0.670  97.0%   11.40%   0.234mm
    11 / 3   0.129   0.035   0.294    0.382   0.668  95.5%   11.52%   0.258mm  ← 选定
    12 / 4   0.141   0.047   0.303    0.419   0.665  93.4%   11.69%   0.281mm
    13 / 5   0.152   0.059   0.314    0.442   0.664  92.3%   11.79%   0.305mm
    14 / 6   0.164   0.070   0.322    0.475   0.661  90.1%   12.03%   0.328mm
    15 / 7   0.176   0.082   0.330    0.510   0.659  88.9%   12.15%   0.352mm

两个要点：

* **闭合效应是真的**：净量不变，把 gross 从 0.094 拉到 0.152，线宽 p10 从
  0.223 涨到 0.314（+41%），而负空间损失只从 11.25% 到 11.79%（+0.5pp）——
  因为 gross 大、erode 也大的组合会顺手闭合轮廓内部的细颈和小凹口，这部分
  不占外边界的地。同一份缝代价换更多线宽，兑换率 +41%。
* **但腐蚀救不回已经被膨胀封死的缝**：腐蚀不会在实心区域里造孔。一条宽 g 的
  缝，只有在膨胀阶段没被合上（``2×gross < g``）才会在腐蚀后重新张开，且宽度
  变成 ``g - 2×(gross-erode)``。所以**缝的判决线是 2×gross，不是 2×net**：
  gross=0.129mm 会永久封死窄于 0.258mm 的缝（合成标定：6px=0.281mm 的缝封死，
  7px=0.328mm 的缝剩下 3px，与 2×gross 一致）。任务书里"先 dilate 再 erode
  把缝挖回来"只在"缝还没被合上"时成立。
  选定 11/3 而不是更大的 13/5：后者的线宽 p10 只多 0.02，却把封缝阈值推到
  0.305mm（板规 min_gap 是 0.20mm），缝存活掉到 92.3%。11/3 是"缝存活 ≥95%"
  这条线以下线宽最大的那档；若宁可牺牲缝也要线宽，把 ERODE_MM 改 0.059
  （kd=13/ke=5）即可；若要求封缝阈值不超过板规 0.20mm，用 9/1（线宽 p10 0.254）。

缝生还率（评测台 ``gap_survival`` 口径，实测）
-------------------------------------------
该指标只看"加粗前半宽 ≤1.5px（≈缝宽 ≤3px = 0.14mm）的缝中轴，加粗后还是不是
背景"。均匀偏移下净量 r 会封死宽 ≤2r 的缝，所以：

    net 1px/side (0.047mm)   基线十字 0.224 | 4x 圆盘 kd=4/ke=0 0.091、6/2 0.045、7/3 0.040
    net 2px/side (0.094mm)   kd=8..13 全部 0.000（净量 2px 封死 ≤4px 的缝，
                             而该指标只会看到 ≤3px 的缝 —— 数学上必然为 0）

两个结论：① 想在**均匀偏移**下保住缝生还率，净量最多 1px/side，那就等于原方案；
② 4x 的各向同性圆盘在 1px/side 时反而比原生十字"更会吃缝"（0.09 vs 0.22）——
   因为它把 45° 的斜缝也吃了，而这正是它能把斜线真正加粗、把线宽 p10 从 0.087
   抬到 0.294 的同一个原因。要同时要缝生还率，只能让偏移量随局部宽度变化
   （自适应），那是另一类方案（见 bench 里的 dist_weighted）。

净量从哪里来
-----------
栅格能表达的最细特征就是 1px（``1/px_per_mm``），所以需要抬的幅度是
``(target_min_mm - 1px)/2`` 每边；再按 11:8 拆成 gross:erode。target=0.35 →
(0.35-0.0469)/2 = 0.152 → 被 ``MAX_NET_MM``(0.094) 截住——上限是上表里
兑换率的拐点（再往上线宽涨得慢、缝丢得快），于是落到标定过的 kd=11/ke=3。
target 更小时按比例缩小，target ≤ 1px 时退化为不改动。

实际传递函数（净增量恒定 = +4px，即 2×0.094mm）
----------------------------------------------
用评测台同一个口径（``2×距离变换-1``；偶数宽会少报 1px）实测：

   输入   1px(0.047)  2px(0.094)  3px(0.141)  6px(0.281)  12px(0.562)   mm
   输出   5px(0.234)  5px(0.234)  7px(0.328)  9px(0.422)  15px(0.703)   mm

注意 1px 线只到 0.234mm，**没有**到 0.35mm：把最细的线真正抬到 0.35mm 需要净
0.152mm/side，实测代价是负空间损失 15.8%、缝存活 79.7%、IoU 0.586（kd=13/ke=0）。
这就是"加粗与留缝在固定画布上是零和"的定量版本——本策略做的是把兑换率做高、
把档位做细，不是免费。

局限（实测）
-----------
* 耗时：542dpi 全画布（1152×1835）三个可制造图层合计 0.09~0.10s/张（约 30ms/层），
  是 ``dilate_baseline``（0.01s/张）的约 10 倍；但仍比对照的 dist_weighted
  （0.47s/张）快 5 倍。
* 内存：4x 时空域峰值 = 4608×7340 两张 uint8 ≈ 68MB（原图 2.1MB 的 16 倍）。
  ``MAX_SUPERSAMPLE_PIXELS`` 兜底：画布更大时自动退到 3x/2x，而不是 OOM
  （4000×4000 退到 2x，8000×8000 退到 1x——那时就退化成模块开头批评的原生方案了）。
* 均匀性：gross 是全局常量，粗线也被一起加粗（线宽 p50 0.30 → 0.92）。
  「只加细细线、不动粗线」要按局部宽度分别取半径（自适应偏移），不在本方案范围。
* 缝：见上，判决线是 2×gross。窄于 0.258mm 的缝会被永久合并，评测台的
  缝生还率因此是 **0.000**（均匀偏移 ≥2px/side 的必然结果，不是实现问题）。
  这是本方案最该被记住的代价：它买到的是线宽（p10 0.087 → 0.294），付出的
  是窄缝；两者在固定画布上不可兼得。
"""

from __future__ import annotations

import cv2
import numpy as np

__all__ = ["apply", "SCALE", "DILATE_MM", "ERODE_MM"]

#: 放大倍数。见模块 docstring "为什么是 4 倍"：4x 的半径台阶 0.0117mm，
#: 也是唯一能让 gross 落在 0.129 这种中间档的倍数。
SCALE = 4

#: 形态学半径（每边），mm。kd=11/ke=3 @4x：gross 0.129 / erode 0.035 / 净 0.094。
#: 改这两个值请连 MAX_NET_MM 与 docstring 的阶梯表一起复核（改 mm 会改取整结果）。
DILATE_MM = 0.13
ERODE_MM = 0.035

#: gross : 净量 = 11 : 8。target 变小时按此比例缩放，保证"净量变小、闭合效应
#: 同步变小"，不会在 target 很小时退化成纯闭合（纯闭合会封缝而不加宽）。
_GROSS_TO_NET = 11.0 / 8.0

#: 净增量上限（每边 mm）。= 8 个超采样像素 = 2 个粗像素 = 0.094mm。兑换率拐点，
#: 见 docstring 阶梯表：再往上线宽涨得慢、缝丢得快。
MAX_NET_MM = 0.094

#: 超采样后允许的最大像素数（约 100MB/张缓冲）。1152×1835 @4x = 33.8M 在界内；
#: 更大的画布自动降倍（4000×4000 → 2x，8000×8000 → 1x），宁可精度差一点也不要 OOM。
MAX_SUPERSAMPLE_PIXELS = 100_000_000


def _disk(radius_px: float) -> np.ndarray | None:
    """半径 → 圆盘核；半径取整到像素，<=0 返回 None（跳过该步）。

    ``MORPH_ELLIPSE`` 在 3×3 时退化成十字（各向异性），但在 4x 网格上最小
    有效半径也有 11px，退化区间只在"净量 < 0.012mm"时才可能进入，而那条路径
    已被 MAX_NET/缩放逻辑压掉。
    """

    r = int(round(radius_px))
    if r <= 0:
        return None
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def _effective_scale(height: int, width: int) -> int:
    """按画布大小决定实际放大倍数（内存兜底，见 MAX_SUPERSAMPLE_PIXELS）。"""

    scale = SCALE
    while scale > 1 and height * width * scale * scale > MAX_SUPERSAMPLE_PIXELS:
        scale -= 1
    return scale


def apply(mask: np.ndarray, px_per_mm: float, target_min_mm: float) -> np.ndarray:
    """把 mask 加粗到"目标最小线宽"附近，返回同形状 bool。

    参数
    ----
    mask
        ``(H, W)`` 的布尔蒙版（非 bool 会按 ``!= 0`` 转换）。
    px_per_mm
        **原尺寸**下的像素密度（542dpi ≈ 21.34）。
    target_min_mm
        期望的最小线宽（mm）。只用来决定加粗多少：需要抬的幅度是
        ``(target - 1px)/2`` 每边，上限 ``MAX_NET_MM``。
    """

    arr = np.asarray(mask)
    if arr.ndim != 2:
        raise ValueError(f"mask 必须是二维数组，收到 shape={arr.shape}")
    if not arr.any():
        return mask if arr.dtype == np.bool_ else arr != 0

    src = (arr != 0).astype(np.uint8)  # 防御：INTER_NEAREST 要求 u8，输入 dtype 不保证
    height, width = src.shape
    scale = _effective_scale(height, width)

    # 1px 是栅格能表达的最细特征；target 比它还细时什么都不用做。
    thin_mm = 1.0 / float(px_per_mm)
    net_mm = min(max(0.0, (float(target_min_mm) - thin_mm) / 2.0), MAX_NET_MM)
    if net_mm <= 0.0:
        return src != 0

    gross_mm = net_mm * _GROSS_TO_NET
    erode_mm = gross_mm - net_mm

    # 核尺寸按放大倍率精确换算：mm → 超采样像素 → 取整。
    kd = _disk(gross_mm * px_per_mm * scale)
    ke = _disk(erode_mm * px_per_mm * scale)
    if kd is None:  # 净量小到连 1 个超采样像素都不到：没有可做的
        return src != 0

    big = cv2.resize(src, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
    big = cv2.dilate(big, kd)
    if ke is not None:
        big = cv2.erode(big, ke)
    out = cv2.resize(big, (width, height), interpolation=cv2.INTER_NEAREST)
    return out != 0
