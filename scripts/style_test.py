"""批量风格试跑：同一套提示词模板跑多张参考图，各自出图 + 分层 + 合成图。

    python scripts/style_test.py
    python scripts/style_test.py --ref "D:\\Pictures\\番\\xxx.jpg" ...

输出到 ``tmp/style_test/<序号>_<图名>/``，并在末尾拼一张对比图
``tmp/style_test/contact_sheet.png``。

设计意图：区分"生图问题"和"分层问题"——每张同时保留 preview（给人看）
与 composite（板上效果），一眼能看出哪一步掉的细节。
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont

from pcb_art.comfy_client import ComfyClient
from pcb_art.config import load_config
from pcb_art.hashing import sha256_file
from pcb_art.log import NullLogger
from pcb_art.pipeline import PipelineOptions, generate_layers

#: 统一的提示词模板。
#:
#: 关键教训（2026-11-30 首批 4 张实测）：平涂海报的默认心智是"白纸黑字"，
#: 而 PCB 是"深色板面 + 浅色丝印"。不显式强制的后果是 AI 画出白底，
#: 量化后 white_silkscreen 覆盖 69%~74%——整板白漆，人物反而被埋掉。
#: 所以第一条必须钉死底色，第二段再交代"米白是最亮的材料、只用它画亮部"。
PROMPT_TEMPLATE = """把图1重绘成一张嘉立创 PCB 丝印艺术图：四阶明度平涂。

【最重要的一条：这是深色板面，不是白纸】
整张图的背景必须是深紫黑 #292333 —— 那是 PCB 的板底（无铜区）。
绝对不要白色或浅色背景。人物、装饰、文字要像丝网印刷印在深色纸上那样，
从这块深色底上"浮"出来。如果画成白底，这张就废了。

【色板】只用这四种颜色，不许出现第五种：
深紫黑 #292333（板底/暗部）、紫红 #A34A82（阻焊下的铜）、暗金 #D9A43B（露铜）、
米白 #F5F3ED（丝印）。米白是"最亮的材料"，只用来画人物最亮的部分和小面积的
文字装饰，不要把大面积区域涂成米白。

【保留】保持图1的构图、人物姿态与可辨识特征。这是"降维"不是"重画"。

【必须做的处理】
1. 每个色块内部必须是完全一致的纯色：不许渐变、不许柔和阴影、不许噪点。
2. 每个物体拆成 2 到 3 个明度层次：暗部用深紫黑、主体用紫红、高光用米白或暗金。
   高光要画成有明确面积的色块，不要画成沿着轮廓边缘的细线。
3. 轮廓线用深紫黑，粗细约画面宽度的百分之一，干净明确。
4. 原图里是浅色的背景（天空、白墙、白底、云）全部改成深紫黑，
   只把其中最有辨识度的形状用暗金或紫红勾出来。

【工艺】木刻版画与丝网印刷的质感：四个明度、硬边色块、粗轮廓线、深底浅图。
不要写实、不要厚涂、不要照片质感、不要赛璐璐动画感。
"""

DEFAULT_REFS = [
    str(ROOT / "projects" / "project_002" / "source" / "original.png"),
    r"D:\Pictures\番\1703136251_712125.jpg",
    r"D:\Pictures\番\20210727134750_c5eaa.jpg",
    r"D:\Pictures\番\b799dbe9619b4d2abe6cc5e435b7ecdc3071405266318021533.jpg",
]


def contact_sheet(entries: list[dict], dest: Path, thumb_h: int = 720) -> Path | None:
    """把若干组（preview / composite）拼成一张对照表。"""
    rows = [e for e in entries if e.get("composite") and Path(e["composite"]).exists()]
    if not rows:
        return None
    cols = 2  # 一行：上 preview、下 composite
    tiles: list[tuple[str, Image.Image]] = []
    for entry in rows:
        for kind in ("preview", "composite"):
            p = entry.get(kind)
            if p and Path(p).exists():
                img = Image.open(p).convert("RGB")
                w = int(img.width * thumb_h / img.height)
                tiles.append((f"{entry['name']} · {kind}", img.resize((w, thumb_h), Image.LANCZOS)))
    if not tiles:
        return None
    per_group = len(tiles) // max(1, len(rows))
    col_w = max(t.width for _, t in tiles) + 16
    row_h = thumb_h + 28
    n_groups = len(rows)
    grid_cols = min(n_groups, 3)
    grid_rows = (n_groups + grid_cols - 1) // grid_cols
    sheet = Image.new("RGB", (grid_cols * col_w, grid_rows * row_h * per_group + 10), (245, 245, 245))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 16)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    idx = 0
    for gi, entry in enumerate(rows):
        gx = (gi % grid_cols) * col_w
        gy = (gi // grid_cols) * row_h * per_group
        for kind in ("preview", "composite"):
            p = entry.get(kind)
            if not (p and Path(p).exists()):
                continue
            img = Image.open(p).convert("RGB")
            w = int(img.width * thumb_h / img.height)
            img = img.resize((w, thumb_h), Image.LANCZOS)
            sheet.paste(img, (gx + 8, gy + 26 + (idx % per_group) * row_h))
            draw.text((gx + 8, gy + 4 + (idx % per_group) * row_h),
                      f"{entry['name']} · {kind}", fill=(20, 20, 20), font=font)
            idx += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(dest)
    return dest


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", action="append", help="参考图路径，可多次")
    ap.add_argument("--out", default=str(ROOT / "tmp" / "style_test"))
    ap.add_argument("--seed", type=int, default=424242)
    ap.add_argument("--skip-generate", action="store_true", help="复用已生成的 preview")
    ap.add_argument("--prompt-file", help="用文件里的提示词覆盖内置模板")
    ap.add_argument("--style", default="flat", choices=["flat", "lineart"])
    ap.add_argument("--dpi", type=float, default=None, help="覆盖工作分辨率")
    ap.add_argument("--min-island-mm2", type=float, default=None)
    args = ap.parse_args()

    prompt = PROMPT_TEMPLATE
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8").strip()
        print(f"提示词来自 {args.prompt_file}（{len(prompt)} 字）")
    refs = args.ref or DEFAULT_REFS
    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)

    config = load_config()
    options = PipelineOptions.from_config(config)
    if args.dpi:
        config.board.dpi = int(args.dpi)
        options = dataclasses.replace(options, dpi=int(args.dpi))
    if args.min_island_mm2 is not None:
        import dataclasses as _dc

        config.validation = _dc.replace(config.validation, min_island_mm2=args.min_island_mm2)
        options = _dc.replace(
            options, validation=_dc.replace(options.validation, min_island_mm2=args.min_island_mm2)
        )
    options = dataclasses.replace(options, style=args.style)
    print(f"画布 {options.width_px}x{options.height_px}  style={options.style}  "
          f"min_island={options.validation.min_island_mm2}")
    logger = NullLogger()
    client = None if args.skip_generate else ComfyClient(config, logger)

    entries: list[dict] = []
    for i, ref in enumerate(refs, 1):
        src = Path(ref)
        name = f"{i:02d}_{src.stem[:24]}"
        work = out_root / name
        work.mkdir(parents=True, exist_ok=True)
        entry: dict = {"name": name, "ref": str(src), "preview": None, "composite": None, "error": None}
        print(f"\n=== [{i}/{len(refs)}] {src.name} -> {name}")
        try:
            if not src.exists():
                raise FileNotFoundError(src)
            preview = work / "preview.png"
            if args.skip_generate and preview.exists():
                print("  复用已有 preview")
            else:
                assert client is not None
                res = client.generate(
                    prompt=prompt,
                    seed=args.seed,
                    reference_images=[src],
                    dest=preview,
                    mode="finalize",
                    max_pixels=config.image.final_max_pixels,
                )
                preview = res.image
                print(f"  生图完成 {res.elapsed_s:.1f}s -> {preview.name}")
            entry["preview"] = str(preview)
            entry["preview_sha256"] = sha256_file(preview)

            manifest = generate_layers(preview, work / "layers", options, logger=logger)
            entry["composite"] = str(work / "layers" / "diagnostics" / "composite.png")
            entry["manifest"] = str(work / "layers" / "layer_manifest.json")
            stats = {l["name"]: {"cov": l["stats"]["coverage"], "frag": l["stats"]["fragments"]}
                     for l in manifest["layers"]}
            entry["stats"] = stats
            entry["issues"] = len(manifest.get("validation", {}).get("issues", []))
            print("  分层完成 " + " ".join(f"{k}={v['cov']:.2f}/{v['frag']}f" for k, v in stats.items()))
        except Exception as exc:  # noqa: BLE001 - 单张失败不影响其他
            entry["error"] = f"{type(exc).__name__}: {exc}"
            print(f"  ✗ {entry['error']}")
            traceback.print_exc()
        entries.append(entry)

    (out_root / "results.json").write_text(
        json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    sheet = contact_sheet(entries, out_root / "contact_sheet.png")
    ok = sum(1 for e in entries if not e["error"])
    print(f"\n完成 {ok}/{len(entries)} 张；对照表：{sheet}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
