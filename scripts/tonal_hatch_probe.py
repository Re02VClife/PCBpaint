"""实验：四色板 → 8 级灰度的"丝印叠线"方案。

原理（印刷与版画的老手艺，物理上也成立）：

    PCB 只有四种材料状态，纯色只有 4 个明度。但**丝印可以盖在铜上**，
    所以"紫红底 + 白色排线"会得到一个介于紫和白之间的观感灰度。
    改变排线的密度就能连续地调这个灰度——这就是丝网印刷的调幅网屏，
    也是木刻版画里 hatching / crosshatching 的做法。

视觉梯度（由暗到亮）：

    深紫(板底) → 紫红(铜) → 紫红+细白线 → 紫红+粗白线 → 紫红+交叉白线 → 白丝印

优先用**排线**而不是网点：铜层每个不连通块要单独调一次 pcb.fill.create，
几千个网点不可行；排线是几十条细长多边形，一次导完。

    python scripts/tonal_hatch_probe.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pcb_art import layer_specs
from pcb_art.color_quantize import quantize_lab
from pcb_art.config import load_config
from pcb_art.layer_mapper import build_layer_masks, enforce_negative_space
from pcb_art.pipeline import PipelineOptions, _palette_rgb, fit_to_board, load_source_image
from pcb_art.texture import apply_crosshatch, apply_lines

SRC = ROOT / "projects" / "project_002" / "final" / "approved.png"
OUT = ROOT / "tmp" / "tonal_probe"

#: 在"铜层（紫红）里加白色排线"的档位：(明度下界, 明度上界, 手法)
#: 明度越低越靠近板底，越高越靠近白丝印。
#: 注意方向：底层是紫红（明度约 0.45），叠白线只会让它**变亮**。
#: 所以原图越亮 → 白线越密；写反了就会得到"暗部反而更白"的荒谬结果
#: （第一版就写反了，头发暗处的交叉线比亮处还密）。
TIERS = [
    (0.44, 0.50, "lines_lo"),   # 略高于铜本身的明度：细排线
    (0.50, 0.57, "lines_hi"),   # 中灰：粗排线
    (0.57, 0.66, "cross"),      # 浅中灰：45°+135° 斜交叉
]


def hex_rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    opts = PipelineOptions.from_config(cfg)
    W, H = opts.width_px, opts.height_px
    px = opts.px_per_mm

    fitted = fit_to_board(load_source_image(SRC), W, H, mode="cover")
    fitted.save(OUT / "00_fitted.png")
    rgb = np.asarray(fitted, dtype=np.uint8)

    lum = (0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]) / 255.0
    lum = cv2.blur(lum.astype(np.float32), (5, 5))  # 平滑，避免分档出现硬边带
    Image.fromarray((lum * 255).astype(np.uint8)).save(OUT / "01_luminance.png")

    q = quantize_lab(rgb, _palette_rgb(opts.palette))
    masks = build_layer_masks(
        q.labels, q.index_to_name, config=opts,
        imagenet_px=(H, W), target_px=(H, W),
    )
    visual = enforce_negative_space(masks.visual)

    copper = visual["red_purple"] | visual["gold"]
    white_block = visual["white"]

    # ---- 在铜层内部按明度叠不同密度的白排线 ----
    screen = np.zeros((H, W), dtype=bool)
    report = []
    for lo, hi, mode in TIERS:
        zone = copper & (lum >= lo) & (lum < hi)
        if not zone.any():
            report.append((mode, 0, 0, "-"))
            continue
        if mode == "cross":
            # 不用 apply_crosshatch：它是正交网格，太"乐谱纸"。
            # 版画的标准做法是 45° + 135° 斜交叉，线条互相穿插更自然。
            a = apply_lines(zone, px_per_mm=px, pitch_mm=1.10, line_mm=0.34, angle_deg=45.0)
            b = apply_lines(zone, px_per_mm=px, pitch_mm=1.10, line_mm=0.34, angle_deg=135.0)
            res = a
            res.mask = a.mask | b.mask  # type: ignore[attr-defined]
            res.texture_type = "cross45"  # type: ignore[attr-defined]
        elif mode == "lines_hi":
            res = apply_lines(zone, px_per_mm=px, pitch_mm=1.00, line_mm=0.52, angle_deg=45.0)
        else:
            res = apply_lines(zone, px_per_mm=px, pitch_mm=1.10, line_mm=0.34, angle_deg=45.0)
        screen |= res.mask
        report.append((mode, int(zone.sum()), int(res.mask.sum()), f"{res.coverage_after:.3f}"))

    # 亮部直接实心白（原本就是白的地方）
    bright_zone = copper & (lum >= 0.66)
    screen |= bright_zone

    print("明度分区 -> 叠线结果：")
    for mode, zin, zout, cov in report:
        print(f"  {mode:<10} 区域 {zin:>8} px -> 白线 {zout:>8} px  (占空比 {cov})")
    print(f"  实心白(亮部) 区域 {int(bright_zone.sum()):>8} px")

    silk = white_block | screen
    Image.fromarray((silk * 255).astype(np.uint8)).save(OUT / "02_silk_with_screen.png")
    Image.fromarray((white_block * 255).astype(np.uint8)).save(OUT / "03_silk_plain.png")

    # ---- 合成：丝印盖在铜上（不挖底层，这才是真实物理）----
    def compose(silk_mask: np.ndarray) -> Image.Image:
        canvas = np.zeros((H, W, 3), dtype=np.uint8)
        canvas[:] = hex_rgb(layer_specs.LAYER_SPECS["black_purple"].color)
        for key in ("gold", "red_purple"):
            m = visual[key]
            canvas[m] = hex_rgb(layer_specs.LAYER_SPECS[key].color)
        canvas[silk_mask] = hex_rgb(layer_specs.LAYER_SPECS["white"].color)
        return Image.fromarray(canvas)

    plain = compose(white_block)
    tonal = compose(silk)
    plain.save(OUT / "04_composite_plain.png")
    tonal.save(OUT / "04_composite_tonal.png")

    sheet = Image.new("RGB", (W * 2 + 24, H), (245, 245, 245))
    sheet.paste(plain, (0, 0))
    sheet.paste(tonal, (W + 24, 0))
    sheet.save(OUT / "05_side_by_side.png")

    print(f"\n白丝印层：纯色版 {white_block.mean():.3f} -> 叠线版 {silk.mean():.3f}")
    print(f"对照图：{OUT / '05_side_by_side.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
