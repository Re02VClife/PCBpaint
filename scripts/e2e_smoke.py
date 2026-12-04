"""端到端冒烟：合成一张四色样图 → 跑完整分层 → 校验产物。

不依赖 ComfyUI、不依赖 EDA，用来在任何时候验证图像流水线是否还完整。

    .\\.venv\\Scripts\\python.exe scripts\\e2e_smoke.py
    .\\.venv\\Scripts\\python.exe scripts\\e2e_smoke.py --keep

成功退出码 0；任何断言失败非 0。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
from PIL import Image, ImageDraw

from pcb_art.config import load_config
from pcb_art.pipeline import PipelineOptions, generate_layers

PALETTE = {
    "white": (0xF5, 0xF3, 0xED),
    "red_purple": (0xA3, 0x4A, 0x82),
    "black_purple": (0x29, 0x23, 0x33),
    "gold": (0xD9, 0xA3, 0x3B),
}


def synth_artwork(width: int = 900, height: int = 1430) -> Image.Image:
    """造一张有明确色块、有大面积、也有文字感笔画的四色图。"""
    img = Image.new("RGB", (width, height), PALETTE["black_purple"])
    d = ImageDraw.Draw(img)

    # 背景大色块
    d.rectangle([0, 0, width, int(height * 0.42)], fill=PALETTE["red_purple"])
    # 主体圆形（金）
    cx, cy, r = width // 2, int(height * 0.46), int(width * 0.33)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=PALETTE["gold"])
    # 内部挖空（深紫）—— 制造孔洞
    r2 = int(r * 0.55)
    d.ellipse([cx - r2, cy - r2, cx + r2, cy + r2], fill=PALETTE["black_purple"])
    # 白色"文字"笔画（粗条，避免被 min_feature 判死）
    for i, ch in enumerate([0.72, 0.78, 0.84, 0.90]):
        y = int(height * ch)
        w = int(width * (0.12 if i % 2 == 0 else 0.05))
        d.rectangle([int(width * 0.5) - w // 2, y, int(width * 0.5) + w // 2, y + int(height * 0.03)],
                    fill=PALETTE["white"])
    # 白色边框
    d.rectangle([8, 8, width - 9, height - 9], outline=PALETTE["white"], width=10)
    return img


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="保留中间产物")
    ap.add_argument("--out", default=None, help="输出目录（默认临时目录）")
    args = ap.parse_args()

    config = load_config(ROOT / "config.yaml")
    out_dir = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="pcb_art_smoke_"))
    out_dir.mkdir(parents=True, exist_ok=True)

    src = out_dir / "synthetic_source.png"
    synth_artwork().save(src)
    print(f"[1/4] 合成样图 {src} ({Image.open(src).size})")

    options = PipelineOptions.from_config(config)
    print(f"[2/4] 画布 {options.width_px}×{options.height_px} px  "
          f"({options.board_width_mm}×{options.board_height_mm} mm @ {options.dpi}dpi)")

    manifest = generate_layers(src, out_dir / "layers", options)
    print("[3/4] 分层完成")

    # ---- 断言 ----
    failures: list[str] = []
    layers_dir = out_dir / "layers"
    for layer in manifest["layers"]:
        png = layers_dir / layer["png"]
        if not png.exists():
            failures.append(f"缺少 {png.name}")
            continue
        im = Image.open(png)
        if im.size != (options.width_px, options.height_px):
            failures.append(f"{png.name} 尺寸 {im.size} != 画布 {(options.width_px, options.height_px)}")
        if im.mode != "RGBA":
            failures.append(f"{png.name} 模式 {im.mode} != RGBA")
        if layer["svg"]:
            svg = layers_dir / layer["svg"]
            if not svg.exists():
                failures.append(f"缺少 {svg.name}")
            else:
                from pcb_art.vectorizer import svg_dimensions

                dims = svg_dimensions(svg)
                if dims is None:
                    failures.append(f"{svg.name} 读不出 viewBox/尺寸")
                else:
                    w, h, unit = dims
                    if abs(w - options.board_width_mm) > 0.01 or abs(h - options.board_height_mm) > 0.01:
                        failures.append(
                            f"{svg.name} 尺寸 {w}×{h} 与板子 "
                            f"{options.board_width_mm}×{options.board_height_mm}mm 不符"
                        )
                    if unit != "mm":
                        failures.append(f"{svg.name} 单位是 {unit}，应为 mm")
                text = svg.read_text(encoding="utf-8")
                if "stroke=" in text:
                    failures.append(f"{svg.name} 含 stroke（本项目只允许填充）")

    if not (layers_dir / "layer_manifest.json").exists():
        failures.append("缺少 layer_manifest.json")

    comp = layers_dir / "diagnostics" / "composite.png"
    if not comp.exists():
        failures.append("缺少 composite.png")

    print("[4/4] 校验")
    print(json.dumps({k: v for k, v in manifest.get("validation", {}).items() if k != "issues"},
                     ensure_ascii=False, indent=2))
    for layer in manifest["layers"]:
        st = layer.get("stats", {})
        print(f"  {layer['name']:<22} cov={st.get('coverage', 0):.3f} "
              f"frag={st.get('fragments', 0):<5} minf={st.get('min_feature_mm', 0):.3f}mm "
              f"→ {layer['eda']['target']}")

    if failures:
        print("\n✗ 失败：")
        for f in failures:
            print("  -", f)
        return 1

    print(f"\n✓ 端到端通过。产物：{layers_dir}")
    if not args.keep and not args.out:
        shutil.rmtree(out_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
