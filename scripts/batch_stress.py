"""随机抽 N 张参考图跑完整链路，检验方案是否只在调参那几张上成立。

    python scripts/batch_stress.py --count 10 --seed 20261130

流程：随机抽样 → ComfyUI 出图 → 四色分层（最终参数）→ 记录指标 + 失败原因。

为什么需要：之前所有参数都是在 1~5 张图上调的，很容易过拟合。这里用**没看过
的图**跑一遍，成功率、指标分布、失败模式才是真实水平。

输出：
    tmp/stress10/<序号>_<图名>/preview.png       AI 出图
    tmp/stress10/<序号>_<图名>/layers/...        分层产物
    tmp/stress10/results.json                   结构化结果
    tmp/stress10/contact_sheet.png              对照表（成功/失败一眼可见）
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont

from pcb_art.comfy_client import ComfyClient
from pcb_art.config import load_config
from pcb_art.log import NullLogger
from pcb_art.pipeline import PipelineOptions, generate_layers

POOL = Path(r"D:\Pictures\番")
PROMPT = ROOT / "bench" / "prompt_thick_lines.md"
OUT = ROOT / "tmp" / "stress10"

#: 已参与过调参的图，排除掉才能真正检验泛化
EXCLUDE = {
    "20190514233340_kpmfe.jpg",
    "1703136251_712125.jpg",
    "20210727134750_c5eaa.jpg",
    "b799dbe9619b4d2abe6cc5e435b7ecdc3071405266318021533.jpg",
    "HM-0Yb3bcAAmXrx.jpg",
}


def _count(issues, severity: str) -> int:
    """issues 可能是 dict 列表，也可能是 "layer/code: msg" 这种字符串列表。"""
    n = 0
    for x in issues or []:
        if isinstance(x, dict):
            if x.get("severity") == severity:
                n += 1
        elif isinstance(x, str) and x.lower().startswith(("[", severity)):
            n += 1
    return n


def candidates() -> list[Path]:
    out: list[Path] = []
    for p in sorted(POOL.iterdir()):
        if not p.is_file() or p.name in EXCLUDE:
            continue
        try:
            with Image.open(p) as im:
                w, h = im.size
        except Exception:  # noqa: BLE001 - avif/heif 之类读不了就跳过
            continue
        ratio = w / h if h else 0
        # 竖版、比例接近板型、宽度够看清细节
        if 0.5 <= ratio <= 1.05 and w >= 400:
            out.append(p)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--seed", type=int, default=20261130)
    ap.add_argument("--skip-generate", action="store_true")
    args = ap.parse_args()

    pool = candidates()
    print(f"候选池 {len(pool)} 张（已排除调参用过的图）")
    random.seed(args.seed)
    sample = random.sample(pool, min(args.count, len(pool)))
    print(f"随机抽 {len(sample)} 张，seed={args.seed}\n")

    cfg = load_config()
    options = PipelineOptions.from_config(cfg)
    logger = NullLogger()
    client = None if args.skip_generate else ComfyClient(cfg, logger)
    prompt = PROMPT.read_text(encoding="utf-8").strip()

    OUT.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []

    for i, src in enumerate(sample, 1):
        name = f"{i:02d}_{src.stem[:22]}"
        work = OUT / name
        work.mkdir(parents=True, exist_ok=True)
        entry: dict = {"name": name, "ref": str(src), "ok": False, "error": None}
        t0 = time.time()
        print(f"[{i}/{len(sample)}] {src.name}")
        try:
            preview = work / "preview.png"
            if args.skip_generate and preview.exists():
                print("   复用已有 preview")
            else:
                assert client is not None
                res = client.generate(
                    prompt=prompt,
                    seed=424242,
                    reference_images=[src],
                    dest=preview,
                    mode="finalize",
                    max_pixels=cfg.image.final_max_pixels,
                )
                preview = res.image
                print(f"   出图 {res.elapsed_s:.1f}s")
            manifest = generate_layers(preview, work / "layers", options, logger=logger)
            layers = {l["name"]: l["stats"] for l in manifest["layers"]}
            issues = manifest.get("validation", {}).get("issues", [])
            entry.update(
                ok=True,
                layers={k: {"cov": v["coverage"], "frag": v["fragments"]} for k, v in layers.items()},
                # pipeline 在出现 error 级问题时会直接 raise，能走到这里就说明
                # 没有阻断性问题；issues 里剩下的按提示计。
                errors=0,
                warnings=len(issues or []),
                issues_sample=[str(x)[:120] for x in (issues or [])[:3]],
                composite=str(work / "layers" / "diagnostics" / "composite.png"),
            )
            print("   ✓ 分层完成  "
                  + " ".join(f"{k[:10]}={v['coverage']:.2f}" for k, v in layers.items()))
        except Exception as exc:  # noqa: BLE001 - 单张失败不影响其它
            entry["error"] = f"{type(exc).__name__}: {exc}"[:300]
            print(f"   ✗ {entry['error']}")
            traceback.print_exc(limit=1)
        entry["elapsed_s"] = round(time.time() - t0, 1)
        results.append(entry)

    (OUT / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    sheet(results, OUT / "contact_sheet.png")

    ok = sum(1 for r in results if r["ok"])
    print(f"\n成功 {ok}/{len(results)}；结果 {OUT / 'results.json'}")
    return 0


def sheet(results: list[dict], dest: Path, thumb_h: int = 620) -> None:
    tiles: list[tuple[str, Image.Image, bool]] = []
    for r in results:
        src = Path(r.get("composite") or "")
        if not r["ok"] or not src.exists():
            continue
        tiles.append((r["name"], Image.open(src).convert("RGB"), True))
    if not tiles:
        return
    cols = min(5, len(tiles))
    rows = (len(tiles) + cols - 1) // cols
    w = int(tiles[0][1].width * thumb_h / tiles[0][1].height)
    cell_w, cell_h = w + 10, thumb_h + 26
    img = Image.new("RGB", (cols * cell_w, rows * cell_h + 8), (245, 245, 245))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 14)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    for i, (name, im, _) in enumerate(tiles):
        x, y = (i % cols) * cell_w + 5, (i // cols) * cell_h + 22
        im.thumbnail((w, thumb_h), Image.LANCZOS)
        img.paste(im, (x, y))
        draw.text((x, y - 17), name, fill=(20, 20, 20), font=font)
    img.save(dest)
    print(f"对照表 {dest}")


if __name__ == "__main__":
    raise SystemExit(main())
