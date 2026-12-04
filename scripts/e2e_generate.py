"""端到端：参考图 → 四色风险 → 补强提示词 → Qwen 生图 → 四色分层。

这才是能评价"还原度"的链路。之前那份 bench 把参考图直接喂进分层阶段，
跳过了生图，测出来的是"拿非四色图硬做四色"，没有意义。

流程
----
1. `assess_image` 算四色风险（白压白 / 浅色缺层次）
2. 把风险翻译成提示词补强（`prompt_addendum`），拼进 BASE_PROMPT
3. ComfyUI `edit` 工作流：参考图 + 提示词 → 生成的图
4. 对**生成的图**再评估一次四色风险（对比参考图，看有没有改善）
5. 把生成的图跑一遍分层，得到成板材质预览

判读
----
* `参考图风险` vs `生成图风险`：生图有没有把白压白解掉
* `生成图白占比`：应当明显低于参考图
* 分层的覆盖率偏差：管线有没有忠实转换

用法
----
    python scripts/e2e_generate.py --images bench/images/03_liz.jpg bench/images/01_miku.png
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pcb_art.comfy_client import ComfyClient  # noqa: E402
from pcb_art.config import load_config  # noqa: E402
from pcb_art.four_color import BASE_PROMPT, assess_image, prompt_addendum  # noqa: E402
from pcb_art.log import Logger  # noqa: E402
from pcb_art.manufacturing import rasterize_polys  # noqa: E402
from pcb_art.pipeline import PipelineOptions, generate_layers  # noqa: E402
from pcb_art.svg_layers import parse_svg_paths  # noqa: E402

OUT = ROOT / "tmp" / "e2e"
FILES = {"white": "white_silkscreen", "purple": "purple_top_art", "gold": "gold_exposed_copper"}


def hex_rgb(v: str) -> tuple[int, int, int]:
    v = v.lstrip("#")
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def material_from_svgs(layer_dir: Path, size: tuple[int, int], palette: dict) -> np.ndarray:
    h, w = size
    masks = {}
    for key, name in FILES.items():
        svg = layer_dir / f"{name}.svg"
        if not svg.exists():
            masks[key] = np.zeros((h, w), bool)
            continue
        polys, (bw, bh) = parse_svg_paths(svg.read_text(encoding="utf-8"))
        m = rasterize_polys(polys, bw, bh, w / bw)
        if m.shape != (h, w):
            m = np.asarray(Image.fromarray(m.astype(np.uint8) * 255).resize((w, h))) > 127
        masks[key] = m
    out = np.zeros((h, w, 3), np.uint8)
    out[:, :] = hex_rgb(palette["black_purple"])
    out[masks["purple"] | masks["gold"]] = hex_rgb(palette["red_purple"])
    out[masks["gold"]] = hex_rgb(palette["gold"])
    out[masks["white"]] = hex_rgb(palette["white"])
    return out


def fit_view(path: Path, size: tuple[int, int]) -> np.ndarray:
    from pcb_art.pipeline import fit_to_board, load_source_image

    return np.asarray(fit_to_board(load_source_image(path), size[0], size[1], mode="cover"), np.uint8)


def contact_sheet(rows: list[tuple[str, list[Image.Image]]], dest: Path) -> Path:
    scale = 0.30
    pad, label_h = 10, 22
    panels = []
    for name, imgs in rows:
        small = [im.resize((int(im.width * scale), int(im.height * scale)), Image.LANCZOS) for im in imgs]
        panels.append((name, small))
    tw = max(p.width for _, ps in panels for p in ps)
    th = max(p.height for _, ps in panels for p in ps)
    canvas = Image.new("RGB", (len(panels[0][1]) * tw + (len(panels[0][1]) + 1) * pad,
                               len(panels) * (th + label_h + pad) + pad), (26, 26, 26))
    d = ImageDraw.Draw(canvas)
    for i, (name, ps) in enumerate(panels):
        y = pad + i * (th + label_h + pad)
        d.text((pad, y), name, fill=(230, 230, 230))
        for j, p in enumerate(ps):
            canvas.paste(p, (pad + j * (tw + pad), y + label_h))
    dest.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(dest)
    return dest


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", nargs="*", default=None)
    ap.add_argument("--seed", type=int, default=20261203)
    args = ap.parse_args()

    config = load_config(None)
    W, H = config.board.width_px, config.board.height_px
    palette = config.palette.as_dict()
    images = [Path(p) for p in (args.images or [
        str(ROOT / "bench" / "images" / "03_liz.jpg"),
        str(ROOT / "bench" / "images" / "01_miku.png"),
    ])]

    client = ComfyClient(config, Logger(config.logs_root, echo=True))
    rows = []
    summary = []

    for img in images:
        name = img.stem
        out_dir = OUT / name
        out_dir.mkdir(parents=True, exist_ok=True)
        print(f"\n=== {name} ===", flush=True)

        ref_risk = assess_image(img, config)
        addendum = prompt_addendum(ref_risk)
        prompt = BASE_PROMPT.format(addendum=addendum)
        (out_dir / "prompt.md").write_text(prompt, encoding="utf-8")
        print(f"  参考图风险: 白{ref_risk.light_frac*100:.1f}% "
              f"fused={ref_risk.fused_light} flat={ref_risk.flattened_light}", flush=True)

        dest = out_dir / "generated.png"
        t0 = time.time()
        result = client.generate(
            prompt=prompt,
            seed=args.seed,
            reference_images=[img],
            dest=dest,
            mode="edit",
            max_pixels=config.image.final_max_pixels,
        )
        print(f"  生图完成 {time.time()-t0:.1f}s → {dest}", flush=True)

        gen_risk = assess_image(dest, config)
        print(f"  生成图风险: 白{gen_risk.light_frac*100:.1f}% "
              f"fused={gen_risk.fused_light} flat={gen_risk.flattened_light}", flush=True)

        opts = PipelineOptions.from_config(config, fit_mode="cover")
        manifest = generate_layers(dest, out_dir / "layers", opts)
        mat = material_from_svgs(out_dir / "layers", (H, W), palette)
        Image.fromarray(mat).save(out_dir / "materials.png")

        rows.append((name, [
            Image.fromarray(fit_view(img, (W, H))),
            Image.fromarray(fit_view(dest, (W, H))),
            Image.fromarray(mat),
        ]))
        summary.append({
            "image": name,
            "reference": ref_risk.as_dict(),
            "generated": gen_risk.as_dict(),
            "prompt_addendum": addendum,
            "generate_seconds": round(time.time() - t0, 1),
            "layers": [
                {"name": l["name"], "coverage": (l.get("stats") or {}).get("coverage")}
                for l in manifest.get("layers", [])
            ],
        })

    sheet = contact_sheet(rows, OUT / "contact_sheet.png")
    (OUT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("\n\n%-16s %10s %10s %10s %10s" % ("图", "参考白%", "生成白%", "参考fused", "生成fused"))
    for s in summary:
        print("%-16s %10.1f %10.1f %10s %10s" % (
            s["image"],
            s["reference"]["light_frac"] * 100,
            s["generated"]["light_frac"] * 100,
            s["reference"]["fused_light"],
            s["generated"]["fused_light"],
        ))
    print(f"\n对照图（参考 | 生成 | 成板材质）：{sheet}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
