"""四色可做性评估：在**生图之前**指出这张参考图会怎么翻车，并给出提示词补强。

为什么放在这一层
----------------
项目的美术方向是"四色纯色块 + 粗线，没有中间调"。很多参考图单独看没问题，
做成四色就会出两类问题：

1. **白压白**：白衬衫 + 浅色背景 → 量化后并成同一个白，主体消失。
2. **浅色没层次**：浅色衣物只有一个颜色，褶皱/受光背光全糊成一片白。

这两件事都**不能用统计占比当闸门**——线稿白底天然就是 90% 白，却是正常的。
所以这里的定位是**诊断 + 开药方**：算出风险，产出一段可以直接粘进提示词的
补强文字，让生图模型去解决。它不参与 Gate 判定。

三个指标
--------
* ``light_frac``        量化后落到白丝印的比例
* ``light_lum_std``     这些白像素在**原图**里的明度标准差（跨度大 = 压掉了真实明暗）
* ``light_layer_colors`` 浅色区（原图偏亮的地方）里，除白以外还有几种材料占 >=3%
                        —— 这就是"浅色衣物用几个颜色分层次"的直接度量
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

import cv2
import numpy as np

__all__ = ["FourColorRisk", "assess_image", "prompt_addendum", "BASE_PROMPT"]

#: 浅色区下限（原图明度）
LIGHT_LUM = 0.55


@dataclass
class FourColorRisk:
    image: str
    light_frac: float = 0.0
    #: 白像素在原图里的明度跨度（p90 - p10）。
    #: 用标准差会被"大面积背景"稀释——白衬衫只占一小块时，std 几乎不动，
    #: 明明压掉了 0.1 的明度差也看不出来。跨度不会。
    light_lum_spread: float = 0.0
    #: 已废弃：曾经想用统计量判断"这张图有没有柔和渐变"，试了三版都不稳
    #: （平涂图 23%、生成图 77%，无法用阈值分开）。**判断交给看图模型**：
    #: 提示词里始终带上"有渐变就用网点"的条件句，由模型自己看。
    soft_gradient_ratio: float = 0.0
    light_layer_colors: int = 0
    light_zone_materials: dict[str, float] = field(default_factory=dict)
    coverage_pct: dict[str, float] = field(default_factory=dict)
    fused_light: bool = False
    flattened_light: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def risky(self) -> bool:
        return self.fused_light or self.flattened_light

    def as_dict(self) -> dict:
        d = asdict(self)
        d["risky"] = self.risky
        return d


def _hex_rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _lum(rgb: tuple[int, int, int]) -> float:
    r, g, b = rgb
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


def assess_image(
    image: Path,
    config: Any,
    *,
    min_layer_share: float = 0.03,
    fused_spread: float = 0.06,
    light_frac_threshold: float = 0.35,
    gradient_ratio_threshold: float = 0.12,
) -> FourColorRisk:
    """算一张图的四色风险。只读，不改任何东西。"""
    from .color_quantize import quantize_lab
    from .pipeline import fit_to_board, load_source_image

    fitted = fit_to_board(
        load_source_image(image), config.board.width_px, config.board.height_px, mode="cover"
    )
    rgb = np.asarray(fitted, dtype=np.uint8)
    lum = (0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]) / 255.0
    lum = cv2.blur(lum.astype(np.float32), (5, 5))

    palette = {k: _hex_rgb(v) for k, v in config.palette.as_dict().items()}
    q = quantize_lab(
        rgb, palette,
        max_distance=config.quantize.max_distance,
        boundary_majority=config.quantize.boundary_majority,
        boundary_window=config.quantize.boundary_window,
    )
    names = list(q.index_to_name)
    labels = q.labels
    total = float(labels.size)

    coverage = {
        n: round(float((labels == i).sum()) / total * 100, 2) for i, n in enumerate(names)
    }

    white_idx = names.index("white") if "white" in names else -1
    white = labels == white_idx
    light_frac = float(white.mean())

    # 明度跨度只在白区**内部**统计：边界上的抗锯齿/重采样像素会横跨很宽
    # 的明度范围，算进去的话随便一张图都能凑出 0.2 的跨度，等于没有区分度。
    core = white
    if white.any():
        from skimage.morphology import disk, erosion

        eroded = erosion(white, disk(3))
        if eroded.sum() > 0.05 * white.sum():
            core = eroded
    if white.any() and core.any():
        vals = lum[core]
        spread = float(np.percentile(vals, 90) - np.percentile(vals, 10))
    else:
        spread = 0.0

    # 浅色区 = 原图亮的地方（不管量化成什么）
    light_zone = lum > LIGHT_LUM
    zone_total = int(light_zone.sum()) or 1
    zone_materials = {
        n: round(float(((labels == i) & light_zone).sum()) / zone_total * 100, 2)
        for i, n in enumerate(names)
    }
    layer_colors = sum(
        1 for n, share in zone_materials.items()
        if n != "white" and share / 100.0 >= min_layer_share
    )

    risk = FourColorRisk(
        image=str(image),
        light_frac=round(light_frac, 4),
        light_lum_spread=round(spread, 4),
        light_layer_colors=layer_colors,
        light_zone_materials=zone_materials,
        coverage_pct=coverage,
    )

    if light_frac >= light_frac_threshold and risk.light_lum_spread >= fused_spread:
        risk.fused_light = True
        risk.notes.append(
            f"白占 {light_frac*100:.1f}%，且这些白在原图里的明度跨度 (p90-p10)="
            f"{risk.light_lum_spread:.3f} —— 主体和背景会被压成同一个白"
        )
    # "没分层"只在白里**真的**有明暗差时才成立。
    # 线稿的白是均匀的纸面，本来就不需要分层，不能算问题。
    if (
        light_frac >= light_frac_threshold
        and layer_colors == 0
        and risk.light_lum_spread >= fused_spread
    ):
        risk.flattened_light = True
        risk.notes.append(
            "浅色区里除白以外没有任何颜色占到 3% 以上，而白内部明度跨度 "
            f"{risk.light_lum_spread:.3f} —— 浅色衣物会是一片白，没有层次"
        )
    return risk


def prompt_addendum(risk: FourColorRisk) -> str:
    """把风险翻译成**具体的提示词约束**（能直接粘进 prompt）。

    注意"渐变用网点"这一条是**无条件**给的：它写成条件句，由模型自己看
    画面里有没有渐变。曾经想用统计量判断（局部梯度、明度跨度、量化明度误差
    都试过），三版都不稳——平涂图能算出 23%，生成图能算出 77%，阈值没法切。
    而模型看图判断"这里是不是一片云"比任何手写特征都准。
    """
    lines: list[str] = []

    if risk.fused_light:
        lines.append(
            "【主体必须从背景里跳出来】参考图的背景属于浅色系，若照搬会和人物衣物并成一片。"
            "背景一律压成深紫黑 #292333 的实心底色（或紫红 #A34A82 的大色块），"
            "绝对不要在背景上使用米白。人物与背景的交界处必须有粗深紫黑轮廓线分隔，"
            "粗到远看也能一眼分清哪是人、哪是背景。"
        )

    if risk.flattened_light:
        lines.append(
            "【浅色衣物必须分层】人物的浅色衣饰**不许整片留白**。同一件衣服上至少用两级色块"
            "表现层次：受光面用米白 #F5F3ED 实心，背光面/褶皱用粗的紫红 #A34A82 色块压下去；"
            "实在需要分隔的地方用粗深紫黑线条。每块之间的边界要硬、要粗，"
            "不要用渐变、阴影、网点或细线来过渡。"
        )

    # 无条件给出：写成条件句，让模型自己判断画面里有没有渐变。
    #
    # 尺寸必须给**画面宽度的比例**，不能只说"圆点"：模型自己拿捏的点径
    # 从 2px 到 20px 都有，小了就低于丝印极限、还会被分层阶段的碎块合并吃掉。
    # 54mm 板按 1/120 画面宽 ≈ 0.45mm 点径，是能印出来且看得出灰阶的量级。
    lines.append(
        "【有渐变就用网点过渡，不要切成两块硬色】如果画面里出现云、天空、光晕、"
        "雾气、渐变阴影这类**柔和过渡**的地方，不要用一条硬边界把它分成两个色块，"
        "因为印出来会变成两块生硬的色，看得出接缝。正确做法是：用一个颜色铺底，"
        "上面覆盖另一个颜色的**规则圆点**（半调网点 / 漫画网点点阵），"
        "越亮的地方点越稀、越暗的地方点越密，用点的疏密表现明暗过渡。"
        "**点必须画得够大、够规矩**：单个圆点的直径约为画面宽度的 1/120，"
        "相邻两点的中心距约为点径的 1.6 倍，整片网点排成等距的方格阵；"
        "不要随机噪点、不要抖动纹理、不要把点画成碎屑。"
        "如果没有渐变区，忽略这一条。"
    )

    # 模型一旦被网点分散注意力，很容易把暗金丢掉。这个项目的金色是「露铜」，
    # 承担标题、高光、花蕊这类点缀，缺了整张图会变成三色。
    lines.append(
        "【四种颜色都要用到，一个都不能少】米白、深紫黑、紫红、暗金必须全部出现。"
        "暗金 #D9A43B 用来做小面积的点缀与高光（标题字、星点、花蕊、边框线），"
        "不要因为画面里加了网点就把它省掉。"
    )

    # 收尾的"硬度"条款必须跟着上面走：说了允许网点，就不能再一刀切禁止网点，
    # 否则模型会收到互相矛盾的指令。
    lines.append(
        "【硬度】除了上面说的**规则网点**之外，整张图只有四色纯色块与粗线："
        "不要平滑渐变、不要模糊柔边、不要随机噪点。宁可简化和少画，"
        "也不要用细节把色块之间糊在一起。"
    )
    return "\n".join(lines)


#: 通用底稿。真正的 Director 会写更具体的版本，这里够用来做端到端验证。
BASE_PROMPT = """把图1重绘成一张嘉立创 PCB 丝印艺术海报，严格四色平涂、复古丝网印刷风格。

【颜色】整张图只允许四种颜色，不许出现第五种：
米白 #F5F3ED、深紫黑 #292333、紫红 #A34A82、暗金 #D9A43B。
全部是纯色实心块，不要渐变、不要阴影、不要高光、不要颗粒噪点。

【线条必须粗】这是要印在电路板上的丝印图，最细的线不能细于画面宽度的百分之一。
所有主体轮廓都用很粗的深紫黑线条。不要画发丝、睫毛、衣纹这类细线。

【配色要反过来想】深紫黑在板子上等于"没有材料"的底色，
所以人物主体不能用深紫黑，否则会和背景糊成一片。

{addendum}

【保留】参考图里人物的发型剪影、姿态、主要服饰特征和构图关系。
"""
