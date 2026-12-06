"""把一批插画批量转换成「PCB 艺术画」成品：每张图 4 个 PNG。

> 兼容入口。新代码请用 ``python -m pcb_paint``（色号库可编辑、5 色语义）：
> ``palettes/pcb_colors.json`` + ``pcb_paint/``。
> 本脚本保留 11 个自拟色系，用于复跑早期成品；逻辑与插件同源。

产物（每个子目录，尺寸严格等于原图）：
    00_转换图.png     按选定 PCB 色系合成的成品效果图
    01_分层_丝印.png  丝印层（基板色底 + 丝印色）
    02_分层_铜.png    阻焊覆盖下的铜（基板色底 + 阻焊色）
    03_分层_露铜.png  阻焊开窗处的裸铜（基板色底 + 金属色）

流程：
    原图 → Qwen 四色平涂重绘（按色系提示词）→ 缩放回原图尺寸
         → Lab 四色量化 → 视觉层蒙版 → 3 张分层 PNG + 合成图

用法：
    python scripts/batch_to_png.py --start 1 --count 5
    python scripts/batch_to_png.py --start 6 --count 5 --palettes 06:blue,07:green
    python scripts/batch_to_png.py --start 1 --count 5 --reuse        # 复用已生成的稿
    python scripts/batch_to_png.py --start 1 --count 5 --skip-generate # 只用已有生成稿

注意：本脚本不写 EDA、不产出 SVG 到成品目录（中间产物在 _work/ 下）。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pcb_art.comfy_client import ComfyClient  # noqa: E402
from pcb_art.config import load_config  # noqa: E402
from pcb_art.log import NullLogger  # noqa: E402
from pcb_art.pipeline import PipelineOptions, generate_layers  # noqa: E402

SRC_DIR = Path(r"D:\Pictures\二")
OUT_DIR = SRC_DIR / "_PCB成品"
DPI = 542.0

# --------------------------------------------------------------------------
# 色系库：一种 PCB = 丝印 + 基板 + 阻焊 + 金属
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class PcbPalette:
    slug: str
    label: str
    silk: str
    base: str
    resist: str
    gold: str
    silk_name: str
    base_name: str
    resist_name: str
    gold_name: str
    hint: str

    @property
    def quantize_map(self) -> dict[str, str]:
        # key 是 pipeline 的语义槽：white=丝印，black_purple=基板，
        # red_purple=阻焊下的铜，gold=露铜
        return {
            "white": self.silk,
            "black_purple": self.base,
            "red_purple": self.resist,
            "gold": self.gold,
        }

    def prompt(self) -> str:
        if self.slug == "white":
            return f"""把图1重绘成一张嘉立创 PCB 丝印艺术海报，严格四色平涂、复古丝网印刷风格。
{self.hint}

【颜色】整张图只允许四种颜色，不许出现第五种：
{self.silk_name} {self.silk}（丝印油墨，最深，用于轮廓线与细节）、
{self.base_name} {self.base}（板底，浅灰）、
{self.resist_name} {self.resist}（主体色，最亮的米白）、
{self.gold_name} {self.gold}（少量点缀）。
全部是纯色实心块，不要渐变、不要阴影、不要高光、不要颗粒噪点。

【线条必须粗】这是要印在电路板上的丝印图，最细的线不能细于画面宽度的百分之一。
所有主体轮廓都用很粗的近黑线条。头发画成整块色块，不要一丝丝的细线。

【配色关系】主体（皮肤、衣服、头发的大块）用{self.resist_name}，至少占画面三成；
近黑只用于轮廓、眼睛、阴影细节，占一到两成；
{self.base_name}只用于背景与暗部，至少占画面一成五，不要大面积铺开。

【背景】人物背后的背景必须用{self.base_name}中灰色，至少占画面一成五；
背景不要用{self.resist_name}瓷白，否则人物会和背景糊成一片。

【构图】严格保留原图的构图、人物数量与姿态，满构图不要留白边框。
整幅画面从上到下都要撑满，不要出现大片空白的天空、地面或背景。
绝对不要画电路板走线、导线、焊盘、过孔、网格、网点、噪点、纹理；背景只能是干净的纯色块。

【保留】参考图里人物的发型剪影、姿态、主要服饰特征和构图关系。
不要画边框、水印、多余文字。
"""
        return f"""把图1重绘成一张嘉立创 PCB 丝印艺术海报，严格四色平涂、复古丝网印刷风格。
{self.hint}

【颜色】整张图只允许四种颜色，不许出现第五种：
{self.silk_name} {self.silk}（丝印油墨，最亮）、
{self.base_name} {self.base}（板底，最暗）、
{self.resist_name} {self.resist}（阻焊下的铜，主体色）、
{self.gold_name} {self.gold}（金属点缀）。
全部是纯色实心块，不要渐变、不要阴影、不要高光、不要颗粒噪点。

【四色比例】{self.resist_name}至少占画面三成（人物与大面积色块用它）；
{self.silk_name}只用于皮肤、眼白、高光、浅色衣物，占一到三成，背景与大面积衣物不要用白；
{self.base_name}只做板底与暗部，不超过四成；{self.gold_name}用于装饰、配件、高光，占半成到一成。

【背景】人物背后的背景必须用{self.base_name}纯色板底，至少占画面一成五；
背景不要用{self.resist_name}或{self.silk_name}，否则人物会和背景糊成一片。

【皮肤】人物的皮肤（脸、手、腿）、眼白、牙齿必须用{self.silk_name}，不要染成其他颜色。

【线条必须粗】这是要印在电路板上的丝印图，最细的线不能细于画面宽度的百分之一。
所有主体轮廓都用很粗的{self.base_name}线条。头发画成整块色块，不要一丝丝的细线；
不要画发丝、睫毛、衣纹这类细线。

【金色】{self.gold_name}只用于小配件、首饰、鞋包、高光，最多占画面一成，
不要金色边框，不要大面积金色花纹。

【构图】严格保留原图的构图、人物数量与姿态，满构图不要留白边框。
整幅画面从上到下都要撑满，不要出现大片空白的天空、地面或背景。
绝对不要画电路板走线、导线、焊盘、过孔、网格、网点、噪点、纹理；背景只能是干净的纯色块。

【配色要反过来想】{self.base_name}在板子上等于"没有材料"的底色，
所以人物主体不能用{self.base_name}，否则会和背景糊成一片；主体用{self.resist_name}。

【保留】参考图里人物的发型剪影、姿态、主要服饰特征和构图关系。
不要画边框、水印、多余文字。
"""


PALETTES: dict[str, PcbPalette] = {
    "purple": PcbPalette(
        "purple", "紫罗兰", "#F5F3ED", "#292333", "#A34A82", "#D9A43B",
        "米白", "深紫黑", "紫红", "暗金",
        "复古紫铜板：紫色阻焊 + 金色沉金，适合暖色、黑红、华丽题材。",
    ),
    "blue": PcbPalette(
        "blue", "海蓝", "#F5F3ED", "#17233A", "#3B7DD8", "#E0B04A",
        "米白", "深蓝黑", "海蓝", "暗金",
        "清爽海蓝板：蓝色阻焊 + 金色点缀，适合蓝发、水、天空、冷色调。",
    ),
    "violet": PcbPalette(
        "violet", "暗夜紫", "#E8E6F0", "#1A1024", "#5E3A8A", "#D9A43B",
        "米白", "深紫黑", "暗紫", "暗金",
        "暗夜紫板：深紫阻焊 + 金色，适合夜景、舞台、梦幻、暗色调。",
    ),
    "green": PcbPalette(
        "green", "苔绿", "#F2F5E9", "#0F2018", "#2E8B57", "#D9A43B",
        "米白", "深墨绿", "苔绿", "暗金",
        "经典绿板：绿色阻焊 + 金色，适合自然、户外、绿色主导的画面。",
    ),
    "red": PcbPalette(
        "red", "赤红", "#FFF4E6", "#2A1210", "#B03A2E", "#E8C05A",
        "米白", "深棕黑", "赤红", "浅金",
        "赤红板：红色阻焊 + 浅金，适合热血、黑红、庆典题材。",
    ),
    "pink": PcbPalette(
        "pink", "樱粉", "#FFF6F8", "#3A1F2A", "#D98BA8", "#E8C05A",
        "米白", "深玫瑰黑", "樱粉", "浅金",
        "樱粉板：粉色阻焊 + 浅金，适合甜美、粉色、少女题材。",
    ),
    "black": PcbPalette(
        "black", "曜黑", "#F2F2F0", "#050507", "#4A4A52", "#E3B85A",
        "米白", "纯黑", "石墨灰", "香槟金",
        "哑光黑板：黑色阻焊 + 香槟金，适合黑白、冷峻、极简题材。",
    ),
    "white": PcbPalette(
        "white", "瓷白", "#1C1C1E", "#8A857A", "#EDEAE2", "#C9A227",
        "近黑", "中灰", "瓷白", "古金",
        "白阻焊板：米白阻焊 + 黑色丝印 + 古金，适合明亮、留白、极简题材。",
    ),
    "cyan": PcbPalette(
        "cyan", "青瓷", "#EAF6F4", "#102A2A", "#2AA198", "#E0B04A",
        "米白", "墨青黑", "青瓷绿", "暗金",
        "青瓷板：青绿色阻焊 + 金色，适合清爽、蓝绿、水色题材。",
    ),
    "sand": PcbPalette(
        "sand", "砂金", "#FFF6E0", "#241608", "#B5762F", "#F2D47A",
        "米白", "深棕黑", "砂金", "亮金",
        "砂金板：古铜金阻焊 + 亮金，适合暖色、黄昏、复古题材。",
    ),
    "orange": PcbPalette(
        "orange", "暖橙", "#FFF3E8", "#2A1508", "#D2691E", "#F0D080",
        "米白", "深棕黑", "暖橙", "亮金",
        "暖橙板：橙色阻焊 + 亮金，适合暖阳、棕发、秋色题材。",
    ),
}

#: 按序号（1 起）的色系计划。未列出的图默认 purple。
PALETTE_PLAN: dict[int, str] = {
    1: "red",
    2: "black",
    3: "blue",
    4: "blue",
    5: "green",
    6: "blue",
    7: "cyan",
    8: "purple",
    9: "pink",
    10: "white",
    11: "cyan",
    12: "violet",
    13: "violet",
    14: "green",
    15: "orange",
    16: "red",
    17: "violet",
    18: "blue",
    19: "pink",
    20: "sand",
    21: "violet",
    22: "green",
}

FILES = {
    "silk": "white_silkscreen.png",
    "copper": "purple_top_art.png",
    "gold": "gold_exposed_copper.png",
}


def hex_to_rgb(v: str) -> tuple[int, int, int]:
    v = v.lstrip("#")
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as im:
        return im.size


def fit_generated(gen: Path, size: tuple[int, int]) -> Image.Image:
    """把生成稿按 cover 缩放/裁切到原图尺寸（比例一致时就是等比缩放）。"""
    img = Image.open(gen)
    img = img.convert("RGBA")
    base = Image.new("RGB", img.size, (255, 255, 255))
    base.paste(img, mask=img.split()[-1])
    return ImageOps.fit(base, size, Image.LANCZOS, centering=(0.5, 0.5))


def alpha_of(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGBA"))[..., 3] > 0


def write_layer(mask: np.ndarray, color: str, base: str, dest: Path) -> None:
    arr = np.zeros((*mask.shape, 3), dtype=np.uint8)
    arr[:, :] = hex_to_rgb(base)
    arr[mask] = hex_to_rgb(color)
    Image.fromarray(arr, "RGB").save(dest, optimize=True)


def render_outputs(layer_dir: Path, palette: PcbPalette, out_dir: Path) -> dict:
    masks = {k: alpha_of(layer_dir / v) for k, v in FILES.items()}
    h, w = masks["silk"].shape
    copper = masks["copper"] | masks["gold"]

    canvas = np.zeros((h, w, 3), dtype=np.uint8)
    canvas[:, :] = hex_to_rgb(palette.base)
    canvas[copper] = hex_to_rgb(palette.resist)
    canvas[masks["gold"]] = hex_to_rgb(palette.gold)
    canvas[masks["silk"]] = hex_to_rgb(palette.silk)

    Image.fromarray(canvas, "RGB").save(out_dir / "00_转换图.png", optimize=True)
    write_layer(masks["silk"], palette.silk, palette.base, out_dir / "01_分层_丝印.png")
    write_layer(copper, palette.resist, palette.base, out_dir / "02_分层_铜.png")
    write_layer(masks["gold"], palette.gold, palette.base, out_dir / "03_分层_露铜.png")

    return {
        "canvas": [w, h],
        "coverage": {
            "base": round(float(1 - copper.mean() - (masks["silk"] & ~copper).mean()), 4),
            "resist": round(float((copper & ~masks["gold"]).mean()), 4),
            "gold": round(float(masks["gold"].mean()), 4),
            "silk": round(float(masks["silk"].mean()), 4),
        },
        "fragments": {
            "silk": int(_fragments(masks["silk"])),
            "copper": int(_fragments(copper)),
            "gold": int(_fragments(masks["gold"])),
        },
    }


def _fragments(mask: np.ndarray) -> int:
    import cv2

    n, _ = cv2.connectedComponents(mask.astype(np.uint8), connectivity=8)
    return max(0, n - 1)


def contact_sheet(items: list[dict], dest: Path, thumb_h: int = 300) -> None:
    rows = []
    for item in items:
        out = Path(item["out_dir"])
        cells = []
        for label, path in (
            ("原图", Path(item["source"])),
            ("转换图", out / "00_转换图.png"),
            ("丝印", out / "01_分层_丝印.png"),
            ("铜", out / "02_分层_铜.png"),
            ("露铜", out / "03_分层_露铜.png"),
        ):
            if not path.exists():
                cells.append((label, None))
                continue
            im = Image.open(path).convert("RGB")
            im.thumbnail((thumb_h * 2, thumb_h), Image.LANCZOS)
            cells.append((label, im.copy()))
        if any(im for _, im in cells):
            rows.append((item["title"], cells))

    if not rows:
        return
    pad, label_h = 8, 20
    tw = max(im.width for _, cells in rows for _, im in cells if im)
    cols = 5
    cell_w, cell_h = max(tw, 150) + pad, thumb_h + label_h + pad
    width = cols * cell_w + pad
    height = len(rows) * cell_h + pad
    sheet = Image.new("RGB", (width, height), (245, 245, 245))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 13)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    for r, (title, cells) in enumerate(rows):
        y = pad + r * cell_h
        draw.text((pad, y), title, fill=(20, 20, 20), font=font)
        for c, (label, im) in enumerate(cells):
            x = pad + c * cell_w
            if im is None:
                continue
            sheet.paste(im, (x + (cell_w - im.width) // 2, y + label_h))
            draw.text((x, y + label_h + 2), label, fill=(90, 90, 90), font=font)
    sheet.save(dest)
    print(f"对照表：{dest}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=1, help="从第几张开始（1 起）")
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--palettes", default="", help="覆盖色系，如 06:blue,07:green")
    ap.add_argument("--reuse", action="store_true", help="复用已有的 generated.png")
    ap.add_argument("--skip-generate", action="store_true", help="完全不生图（必须有 generated.png）")
    ap.add_argument("--seed", type=int, default=20261206)
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    args = ap.parse_args()

    overrides = {}
    for part in filter(None, args.palettes.split(",")):
        idx, slug = part.split(":")
        overrides[int(idx)] = slug.strip()

    cfg = load_config()
    client = None if args.skip_generate else ComfyClient(cfg, NullLogger())
    logger = NullLogger()

    sources = sorted(p for p in SRC_DIR.iterdir() if p.is_file())
    selected = sources[args.start - 1: args.start - 1 + args.count]
    if not selected:
        print("没有选中任何图")
        return 1

    args.out.mkdir(parents=True, exist_ok=True)
    results_path = args.out / "results.json"
    results: list[dict] = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else []
    by_index = {r["index"]: r for r in results}

    batch_items: list[dict] = []
    for offset, src in enumerate(selected):
        index = args.start + offset
        slug = overrides.get(index) or PALETTE_PLAN.get(index, "purple")
        palette = PALETTES[slug]
        title = f"{index:02d} {src.stem[:26]}"
        out_dir = args.out / f"{index:02d}_{src.stem[:28]}"
        work = out_dir / "_work"
        work.mkdir(parents=True, exist_ok=True)

        entry: dict = {
            "index": index,
            "title": title,
            "source": str(src),
            "out_dir": str(out_dir),
            "palette": slug,
            "ok": False,
            "error": None,
        }
        t0 = time.time()
        print(f"\n[{index:02d}] {src.name}  palette={slug}({palette.label})")
        try:
            size = image_size(src)
            entry["size"] = list(size)

            generated = work / "generated.png"
            if generated.exists() and (args.reuse or args.skip_generate):
                print("   复用生成稿")
            else:
                if client is None:
                    raise RuntimeError("没有生成稿，且指定了 --skip-generate")
                prompt = palette.prompt()
                (work / "prompt.md").write_text(prompt, encoding="utf-8")
                gen_t0 = time.time()
                client.generate(
                    prompt=prompt,
                    seed=args.seed,
                    reference_images=[src],
                    dest=generated,
                    mode="edit",
                    max_pixels=cfg.image.final_max_pixels,
                )
                entry["generate_s"] = round(time.time() - gen_t0, 1)
                print(f"   生图 {entry['generate_s']}s")

            fitted_img = fit_generated(generated, size)
            fitted = work / "fitted.png"
            fitted_img.save(fitted)

            opts = PipelineOptions(
                board_width_mm=size[0] / DPI * 25.4,
                board_height_mm=size[1] / DPI * 25.4,
                dpi=int(DPI),
                palette=dict(palette.quantize_map),
                texture_enabled=False,
                halftone_pitch_mm=1.2,
                halftone_dot_mm=0.5,
                quantize=cfg.quantize,
                validation=cfg.validation,
                texture_layers=(),
                style="exact",
                tonal_screen=False,
                min_line_mm=0.0,
                outline_inset_mm=0.0,
                copper_min_island_mm2=0.1,
                denoise_radius=0.0,
                fit_mode="cover",
            )
            layer_dir = work / "layers"
            layer_t0 = time.time()
            try:
                manifest = generate_layers(fitted, layer_dir, opts, logger=logger)
                entry["validate_issues"] = len(manifest.get("validation", {}).get("issues", []))
            except Exception as exc:  # noqa: BLE001
                # PNG 在 raise 之前已经落盘；只有"确实没有 4 张分层 PNG"才算失败。
                need = [layer_dir / v for v in FILES.values()]
                if not all(p.exists() for p in need):
                    raise
                entry["pipeline_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
                print(f"   管线校验未过（PNG 已写出）：{str(exc)[:120]}")
            entry["layers_s"] = round(time.time() - layer_t0, 1)

            metrics = render_outputs(layer_dir, palette, out_dir)
            entry.update(metrics)
            entry["ok"] = True
            print("   分层 " + " ".join(f"{k}={v*100:.1f}%" for k, v in metrics["coverage"].items())
                  + f"  碎片 丝印{metrics['fragments']['silk']} 铜{metrics['fragments']['copper']}")
        except Exception as exc:  # noqa: BLE001 - 单张失败不影响其它
            entry["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            print(f"   ✗ {entry['error']}")
            traceback.print_exc(limit=1)
        entry["elapsed_s"] = round(time.time() - t0, 1)
        by_index[index] = entry
        batch_items.append(entry)

    results = sorted(by_index.values(), key=lambda r: r["index"])
    results_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    ok = sum(1 for r in batch_items if r["ok"])
    print(f"\n本批成功 {ok}/{len(batch_items)}；累计 {sum(1 for r in results if r['ok'])}/{len(results)}")
    contact_sheet(batch_items, args.out / f"contact_{args.start:02d}-{args.start + len(batch_items) - 1:02d}.png")
    return 0 if ok == len(batch_items) else 2


if __name__ == "__main__":
    raise SystemExit(main())
