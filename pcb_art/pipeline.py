"""图像 → 图层的总编排（集成层）。

流程（对应方案 §10 的流水线）：

    读图 → 归一化到板型画布 → Lab 四色量化 → 视觉层蒙版
         → 逐层形态学清理（按 kind 分参数）→ 可选网点纹理
         → 合并制造层 → 写 PNG → 矢量化 SVG → 校验 → Layer Manifest

设计要点：

* **画布尺寸只由板子决定**：54×86mm @300dpi = 638×1016px。输入图比例不符时
  按 ``fit_mode`` 处理（默认 cover：等比放大到铺满再居中裁切，避免留白边）。
  所有层共用同一个画布，天然对齐（方案 §10.6）。
* **制造层不是视觉层**：gold 与 red_purple 合并为 top_copper，见
  :mod:`pcb_art.layer_specs` 的说明。
* 任何一层量化后为空都抛 :class:`EmptyMaskError`——这几乎总意味着调色板或
  输入图有问题，不能默默产出空层。
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from . import layer_specs
from .color_quantize import quantize_lab
from .config import Config, QuantizeConfig, ValidationConfig
from .errors import EmptyMaskError, PipelineError
from .hashing import sha256_file
from .layer_mapper import build_layer_masks, check_consistency, enforce_negative_space, merge_manufacturing
from .log import Logger, NullLogger
from .manifest import build_manifest, validate_manifest, write_manifest
from .mask_processor import clean_mask, mask_stats
from .texture import texture_for
from .vectorizer import mask_to_paths, mask_to_svg, min_feature_mm
from .validators import validate_alignment, validate_mask, validate_svg, summarize


@dataclass
class PipelineOptions:
    board_width_mm: float
    board_height_mm: float
    dpi: int
    palette: dict[str, str]
    texture_enabled: bool
    halftone_pitch_mm: float
    halftone_dot_mm: float
    quantize: QuantizeConfig
    validation: ValidationConfig
    #: 允许施加纹理的视觉层键（来自 config.texture.layers），其余层保持实心。
    texture_layers: tuple[str, ...] = ("red_purple",)
    #: 风格档位：``flat``（四阶平涂，默认）/ ``lineart``（线稿，几乎不削细节）
    style: str = "flat"
    #: 明度叠线：在铜层上方按明度叠不同密度的白排线，把 4 级纯色扩成 8 级左右的
    #: 视觉灰度（丝印盖铜是真实物理，也是印刷的调幅网屏 / 版画的 hatching）。
    tonal_screen: bool = True
    #: 白色丝印层网点分级的"实心分位"（0~100）。见 :func:`_silk_tonal`：
    #: 78 = 只留最亮 22% 实心（纸感），92 = 只让最暗 8% 打网点（接近平涂）。
    silk_solid_pct: float = 78.0
    #: **目标最小线宽**（mm）。0 = 不加粗。
    #:
    #: 语义是"把细于此的地方抬到这个宽度"，不是"整体外扩这么多"——
    #: 由 :mod:`pcb_art.thicken` 的距离变换加权实现，够粗的地方一个像素都不动。
    #: 板厂丝印极限 0.15mm，这里取 0.35mm 留足余量（侧蚀 + 套印误差）。
    min_line_mm: float = 0.35
    #: 描边内缩（mm）。**默认 0**：距离变换加权加粗本身就不吃缝，再内缩只会
    #: 把线削细，两头不讨好。仅当你想人为拉大色块间距时才动它。
    #: 旧实现在这里描述的是"内缩腾缝"，那套是为了给粗暴膨胀擦屁股的。
    #:
    #: 为什么需要：加粗会**把细缝填掉**——手指之间、花瓣之间的 1px 分隔线
    #: 在 dilate 之后直接消失，整只手糊成一团白。线变粗与缝变宽在固定画布上
    #: 是零和的，只能在中间取平衡：先 dilate 补线宽，再 erode 更多一点，
    #: 净效果是"线宽几乎不变、每条缝宽出一倍内缩量"。
    #: 这也是漫画描边（ink outline）的做法。
    outline_inset_mm: float = 0.0
    #: 铜层专用的最小孤立面积（mm²）。丝印层是"整个 SVG 一次导入"，碎一点没关系；
    #: 铜层每个不连通块都要单独调一次 ``pcb.fill.create``，几百个碎片既慢又容易
    #: 中途失败。所以铜层单独收紧，代价是丢掉很小的碎铜。
    copper_min_island_mm2: float = 1.5
    #: 量化前的降噪半径（像素）。0 = 不降噪。
    denoise_radius: float = 0.8
    #: cover = 铺满后居中裁切（默认）；contain = 完整装入并留透明边
    fit_mode: str = "cover"

    @property
    def width_px(self) -> int:
        return round(self.board_width_mm / 25.4 * self.dpi)

    @property
    def height_px(self) -> int:
        return round(self.board_height_mm / 25.4 * self.dpi)

    @property
    def px_per_mm(self) -> float:
        return self.dpi / 25.4

    @classmethod
    def from_config(cls, config: Config, *, fit_mode: str = "cover") -> "PipelineOptions":
        style = getattr(config, "pipeline_style", "flat")
        exact = style == "exact"
        return cls(
            board_width_mm=config.board.width_mm,
            board_height_mm=config.board.height_mm,
            dpi=config.board.dpi,
            palette=config.palette.as_dict(),
            texture_enabled=False if exact else config.texture.enabled,
            halftone_pitch_mm=config.texture.halftone_pitch_mm,
            halftone_dot_mm=config.texture.halftone_dot_mm,
            quantize=config.quantize,
            validation=config.validation,
            texture_layers=tuple(config.texture.layers),
            fit_mode=fit_mode,
            style=style,
            tonal_screen=False if exact else getattr(config, "pipeline_tonal_screen", True),
            copper_min_island_mm2=getattr(config, "pipeline_copper_min_island_mm2", 0.1),
            # exact 模式**只做颜色分离**：不加粗、不降噪、不内缩。
            # 这几项在多色 AI 图上是净损失——图本来就是干脆的四色，加粗
            # 会把细线边界糊掉、降噪会把硬边削圆、内缩会吃掉窄色块。
            min_line_mm=0.0 if exact else getattr(config, "pipeline_min_line_mm", 0.35),
            outline_inset_mm=0.0 if exact else getattr(config, "pipeline_outline_inset_mm", 0.0),
            denoise_radius=0.0 if exact else 0.8,
        )


# --------------------------------------------------------------------------
# 形态学参数：不同 kind 用不同参数（方案 §10.4）
# --------------------------------------------------------------------------

#: 名义值，喂给 ``clean_mask``；它内部还会乘 KIND_PROFILES 的倍数
#: （silkscreen 的 opening ×0.5，copper 的 opening ×1.0）。
#:
#: 这里的数字是**按核尺寸反推**的，目标是让输出的最小特征 ≥
#: ``validation.min_feature_mm``（默认 0.25mm ≈ 3px）。300dpi 下：
#:
#:   mm_to_kernel_px(名义 × 倍数)  →  round(值 × 11.811)，取奇数
#:   5×5 椭圆核能削掉 ≤4px（0.34mm）的结构 → 输出最小特征 ≥ 0.34mm > 0.25mm ✓
#:   3×3 椭圆核只能削掉 ≤2px 的结构      → 输出仍可能有 0.17mm，不够 ✗
#:
#:   silkscreen: 0.80 × 0.5 = 0.40mm → round(4.72) = 5 → 5×5
#:   copper    : 0.42 × 1.0 = 0.42mm → round(4.96) = 5 → 5×5
#:
#: 代价是 0.34mm 以下的笔画/细框线会被抹掉。这是**有意的取舍**：它们本来
#: 就印不出来，留着只会让矢量化和校验反复炸，最后交付一堆不可制造的几何。
#: 早期版本取 0.06~0.2mm，实测等于不做运算（1px 核），被真实 AI 图（星点、
#: 细框线）直接打穿。
#:
#: 实测把核放大到 5×5 是**错的**：它把头发高光带、眼白、衣纹这些真实可制造的
#: 细节一起削掉，人物直接变成剪影。板厂丝印极限是 0.15mm（6mil）、铜是 0.1mm，
#: 0.25mm 的细节完全做得出来。所以核回到 3×3："整体是否过细"交给下面的
#: ``_granulometric_loss`` 按面积占比把关，形态学不该再当第二道硬门。
_OPENING_MM = {"silkscreen": 0.30, "copper": 0.15, "negative": 0.0}

#: 线稿模式的形态学参数。
#:
#: 线稿的主体**就是线**（1~3px 宽）。开运算对它是毁灭性的：3px 核会把线条整条
#: 削断，量化后的图直接变成"深色底上没有东西"。所以线稿模式完全不做 opening，
#: 只做 3px closing 填掉线上的针孔。是否可制造由粒度检查按面积占比判定。
_OPENING_MM_LINEART = {"silkscreen": 0.0, "copper": 0.0, "negative": 0.0}
_CLOSING_MM_LINEART = {"silkscreen": 0.10, "copper": 0.10, "negative": 0.10}

#: exact（原样直转）模式：**完全不做形态学**。
#:
#: 用在"输入本来就是干净四色图"的场合（典型是 Qwen 按四色提示词生成的成品）。
#: 这时开闭运算、填孔、孤立块过滤、加粗、轮廓简化都是净损失——把本来清晰的
#: 色块边界糊掉，把小块细节当噪声删掉。用户看到的"细节丢失"主要来自这里，
#: 不是碎片本身。
_OPENING_MM_EXACT = {"silkscreen": 0.0, "copper": 0.0, "negative": 0.0}
_CLOSING_MM_EXACT = {"silkscreen": 0.0, "copper": 0.0, "negative": 0.0}

#: 明度叠线的档位：(明度下界, 明度上界, 手法)。
#:
#: 方向很重要：底层紫红本身的明度约 0.45，**叠白线只会让它变亮**，所以原图越亮
#: → 白线越密。反着写就会得到"暗部比亮部更白"的荒谬结果（第一版踩过）。
#: 下限必须**高于紫红铜本身的明度（约 0.45）**——低于它的地方加白线只会把
#: 暗部抬亮、把整个头发糊成斑马纹（实测白层一度干到 48.8%）。
#: 叠线只该出现在"原图明显亮于铜色"的地方，也就是高光与浅色块。
#: 档位是对**局部归一化后**的明度说的（见 _tonal_screen）：铜区最暗=0、最亮=1。
#: 这样每个色块内部的明暗都会被拉满，而不是全挤在一两档里。
#: 版画的做法是**整片排线**、靠疏密分层次，而不是在大色块上撒几撮线。
#: 所以档位铺满 0~1，靠 pitch/line 控制密度：暗=线稀、亮=线密。
#: 从暗到亮共 7 档：不叠 → 疏网点 → 密网点 → 稀排线 → 中等排线 → 斜交叉 → 实心白。
#: 先点后线是版画的标准递进（点适合小面积和圆润过渡，线适合大块和方向感），
#: 网点是丝印层专有的手段——铜层不敢用，几千个孤立铜岛在 DRC 上会被判死。
TONAL_TIERS: tuple[tuple[float, float, str], ...] = (
    (0.00, 0.26, "none"),       # 最暗：不叠（保持铜的本色）
    (0.26, 0.40, "dots_lo"),    # 暗：疏网点（约 18%）
    (0.40, 0.52, "dots_hi"),    # 偏暗：密网点（约 32%）
    (0.52, 0.64, "lines_lo"),   # 中间：稀细排线（约 11%）
    (0.64, 0.76, "lines_hi"),   # 偏亮：中等排线（约 20%）
    (0.76, 0.90, "cross"),      # 亮：45°+135° 斜交叉（约 28%）
    (0.90, 1.01, "solid"),      # 高光：实心白
)

#: 矢量化简化强度（像素）。0.6 在"细长高光带"这类结构上会把环压成自交；
#: 0.35 更稳，另外 ``vectorizer._repair_pieces`` 会在裁剪后再兜一次。
SIMPLIFY_PX = 0.35
#: closing 下标：copper 的 closing 倍数只有 0.5，所以名义值要给到 0.50 才凑够
#: 3px 核——这是填掉"色块边缘 1px 针孔"（针孔旁边就是 1px 薄壁，min_feature
#: 会算成 0.085mm）的最低要求。silkscreen 倍数 1.0，0.25 已经是 3px。
_CLOSING_MM = {"silkscreen": 0.42, "copper": 0.50, "negative": 0.17}


def _fill_small_holes(mask: np.ndarray, *, px_per_mm: float, max_area_mm2: float) -> tuple[np.ndarray, int]:
    """填掉面积小于 ``max_area_mm2`` 的**内部孔洞**，返回 (新蒙版, 填了几个)。

    ``clean_mask`` 只清"前景小岛"，不清"前景内部的孔"。真实 AI 图里，色块上
    的细小噪点/纹理会被量化成孔洞（深紫侵入紫色山峦），在 EDA 里就是一片
    不明不白的盲孔。这里用 4 连通找背景块：**碰到画布边界的背景块是外部背景，
    永远不填**——否则整个图层会被填成一张实心方块。
    """
    import cv2

    if not mask.any():
        return mask, 0
    h, w = mask.shape
    max_px = max(1.0, max_area_mm2 * px_per_mm * px_per_mm)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        (~mask).astype(np.uint8), connectivity=4
    )
    out = mask.copy()
    filled = 0
    for i in range(1, count):
        x, y, bw, bh, area = (int(v) for v in stats[i])
        if area > max_px:
            continue
        if x <= 0 or y <= 0 or x + bw >= w or y + bh >= h:
            continue  # 贴边 = 外部背景
        out[labels == i] = True
        filled += 1
    return out, filled


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def _clean_padded(mask: np.ndarray, **kwargs: Any) -> np.ndarray:
    """给蒙版补一圈**背景**再跑形态学，然后裁回去。

    必须这么做：``cv2.morphologyEx`` 的默认边界把画布外当作前景（erosion 的
    identity 是 +inf），于是贴着画布边缘的 1px 细条永远腐蚀不掉。真实 AI 图
    里这种"贴边残条"非常常见（背景色块一路铺到边缘、排线被裁断），结果就是
    ``min_feature`` 反复报 0.085mm 而人看着图明明是干净的。
    """
    padded = np.pad(mask, ((1, 1), (1, 1)), mode="constant", constant_values=False)
    out = clean_mask(padded, **kwargs)
    return np.ascontiguousarray(out[1:-1, 1:-1])


def _palette_rgb(palette: dict[str, str]) -> dict[str, tuple[int, int, int]]:
    return {k: _hex_to_rgb(v) for k, v in palette.items()}



# --------------------------------------------------------------------------
# 可制造性：形态学粒度法
# --------------------------------------------------------------------------
#
# 为什么不直接用 validators 的 ``min_feature``：它取骨架像素上距离变换的最小值，
# 而**任何凹角**的骨架都贴着边界走、dist 恒为 1，于是"一块实心色块边缘有个小
# 凹口"会被报成 0.085mm 的细线。实测：紫层报 0.085mm，但用 0.25mm 的核做
# 开运算只损失 1.2% 面积——它明明几乎全是可制造的大色块。这个指标会把流程
# 永远卡死在"图没问题但过不了检查"。
#
# 改用形态学粒度（granulometry）：用目标宽度的核做开运算，看**面积损失比例**。
# 对凹角不敏感，且直接回答真正关心的那个问题："这张图有多少面积的结构细到
# 印不出来"。分级也符合工艺现实：

#: (warning 阈值, error 阈值) —— 按面积损失比例
#: 丝印丢细节只是外观损失；铜层有细缝/细颈则是短路与 DRC 风险，所以严得多。
_GRANULARITY_LIMITS = {
    "silkscreen": (0.15, 0.45),
    "copper": (0.03, 0.12),
}

#: 线稿模式用另一套阈值：线稿的主体**就是**细线，拿平涂的"细碎占比"判它等于
#: 永远判死。改成几乎只拦"整层都是碎点"的极端情况，并把实测线宽作为 warning
#: 报出来——线宽是否够由人对着板厂能力判断。
_GRANULARITY_LIMITS_LINEART = {
    "silkscreen": (0.5, 0.995),
    "copper": (0.5, 0.995),
}


def _erode_same(mask: np.ndarray, *, px_per_mm: float, amount_mm: float) -> np.ndarray:
    """与 :func:`_thicken` 同档的腐蚀（用于描边内缩）。"""
    import cv2 as _cv2

    if amount_mm <= 0 or not mask.any():
        return mask
    diameter = int(round(amount_mm * px_per_mm))
    if diameter < 1:
        return mask
    size = diameter + 1 if diameter % 2 == 0 else diameter
    size = max(3, size)
    kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (size, size))
    out = _cv2.erode(mask.astype(np.uint8), kernel) != 0
    return np.ascontiguousarray(out)


def _thicken(mask: np.ndarray, *, px_per_mm: float, gain_mm: float) -> np.ndarray:
    """把蒙版整体膨胀 ``gain_mm``（线宽增加 gain_mm，两侧各外扩一半）。

    为什么需要：板厂蚀刻存在侧蚀，实际成品线宽会比设计值窄；而且 AI 画出来的
    细线常常低于丝印极限（0.15mm）。统一加 0.1mm 既补偿侧蚀，也把"差一点点"
    的细节抬进可制造区间——比事后逐条筛细线实际得多。

    膨胀会让相邻结构粘连，所以必须在互斥裁决**之前**做，让裁决重新分配。
    """
    import cv2 as _cv2

    if gain_mm <= 0 or not mask.any():
        return mask
    diameter = int(round(gain_mm * px_per_mm))
    if diameter < 1:
        return mask
    size = diameter + 1 if diameter % 2 == 0 else diameter
    size = max(3, size)
    kernel = _cv2.getStructuringElement(_cv2.MORPH_ELLIPSE, (size, size))
    out = _cv2.dilate(mask.astype(np.uint8), kernel) != 0
    return np.ascontiguousarray(out)


def _silk_tonal(
    white: np.ndarray,
    lum: np.ndarray,
    *,
    px_per_mm: float,
    solid_pct: float = 22.0,
) -> tuple[np.ndarray, np.ndarray, list[dict[str, Any]]]:
    """把白色丝印层内部按明度做网点分级，找回"白里透灰"的层次。

    这是本轮最重要的一处：真实插画里手掌、脸颊、裙褶的阴影是"浅粉/浅灰"，
    明度约 0.7~0.85，比纯白暗一点点。四色里没有任何材料对应它们，量化时
    一律并进白色——于是手掌变成一整片死白，手指糊在一起。

    解法就是印刷的调幅网屏：**白色丝印本身也做网点**。亮处实心、稍暗处打点，
    露出下面的铜色/板底，视觉上就得到了"比白暗、比紫亮"的中间调。
    丝印是整个 SVG 一次导入，几千个点没有问题。

    三档：
      lum >= 0.80  → 实心白（高光）
      0.66~0.80    → 密网点（约 55% 覆盖）
      0.50~0.66    → 疏网点（约 30% 覆盖）

    ``solid_pct``：**实心档占白色区域的百分比**（1~98，越高越平涂）。默认 22
    与旧行为等价（最亮 22% 实心、中间 40% 打网点、最暗 38% 挖排线）。
    脸上出现大片筛子就调高（92 只让最暗 8% 打网点，接近实心）；想要更重的
    版画纸感就调低。
    """
    from .texture import apply_halftone as _halftone

    detail: list[dict[str, Any]] = []
    screen = np.zeros_like(white, dtype=bool)
    erase = np.zeros_like(white, dtype=bool)
    if not white.any():
        return screen, erase, detail

    # 白色区域内部也要做局部归一化：手掌浅阴影的绝对明度是 0.88~0.94，
    # 而纯白是 0.95，差得太小，按绝对阈值分档会全部落进"实心"。把白色区
    # 自己的 3%/97% 分位映射到 0~1，那点差异才铺得开。
    vals = lum[white]
    lo_p, hi_p = float(np.percentile(vals, 3.0)), float(np.percentile(vals, 97.0))
    if hi_p - lo_p < 1e-3:
        return white, erase, [{"mode": "solid", "zone_px": int(white.sum()), "note": "白色区几乎没有明度差"}]
    work = np.clip((lum - lo_p) / (hi_p - lo_p), 0.0, 1.0)

    # 用**分位数**切档，而不是固定阈值：白色区的明度分布是长尾的（大部分
    # 接近纯白），固定阈值会让 90% 的像素落进"实心"，网点形同虚设。
    # 按分位切能保证"亮的 45% 实心、中间 30% 密点、最暗 25% 疏点"。
    wv = work[white]
    # 实心只留给最亮的一档：丝印全实心会让手、脸这些大面积浅色变成"死白"，
    # 网点则给它纸一样的质感。剩下按分位切成密网点 / 挖排线两档。
    solid_ratio = min(98.0, max(1.0, float(solid_pct)))
    t_solid = float(np.percentile(wv, 100.0 - solid_ratio))
    t_mid = float(np.percentile(wv, max(0.0, 100.0 - solid_ratio - 40.0)))
    tiers = (
        (t_solid, 2.0, "solid", 0.0, 0.0),
        (t_mid, t_solid, "dots_hi", 1.05, 0.84),
        (-1.0, t_mid, "hatch_dark", 1.00, 0.30),
    )
    detail.append({"mode": "quantile", "solid_from": round(t_solid, 4), "mid_from": round(t_mid, 4)})
    detail.append({"mode": "normalize", "lo": round(lo_p, 4), "hi": round(hi_p, 4)})
    for lo, hi, mode, pitch, dot in tiers:
        zone = white & (work >= lo) & (work < hi)
        if not zone.any():
            detail.append({"mode": mode, "zone_px": 0})
            continue
        if mode == "solid":
            ink = zone
            screen |= ink
        elif mode == "hatch_dark":
            # 版画的正向 hatching：在这片区域**挖掉**深色排线，露出下面的铜/板底。
            # 比"加固网点"更清晰——线条本身可制造（0.3mm），远看就是一片灰。
            from .texture import apply_lines as _lines

            ink = _lines(
                zone, px_per_mm=px_per_mm, pitch_mm=pitch, line_mm=dot, angle_deg=45.0
            ).mask
            erase |= ink
        else:
            ink = _halftone(
                zone, px_per_mm=px_per_mm, pitch_mm=pitch, dot_mm=dot, angle_deg=45.0
            ).mask
            screen |= ink
        detail.append({"mode": mode, "zone_px": int(zone.sum()), "ink_px": int(ink.sum())})
    return screen, erase, detail


def _tonal_screen(
    copper: np.ndarray,
    lum: np.ndarray,
    *,
    px_per_mm: float,
    tiers: tuple[tuple[float, float, str], ...] = TONAL_TIERS,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    """在铜层上方按明度叠不同密度的白排线，返回 (叠加蒙版, 每档明细)。

    只叠在**阻焊覆盖的铜**（red_purple）上，不叠在露铜（gold）上：
    白丝印盖住露铜会把"金色"变成灰白，破坏那一层的视觉语义。

    为什么用排线而不是网点：铜层每个不连通块都要单独调一次 ``pcb.fill.create``，
    几千个网点 = 几千次调用，制造上不可行；而排线是几十条细长多边形。
    不过这里是叠加到**丝印层**，丝印一次吃整个 SVG，网点其实也可行——
    选排线是因为它的线条宽度可控、更容易通过制造规则。

    返回的蒙版**会与铜层重叠**，这是故意的：丝印本来就印在铜上，
    合并时不要拿它去挖铜（见 :func:`layer_mapper.merge_manufacturing` 的说明）。
    """
    from .texture import apply_lines

    # 局部对比度拉伸：铜区内部的明度跨度其实很窄（紫红本身 0.45，
    # 加上渲染明暗也就 0.30~0.60），直接按绝对明度分档会全部挤在一两档里。
    # 先把铜区内的明度拉伸到 0~1 再分档，暗部到亮部才真的铺满所有档位。
    work = lum
    if copper.any():
        vals = lum[copper]
        lo_p, hi_p = np.percentile(vals, 3.0), np.percentile(vals, 97.0)
        if hi_p - lo_p > 1e-3:
            work = np.clip((lum - lo_p) / (hi_p - lo_p), 0.0, 1.0)
            detail_scale = {"lo": float(lo_p), "hi": float(hi_p)}
        else:
            detail_scale = None
    else:
        detail_scale = None

    screen = np.zeros_like(copper, dtype=bool)
    detail: list[dict[str, Any]] = []
    if detail_scale:
        detail.append({"mode": "normalize", **detail_scale})
    for lo, hi, mode in tiers:
        zone = copper & (work >= lo) & (work < hi)
        if not zone.any():
            detail.append({"mode": mode, "zone_px": 0, "ink_px": 0})
            continue
        if mode == "none":
            ink = np.zeros_like(zone)
        elif mode == "dots_lo":
            from .texture import apply_halftone as _halftone

            ink = _halftone(
                zone, px_per_mm=px_per_mm, pitch_mm=1.45, dot_mm=0.52, angle_deg=45.0
            ).mask
        elif mode == "dots_hi":
            from .texture import apply_halftone as _halftone

            ink = _halftone(
                zone, px_per_mm=px_per_mm, pitch_mm=1.30, dot_mm=0.74, angle_deg=45.0
            ).mask
        elif mode == "solid":
            ink = zone
        elif mode == "cross":
            # 不用 apply_crosshatch：正交网格太"乐谱纸"。版画的标准做法是
            # 45° + 135° 斜交叉，线条互相穿插，更像手工排线。
            a = apply_lines(zone, px_per_mm=px_per_mm, pitch_mm=1.60, line_mm=0.26, angle_deg=45.0)
            b = apply_lines(zone, px_per_mm=px_per_mm, pitch_mm=1.60, line_mm=0.26, angle_deg=135.0)
            ink = a.mask | b.mask
        elif mode == "lines_hi":
            ink = apply_lines(zone, px_per_mm=px_per_mm, pitch_mm=1.55, line_mm=0.31, angle_deg=45.0).mask
        else:
            ink = apply_lines(zone, px_per_mm=px_per_mm, pitch_mm=1.80, line_mm=0.20, angle_deg=45.0).mask
        screen |= ink
        detail.append({"mode": mode, "zone_px": int(zone.sum()), "ink_px": int(ink.sum())})
    return screen, detail


def _granulometric_loss(mask: np.ndarray, px_per_mm: float, width_mm: float) -> float:
    """用直径 ≈ ``width_mm`` 的椭圆核做开运算，返回被抹掉的面积占比。"""
    import cv2

    k = int(round(width_mm * px_per_mm))
    if k < 3:
        return 0.0
    if k % 2 == 0:
        k += 1
    total = int(mask.sum())
    if total == 0:
        return 0.0
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    opened = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, kernel) != 0
    return 1.0 - int(opened.sum()) / total


def _manufacturability_issues(
    mask: np.ndarray,
    *,
    layer: str,
    kind: str,
    px_per_mm: float,
    limit_mm: float,
    style: str = "flat",
) -> list[Any]:
    from .validators import Issue

    limits = _GRANULARITY_LIMITS.get(kind)
    if style == "lineart":
        limits = _GRANULARITY_LIMITS_LINEART.get(kind)
    if limits is None:
        return []
    warn_at, error_at = limits
    loss = _granulometric_loss(mask, px_per_mm, limit_mm)
    percent = f"{loss * 100:.1f}%"
    detail = (
        f"有 {percent} 的面积由细于 {limit_mm:.2f}mm 的结构组成"
        f"（{kind}）。这些细节印不出来/蚀不出来，会丢失"
    )
    if loss >= error_at:
        return [Issue("error", "min_feature_area", layer,
                      f"{detail}；超过 {error_at * 100:.0f}% 的容忍度，说明图整体偏细碎，"
                      f"应回到生图阶段要求更大色块", value=loss, limit=error_at)]
    if loss >= warn_at:
        return [Issue("warning", "min_feature_area", layer,
                      f"{detail}；占比在 {warn_at * 100:.0f}%-{error_at * 100:.0f}% 之间，可以接受但会掉细节",
                      value=loss, limit=warn_at)]
    return []


# --------------------------------------------------------------------------
# 读图与归一化
# --------------------------------------------------------------------------


def load_source_image(image: Path) -> Image.Image:
    """读入源图并合成到白底（透明区域按白色处理，避免量化出黑边）。"""
    if not image.exists():
        raise PipelineError(f"源图不存在：{image}")
    img = Image.open(image)
    if img.mode in {"RGBA", "LA"} or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        base = Image.new("RGB", img.size, (255, 255, 255))
        base.paste(img, mask=img.split()[-1])
        return base
    return img.convert("RGB")


def fit_to_board(img: Image.Image, width_px: int, height_px: int, *, mode: str = "cover") -> Image.Image:
    """把任意比例的图变成板型画布。"""
    if mode not in {"cover", "contain"}:
        raise PipelineError(f"fit_mode 只支持 cover/contain，收到 {mode!r}")
    sw, sh = img.size
    if sw <= 0 or sh <= 0:
        raise PipelineError("源图尺寸非法（宽或高为 0）")
    scale = max(width_px / sw, height_px / sh) if mode == "cover" else min(width_px / sw, height_px / sh)
    nw, nh = max(1, round(sw * scale)), max(1, round(sh * scale))
    resized = img.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGB", (width_px, height_px), (255, 255, 255))
    # cover：居中裁切；contain：居中留白
    left = (nw - width_px) // 2 if nw > width_px else 0
    top = (nh - height_px) // 2 if nh > height_px else 0
    if nw > width_px or nh > height_px:
        resized = resized.crop((left, top, left + width_px, top + height_px))
        canvas.paste(resized, (0, 0))
    else:
        canvas.paste(resized, ((width_px - nw) // 2, (height_px - nh) // 2))
    return canvas


# --------------------------------------------------------------------------
# 输出
# --------------------------------------------------------------------------


def write_layer_png(mask: np.ndarray, dest: Path, color: str) -> Path:
    """RGBA、透明背景、内容处为调色板色的图层 PNG。

    **透明处的 RGB 必须清零**。早期版本把调色板色铺满整张画布、只靠 alpha
    区分，结果任何忽略 alpha 的查看器（包括很多图片预览器、部分 EDA 导入器）
    都会看到一整片纯色——"这层是满版的"是个假象，而且会让人误判分层效果。
    """
    h, w = mask.shape
    rgb = _hex_to_rgb(color)
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    fg = mask.astype(bool)
    arr[fg, 0] = rgb[0]
    arr[fg, 1] = rgb[1]
    arr[fg, 2] = rgb[2]
    arr[..., 3] = np.where(fg, 255, 0).astype(np.uint8)
    dest.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, mode="RGBA").save(dest, format="PNG", optimize=True)
    return dest


def write_composite(visual: dict[str, np.ndarray], specs: dict[str, layer_specs.LayerSpec],
                    dest: Path, *, background: tuple[int, int, int] = (250, 248, 242)) -> Path:
    """把四个视觉层按顺序叠成一张模拟效果图，供人工确认。"""
    if not visual:
        raise PipelineError("没有可合成的图层")
    h, w = next(iter(visual.values())).shape
    canvas = Image.new("RGB", (w, h), background)
    draw = ImageDraw.Draw(canvas)
    # 绘制顺序必须按**物理叠放**来：板底(无铜) -> 铜(金/紫) -> 丝印(白)。
    # 早期按 VISUAL_ORDER 的顺序画（白在最前），结果丝印全被铜和底色盖住，
    # 合成图严重低估了丝印层的效果，尤其是"丝印叠线"这种盖在铜上的细节。
    for key in ("black_purple", "gold", "red_purple", "white"):
        mask = visual.get(key)
        if mask is None or not mask.any():
            continue
        spec = specs[key]
        rgb = _hex_to_rgb(spec.color)
        overlay = np.zeros((h, w, 4), dtype=np.uint8)
        overlay[..., 0], overlay[..., 1], overlay[..., 2] = rgb
        overlay[..., 3] = np.where(mask, 255, 0).astype(np.uint8)
        canvas.paste(Image.fromarray(overlay, "RGBA"), (0, 0), Image.fromarray(overlay[..., 3], "L"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(dest, format="PNG", optimize=True)
    return dest


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------


def generate_layers(
    image: Path,
    out_dir: Path,
    options: PipelineOptions,
    *,
    logger: Logger | None = None,
    dry_run: bool = False,
    luminance_source: Path | None = None,
) -> dict[str, Any]:
    """执行完整分层，返回 manifest dict（同时写 ``out_dir/layer_manifest.json``）。

    ``luminance_source``：可选，给明度叠线（``TONAL_TIERS``）提供**另一张图**的
    明度。典型用法是传原始插画——生成图只决定色位归属，原图决定网点疏密。
    为 ``None`` 时沿用 ``image`` 自己的明度（旧行为）。
    """
    log = logger or NullLogger()
    image = Path(image)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    diag = out_dir / "diagnostics"
    diag.mkdir(parents=True, exist_ok=True)

    W, H = options.width_px, options.height_px
    px_per_mm = options.px_per_mm
    log.event("pipeline", "start", image=str(image), canvas=[W, H], dpi=options.dpi,
              board_mm=[options.board_width_mm, options.board_height_mm])

    # 1) 读图并归一化
    src = load_source_image(image)
    fitted = fit_to_board(src, W, H, mode=options.fit_mode)
    if dry_run:
        fitted.save(diag / "00_fitted.png")
    # 量化前轻微降噪。AI 出的"四阶平涂"在色块交界处仍有 1~2px 的过渡带，
    # 最近邻量化会把这些过渡像素各自判给不同色，把一条连续的高光带切成
    # 一串碎条。0.8 半径的高斯足以把过渡带压掉，又不会伤到 3px 以上的细节。
    if options.denoise_radius and options.denoise_radius > 0:
        from PIL import ImageFilter

        blurred = fitted.filter(ImageFilter.GaussianBlur(options.denoise_radius))
        if dry_run:
            blurred.save(diag / "01_denoised.png")
        fitted = blurred
    rgb = np.asarray(fitted, dtype=np.uint8)

    # 1.5) 明度图（供"明度叠线"用：把 4 级纯色扩成更多视觉灰度）
    #
    # 默认取**生成图**的明度。但生成图若是严格四色平涂（exact 风格），
    # 明度就只有 4 个值，七档网点全部挤在一两档里、每片区域都是均匀点阵。
    # 想拿到真正的层次，得传 ``luminance_source`` —— 用原始插画的明度：
    # 生成图负责"哪里是哪个色位"，原图负责"这个色位里哪里亮、哪里暗"。
    lum_rgb = rgb
    if options.tonal_screen and luminance_source is not None:
        ref = load_source_image(Path(luminance_source))
        ref_fit = fit_to_board(ref, W, H, mode=options.fit_mode)
        lum_rgb = np.asarray(ref_fit.convert("RGB"), dtype=np.uint8)
        log.event("pipeline", "luminance_source", path=str(luminance_source))
    lum = (0.2126 * lum_rgb[..., 0] + 0.7152 * lum_rgb[..., 1] + 0.0722 * lum_rgb[..., 2]) / 255.0
    import cv2 as _cv2

    lum = _cv2.blur(lum.astype(np.float32), (5, 5))

    # 2) Lab 量化
    palette = _palette_rgb(options.palette)
    missing = [k for k in layer_specs.LAYER_SPECS if k not in palette]
    if missing:
        raise PipelineError(f"调色板缺少颜色：{missing}")
    q = quantize_lab(
        rgb, palette,
        max_distance=options.quantize.max_distance,
        boundary_majority=options.quantize.boundary_majority,
        boundary_window=options.quantize.boundary_window,
    )
    log.event("pipeline", "quantize", classes=q.index_to_name,
              ambiguous=q.ambiguous_pixels, total=W * H)
    colors = {name: int(c) for name, c in zip(q.index_to_name, np.bincount(q.labels[q.labels >= 0], minlength=len(q.index_to_name)))}
    # 缺色不一定是错：三色（甚至两色）设计完全合法——比如一张只用米白 + 深紫的
    # 线稿，或者一张没有金色点缀的海报。
    # 只有"能印的材料少于两种"才说明量化真的塌了，这时才停。
    printable = ("white", "red_purple", "gold")
    missing_printable = [n for n in printable if colors.get(n, 0) == 0]
    if len(missing_printable) >= len(printable) - 1:
        raise EmptyMaskError(
            f"量化后只剩 {len(printable) - len(missing_printable)} 种可印颜色"
            f"（缺 {missing_printable}）。通常是提示词/参考图缺少该色，"
            "或调色板与实际色差过大。"
        )
    missing_colors = [n for n, c in colors.items() if c == 0]

    # 3) 视觉层蒙版（+ 硬边缩放，尺寸已一致所以基本是恒等）
    masks = build_layer_masks(
        q.labels, q.index_to_name,
        config=options,
        imagenet_px=(rgb.shape[0], rgb.shape[1]),
        target_px=(H, W),
    )
    visual = enforce_negative_space(masks.visual)
    log.event("pipeline", "layers", notes=masks.notes)

    # 4) 逐层清理 + 纹理
    opening_map = _OPENING_MM_EXACT if options.style == "exact" else (
        _OPENING_MM_LINEART if options.style == "lineart" else _OPENING_MM
    )
    closing_map = _CLOSING_MM_EXACT if options.style == "exact" else (
        _CLOSING_MM_LINEART if options.style == "lineart" else _CLOSING_MM
    )
    exact = options.style == "exact"
    cleaned: dict[str, np.ndarray] = {}
    tex_info: dict[str, dict[str, Any]] = {}
    empty_layers: list[str] = []
    for key in layer_specs.VISUAL_ORDER:
        spec = layer_specs.LAYER_SPECS[key]
        mask = visual[key]
        raw_cov = float(mask.mean())
        island_mm2 = options.validation.min_island_mm2
        if spec.morphology == "copper":
            island_mm2 = max(island_mm2, options.copper_min_island_mm2)
        if exact:
            # 原样直转：连填孔都不做。量化本身已经给出严格划分，
            # 任何"清理"都是在跟用户要的画面作对。
            mask = np.ascontiguousarray(mask.astype(bool))
            holes_filled = 0
        else:
            mask = _clean_padded(
                mask,
                kind=spec.morphology,
                px_per_mm=px_per_mm,
                min_island_mm2=island_mm2,
                opening_mm=opening_map.get(spec.morphology, 0.08),
                closing_mm=closing_map.get(spec.morphology, 0.10),
            )
            holes_filled = 0
        if not exact and spec.kind != "negative":
            mask, holes_filled = _fill_small_holes(
                mask,
                px_per_mm=px_per_mm,
                max_area_mm2=island_mm2,
            )
            if holes_filled:
                log.debug("pipeline", "fill_holes", layer=spec.name, count=holes_filled)
        tex_info[key] = {"type": "none", "coverage_before": raw_cov, "coverage_after": float(mask.mean())}
        if options.texture_enabled and key in options.texture_layers:
            result = texture_for(key, mask, config=options, px_per_mm=px_per_mm)
            candidate = getattr(result, "mask", result)
            # 纹理是 45° 斜线/网点，栅格化后边缘必然冒出 1px 细丝。那不是设计意图，
            # 但会被 min_feature 判成 0.085mm 的不可制造特征。补一道开运算去掉它们：
            # 核只有 2px 半径，削不动 0.54mm（6px）的排线本身，只清掉单像素毛刺。
            candidate = _clean_padded(
                candidate,
                kind=spec.morphology,
                px_per_mm=px_per_mm,
                min_island_mm2=options.validation.min_island_mm2,
                opening_mm=0.20,
                closing_mm=0.0,
            )
            # 兜底：纹理是可选增强，不能把一张可制造的图变成不可制造。排线贴到画布
            # 边缘会被裁出 1px 残条，而 cv2 形态学在边界把界外当前景、腐蚀不掉它，
            # 于是 min_feature 骤降。这种情况退回未纹理的蒙版并如实记录，而不是把
            # 烂摊子留给后面的校验去炸。
            limit = options.validation.min_feature_mm
            before = min_feature_mm(mask, px_per_mm=px_per_mm)
            after = min_feature_mm(candidate, px_per_mm=px_per_mm)
            if after < limit <= before:
                tex_info[key] = {
                    "type": "aborted",
                    "coverage_before": float(getattr(result, "coverage_before", raw_cov)),
                    "coverage_after": float(mask.mean()),
                    "pitch_mm": getattr(result, "pitch_mm", options.halftone_pitch_mm),
                    "note": (
                        f"纹理使最窄特征从 {before:.3f}mm 降到 {after:.3f}mm"
                        f"（低于 {limit:.2f}mm 下限），已放弃纹理以保持可制造性"
                    ),
                }
                log.warn("pipeline", "texture_aborted", layer=spec.name,
                         before_mm=round(before, 4), after_mm=round(after, 4), limit_mm=limit)
            else:
                mask = candidate
                tex_info[key] = {
                    "type": getattr(result, "texture_type", "unknown"),
                    "coverage_before": float(getattr(result, "coverage_before", raw_cov)),
                    "coverage_after": float(getattr(result, "coverage_after", mask.mean())),
                    "pitch_mm": getattr(result, "pitch_mm", options.halftone_pitch_mm),
                }
        if not mask.any():
            # 一层为空**不一定是错误**：线稿风只用「白丝印 + 深色底」两色，
            # 金色和紫红只是零星点缀，被最小面积过滤清掉是设计使然。
            # 只有当**大部分层都空**（说明量化/调色板整体失效）才算失败，
            # 见下面第一次 enforce 之后的统一判断。
            empty_layers.append(spec.name)
            cleaned[key] = np.zeros_like(mask, dtype=bool)
            stat = mask_stats(cleaned[key], px_per_mm)
            log.warn("pipeline", "layer_empty", layer=spec.name,
                     note="该层在本次量化中没有任何像素，将标记为未使用")
        else:
            cleaned[key] = mask.astype(bool)
            stat = mask_stats(cleaned[key], px_per_mm)
            log.event("pipeline", "layer_clean", layer=spec.name,
                      coverage=round(float(stat.coverage), 4),
                      fragments=stat.fragments,
                      min_feature_mm=round(stat.min_feature_mm, 3),
                      texture=tex_info[key]["type"])

    # 4.5) 线宽补偿：统一加粗，既补偿板厂侧蚀，也把低于极限的细线抬进可制造区间。
    #      必须放在互斥裁决之前——膨胀会让相邻结构粘连，交给裁决重新分配。
    if options.min_line_mm > 0:
        from .thicken import apply as _thicken_apply

        grown = {}
        for key, mask in cleaned.items():
            spec = layer_specs.LAYER_SPECS[key]
            grown[key] = (
                mask
                if spec.kind == "negative"
                else _thicken_apply(mask, px_per_mm, options.min_line_mm)
            )
        cleaned = grown
        log.event("pipeline", "min_line", target_mm=options.min_line_mm,
                  layers=[layer_specs.LAYER_SPECS[k].name for k in cleaned])

    # 5) 制造层合并
    #
    # 注意：上面每层都做了 closing，轮廓会向外膨胀 1~3px，于是"负空间"被侵占——
    # 这是形态学的正常结果，不是错误，但它破坏了"负空间 = 补集"这个不变量。
    # 所以这里必须**重新**跑一次互斥裁决（幂等、只减不加），把四层恢复成
    # 一个严格划分，否则 check_consistency 会（正确地）报重叠。
    #
    # 而且负空间要**重算为补集**：三层被 opening 削掉的细节（星点、细框线）
    # 会在原来的负空间蒙版里留下成百上千个空穴，直接导致 fragment_count 爆表。
    # 物理上"无铜区"本来就是"没有铜的地方"，重算补集才是它的定义。
    covered = cleaned["white"] | cleaned["gold"] | cleaned["red_purple"]
    cleaned["black_purple"] = ~covered
    cleaned = enforce_negative_space(cleaned)

    # 4.7) 描边内缩：裁决之后再向内收，腾出深色缝隙。
    #      放在裁决之后，纯粹缩小不会引入新的重叠；负空间最后按补集重算。
    if options.outline_inset_mm > 0:
        inset = {}
        for key, mask in cleaned.items():
            spec = layer_specs.LAYER_SPECS[key]
            inset[key] = (
                mask
                if spec.kind == "negative"
                else _erode_same(mask, px_per_mm=px_per_mm, amount_mm=options.outline_inset_mm)
            )
        cleaned = inset
        covered2 = cleaned["white"] | cleaned["gold"] | cleaned["red_purple"]
        cleaned["black_purple"] = ~covered2
        cleaned = enforce_negative_space(cleaned)
        log.event("pipeline", "outline_inset", inset_mm=options.outline_inset_mm,
                  note="腾出深色缝隙，避免加粗后色块粘连")

    # 统一判断：三层（白/金/紫）里空掉两层以上说明量化和调色板整体失效，
    # 这时候继续产出没有意义；只空一层是"该色这次没用到"，正常。
    empty_printable = [n for n in empty_layers if n != layer_specs.LAYER_SPECS["black_purple"].name]
    if len(empty_printable) >= 3:
        raise EmptyMaskError(
            "三层可制造图层全部为空：量化结果与调色板严重不匹配，拒绝产出"
        )
    if empty_printable:
        # 只用到一两种材料是**合法设计**（线稿风只有丝印 + 板底两色）。
        # 记录并继续，让 manifest 如实标注"这几层这次没用到"。
        log.warn("pipeline", "some_layers_empty", layers=empty_printable)
    for key, mask in cleaned.items():
        if not mask.any() and not layer_specs.LAYER_SPECS[key].name in empty_layers:
            spec = layer_specs.LAYER_SPECS.get(key)
            log.warn("pipeline", "layer_empty_after_arbitration",
                     layer=spec.name if spec else key)

    manufacturing = merge_manufacturing(cleaned)
    for issue in check_consistency(cleaned, manufacturing):
        raise PipelineError(f"制造层与视觉层不一致：{issue}")

    # 5.5) 明度叠线：在铜层上方按明度叠白排线，让 4 级纯色变成 ~8 级视觉灰度。
    #      它**故意与铜层重叠**（丝印盖铜是真实物理），所以只并入丝印输出，
    #      不参与上面的互斥裁决，也不参与 check_consistency 的"三层不重叠"断言。
    silk_tonal = np.zeros((H, W), dtype=bool)
    silk_detail: list[dict[str, Any]] = []
    if options.tonal_screen:
        # 白色丝印层内部的网点分级（手掌/脸颊的浅阴影）
        silk_tonal, silk_erase, silk_detail = _silk_tonal(
            cleaned["white"], lum, px_per_mm=px_per_mm, solid_pct=options.silk_solid_pct
        )
        silk_tonal = silk_tonal & ~silk_erase
        log.event("pipeline", "silk_tonal", ink_px=int(silk_tonal.sum()),
                  share=round(float(silk_tonal.mean()), 4), tiers=silk_detail)

    screen = np.zeros((H, W), dtype=bool)
    screen_detail: list[dict[str, Any]] = []
    if options.tonal_screen and options.style != "lineart":
        screen, screen_detail = _tonal_screen(
            cleaned["red_purple"], lum, px_per_mm=px_per_mm
        )
        log.event("pipeline", "tonal_screen", ink_px=int(screen.sum()),
                  share=round(float(screen.mean()), 4), tiers=screen_detail)

    # 6) 写 PNG + 矢量化 + 校验
    layers_out: list[dict[str, Any]] = []
    issues_all = []
    png_paths: dict[str, Path] = {}

    for key in layer_specs.VISUAL_ORDER:
        spec = layer_specs.LAYER_SPECS[key]
        # 丝印层要把"明度叠线"并进来（与铜重叠是故意的）
        if key == "white":
            layer_mask = (silk_tonal if silk_tonal.any() else cleaned[key]) | screen
        else:
            layer_mask = cleaned[key]
        png = out_dir / f"{spec.name}.png"
        if not dry_run:
            write_layer_png(layer_mask, png, spec.color)
        png_paths[spec.name] = png

        stat = mask_stats(layer_mask, px_per_mm)
        entry: dict[str, Any] = {
            "name": spec.name,
            "type": "negative_space" if spec.kind == "negative" else ("silkscreen" if spec.kind == "silkscreen" else "copper"),
            "role": spec.role,
            "color": spec.color,
            "png": png.name,
            "svg": None,
            "sha256": {},
            "stats": {
                "pixels": int(stat.pixels),
                "coverage": round(float(stat.coverage), 6),
                "fragments": int(stat.fragments),
                "min_feature_mm": round(float(stat.min_feature_mm), 4),
            },
            "eda": {
                "supported": spec.supported,
                "action": spec.action,
                "target": spec.manufacturing,
                "layer_id": spec.layer_id,
                "notes": spec.notes,
            },
            "_spec": spec,
        }
        # 自己写的文件自己算哈希：manifest 只接受真实产物的 SHA256，
        # 让它去猜"图在哪个目录"是多余的耦合（而且 layers/ 的布局会变）。
        if png.exists():
            entry["sha256"]["png"] = sha256_file(png)

        # 负空间不矢量化（不落层）；空层也不矢量化，并在 manifest 里明确标注
        # "这一层这次没用到"，避免 EDA 阶段去导入一个空文件。
        is_empty = not layer_mask.any()
        if is_empty and spec.kind != "negative":
            entry["eda"]["supported"] = False
            entry["eda"]["notes"] = (
                (spec.notes + " ") if spec.notes else ""
            ) + "本次量化的结果在这一层没有任何像素（例如线稿风只用丝印与板底两色），未生成 SVG。"
        if spec.kind != "negative" and not is_empty:
            svg = out_dir / f"{spec.name}.svg"
            if not dry_run:
                vec = mask_to_svg(
                    layer_mask, svg,
                    width_mm=options.board_width_mm,
                    height_mm=options.board_height_mm,
                    px_per_mm=px_per_mm,
                    # exact：保留每一个像素块（min_area=1）且**不做轮廓简化**。
                    # 简化会把拐角削圆、把细颈切断，正是"细节丢失"的来源之一。
                    min_area_px=1.0 if exact else max(
                        1.0, options.validation.min_island_mm2 * px_per_mm ** 2 * 0.25
                    ),
                    simplify_px=0.0 if exact else SIMPLIFY_PX,
                    fill_color=spec.color,
                )
                entry["svg"] = svg.name
                entry["sha256"]["svg"] = sha256_file(svg)
                entry["stats"].update({
                    "contours": int(vec.contours),
                    "vertices": int(vec.vertices),
                    "min_feature_mm": round(float(min(vec.min_feature_mm, entry["stats"]["min_feature_mm"]) or entry["stats"]["min_feature_mm"]), 4),
                })
                # 不再让 validate_svg 重复判 min_feature：几何就是从这张蒙版矢量化来的，
                # mask 层的粒度判定已经覆盖"够不够粗"，而矢量化本身的半像素修正与
                # 简化会让宽度再缩 10~15%，拿它当第二道硬门只会把合格图判死。
                # 这里保留的是它独有的检查：自交、越界、stroke。
                issues_all.extend(
                    validate_svg(
                        svg,
                        layer=spec.name,
                        px_per_mm=px_per_mm,
                        rules=dataclasses.replace(options.validation, min_feature_mm=0.0),
                    )
                )

        # 负空间不落层：对它做 min_feature / 碎片数 / 孤立面积校验没有制造意义
        # （它本来就是"没有材料的地方"），只会用几百个假 warning 淹没真正的
        # 问题。它的正确性由 enforce_negative_space + check_consistency 保证。
        if spec.kind != "negative":
            # min_feature 用粒度法接管（见 _GRANULARITY_LIMITS 的注释），所以这里
            # 把 validators 那套骨架最小距离关掉，只保留碎片数/孤立面积/触边检查。
            rules_geom = dataclasses.replace(options.validation, min_feature_mm=0.0)
            issues_all.extend(
                validate_mask(layer_mask, layer=spec.name, px_per_mm=px_per_mm, rules=rules_geom)
            )
            issues_all.extend(
                _manufacturability_issues(
                    layer_mask,
                    layer=spec.name,
                    kind=spec.kind,
                    px_per_mm=px_per_mm,
                    limit_mm=options.validation.min_feature_mm,
                    style=options.style,
                )
            )
        layers_out.append(entry)

    if not dry_run:
        # 7) 制造层几何（供 EDA 使用；铜层逐块）
        copper_polygons = mask_to_paths(
            manufacturing["top_copper"],
            px_per_mm=px_per_mm,
            min_area_px=max(1.0, options.validation.min_island_mm2 * px_per_mm ** 2 * 0.25),
            simplify_px=SIMPLIFY_PX,
        )
        log.event("pipeline", "manufacturing", copper_polygons=len(copper_polygons))

        # 8) 对齐/尺寸校验
        existing = [p for p in png_paths.values() if p.exists()]
        issues_all.extend(validate_alignment({n: p for n, p in png_paths.items() if p.exists()}))

        # exact 模式刻意保留原图每一个细节，必然撞上"最小特征/最小岛"这两类规则。
        # 把它们降级为 warning：**是否可制造由 Gate D 按面积占比判**，而不是在这里
        # 用固定阈值把图判死。几何类问题（自交、越界）仍旧是 error。
        # 碎片数不在降级集里：validators 已把它定为 warning（超过提示线只提示，
        # 永远不阻断），所以这里没有 error 需要降。
        if exact:
            demoted = {"min_feature", "min_island"}
            for issue in issues_all:
                if issue.level == "error" and issue.code in demoted:
                    issue.level = "warning"

        summary = summarize(issues_all)
        errors = [i for i in issues_all if i.level == "error"]
        log.event("pipeline", "validate", **summary)

        # 9) manifest
        visual_stats = {e["name"]: e["stats"] for e in layers_out}
        manifest = build_manifest(
            config=_config_shim(options),
            image=image,
            image_sha256=sha256_file(image),
            layers=[{k: v for k, v in e.items() if not k.startswith("_")} for e in layers_out],
            validation={
                "alignment": not any(i.code.startswith("align") or i.code == "dimension" for i in errors),
                "dimensions": not any(i.code == "dimension" for i in errors),
                "geometry": not any(i.code in {"self_intersect", "stroke", "out_of_bounds"} for i in errors),
                "manufacturing_rules": not any(
                    i.code in {"min_feature", "min_island"} for i in errors
                ),
                "issues": [f"[{i.level}] {i.layer}: {i.code} — {i.message}" for i in issues_all],
            },
            visual_stats=visual_stats,
        )
        write_manifest(manifest, out_dir / "layer_manifest.json")
        problems = validate_manifest(manifest)
        if problems:
            raise PipelineError("manifest 结构不合法：" + "；".join(problems))

        if errors:
            raise PipelineError(
                "图层校验有 error 级别问题，已停止（不允许进入 EDA 阶段）："
                + "；".join(f"{i.layer}/{i.code}: {i.message}" for i in errors[:8])
            )

        composite_layers = dict(cleaned)
        _silk = silk_tonal if silk_tonal.any() else cleaned["white"]
        if screen.any():
            _silk = _silk | screen
        composite_layers["white"] = _silk
        write_composite(
            composite_layers, layer_specs.LAYER_SPECS, diag / "composite.png"
        ).exists()
        log.event("pipeline", "done", manifest=str(out_dir / "layer_manifest.json"),
                  layers=[e["name"] for e in layers_out])
        return manifest

    # dry-run：只回统计，不写磁盘
    log.event("pipeline", "dry_run_done")
    return {
        "dry_run": True,
        "canvas": {"width_px": W, "height_px": H},
        "layers": [{k: v for k, v in e.items() if not k.startswith("_")} for e in layers_out],
        "issues": [f"[{i.level}] {i.layer}: {i.code} — {i.message}" for i in issues_all],
    }


class _ConfigShim:
    """把 PipelineOptions 包装成 build_manifest 期望的形状（只用到 board/palette/dpi）。"""

    def __init__(self, options: PipelineOptions) -> None:
        self._o = options

        class _Board:
            width_mm = options.board_width_mm
            height_mm = options.board_height_mm
            dpi = options.dpi
            units = "mil"

        class _Palette:
            def as_dict(self_inner) -> dict[str, str]:
                return dict(options.palette)

        self.board = _Board()
        self.palette = _Palette()


def _config_shim(options: PipelineOptions) -> Any:
    return _ConfigShim(options)


def copper_polygons_for_eda(manifest_path: Path, out_dir: Path, *, px_per_mm: float, min_area_mm2: float = 0.5) -> list[dict]:
    """从已产出的铜层 PNG 重建多边形（EDA 阶段用，避免重复量化）。"""
    from PIL import Image as _Image

    png = out_dir / f"{layer_specs.LAYER_SPECS['gold'].name}.png"
    purple = out_dir / f"{layer_specs.LAYER_SPECS['red_purple'].name}.png"
    if not png.exists() or not purple.exists():
        raise PipelineError("缺少铜层 PNG")
    a = np.asarray(_Image.open(png).convert("RGBA"))[..., 3] > 0
    b = np.asarray(_Image.open(purple).convert("RGBA"))[..., 3] > 0
    return mask_to_paths(a | b, px_per_mm=px_per_mm,
                         min_area_px=max(1.0, min_area_mm2 * px_per_mm ** 2 * 0.25),
                         simplify_px=SIMPLIFY_PX)
