"""还原度基准：多张图跑完整管线，量化"看起来像不像原图"。

拆成两个数，否则说不清问题出在哪
--------------------------------
只看"成品 vs 原图"的一个分数，无法判断是**介质**（4 色平面）的锅还是
**管线**（形态学/加粗/矢量化）的锅。所以拆成：

* ``ssim_ideal``  —— 理想四色（只量化、不清理）vs 原图。
  **介质上限**：4 色平面能把这张图保到什么程度。
* ``ssim_actual`` —— 实际产物 vs 原图。端到端。
* ``pipeline_cost`` = ssim_ideal - ssim_actual
  **管线代价**：大于 0.05 就说明后处理在明显啃图。
* ``agreement_actual_vs_ideal`` —— 逐像素按材质归类后的一致率。

另外记录 Gate A 的覆盖率偏差与 Gate D 的窄面积占比，便于横向比较。

用法
----
    python scripts/fidelity_bench.py
    python scripts/fidelity_bench.py --images bench/images/*.png
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, asdict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pcb_art.color_quantize import quantize_lab  # noqa: E402
from pcb_art.config import load_config  # noqa: E402
from pcb_art.manufacturing import measure_mask  # noqa: E402
from pcb_art.pipeline import (  # noqa: E402
    PipelineOptions,
    fit_to_board,
    generate_layers,
    load_source_image,
)

BENCH_DIR = ROOT / "tmp" / "fidelity"
OUT_DIR = ROOT / "tmp" / "fidelity_out"

#: 视觉层 → 调色板键
VISUAL_TO_PALETTE = {
    "white_silkscreen": "white",
    "purple_top_art": "red_purple",
    "gold_exposed_copper": "gold",
    "dark_purple_negative": "black_purple",
}
LAYER_PNG = {
    "white": "white_silkscreen.png",
    "red_purple": "purple_top_art.png",
    "gold": "gold_exposed_copper.png",
    "black_purple": "dark_purple_negative.png",
}


@dataclass
class Fidelity:
    name: str
    source_px: tuple[int, int]
    fitted_px: tuple[int, int]
    ssim_ideal: float = 0.0
    ssim_actual: float = 0.0
    pipeline_cost: float = 0.0
    agreement_actual_vs_ideal: float = 0.0
    max_coverage_deviation_pp: float = 0.0
    coverage_deviation: dict | None = None
    max_narrow_area_pct: float = 0.0
    narrow_area: dict | None = None
    fragments: dict | None = None
    notes: list[str] | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def hex_rgb(v: str) -> tuple[int, int, int]:
    v = v.lstrip("#")
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def material_image(masks: dict[str, np.ndarray], palette: dict[str, str]) -> np.ndarray:
    h, w = next(iter(masks.values())).shape
    out = np.zeros((h, w, 3), np.uint8)
    out[:, :] = hex_rgb(palette["black_purple"])
    out[masks["red_purple"]] = hex_rgb(palette["red_purple"])
    out[masks["gold"]] = hex_rgb(palette["gold"])
    out[masks["white"]] = hex_rgb(palette["white"])
    return out


def classify(img: np.ndarray, palette: dict[str, str]) -> np.ndarray:
    ids = ["black_purple", "red_purple", "gold", "white"]
    out = np.zeros(img.shape[:2], np.uint8)
    dist = np.full(img.shape[:2], 1e9, np.int32)
    for i, k in enumerate(ids):
        c = np.array(hex_rgb(palette[k]), np.int32)
        d = np.abs(img.astype(np.int32) - c).sum(axis=2)
        m = d < dist
        dist[m] = d[m]
        out[m] = i
    return out


def ssim(a: np.ndarray, b: np.ndarray) -> float:
    from skimage.metrics import structural_similarity

    ga = np.asarray(Image.fromarray(a).convert("L"), np.float64) / 255.0
    gb = np.asarray(Image.fromarray(b).convert("L"), np.float64) / 255.0
    return float(structural_similarity(ga, gb, data_range=1.0))


def read_layer(path: Path, shape: tuple[int, int]) -> np.ndarray:
    if not path.exists():
        return np.zeros(shape, bool)
    alpha = np.asarray(Image.open(path).convert("RGBA"))[..., 3]
    return alpha > 127


def run_one(image: Path, config, out_root: Path) -> tuple[Fidelity, dict[str, np.ndarray]]:
    opts = PipelineOptions.from_config(config, fit_mode="cover")
    name = image.stem
    out_dir = out_root / name
    manifest = generate_layers(image, out_dir, opts)

    W, H = config.board.width_px, config.board.height_px
    fitted = fit_to_board(load_source_image(image), W, H, mode="cover")
    original = np.asarray(fitted, np.uint8)

    palette = config.palette.as_dict()
    q = quantize_lab(
        original, {k: hex_rgb(v) for k, v in palette.items()},
        max_distance=config.quantize.max_distance,
        boundary_majority=config.quantize.boundary_majority,
        boundary_window=config.quantize.boundary_window,
    )
    ideal_masks = {n: (q.labels == i) for i, n in enumerate(q.index_to_name)}
    for key in LAYER_PNG:
        ideal_masks.setdefault(key, np.zeros((H, W), bool))
    ideal_img = material_image(ideal_masks, palette)

    actual_masks = {k: read_layer(out_dir / f, (H, W)) for k, f in LAYER_PNG.items()}
    actual_img = material_image(actual_masks, palette)

    # 覆盖率偏差（Gate A 口径）
    ideal_cov = {k: float(v.mean() * 100) for k, v in ideal_masks.items()}
    actual_cov = {k: float(v.mean() * 100) for k, v in actual_masks.items()}
    devs = {
        layer: round(abs(actual_cov[pk] - ideal_cov[pk]), 3)
        for layer, pk in VISUAL_TO_PALETTE.items()
    }

    # 窄面积占比（Gate D 口径）
    narrow = {}
    for key in ("white", "red_purple", "gold"):
        m = measure_mask(actual_masks[key], layer=key, px_per_mm=config.board.dpi / 25.4,
                         min_width_mm=config.manufacturing.min_feature_mm)
        narrow[key] = round(m.narrow_area_ratio * 100, 3)

    frags = {
        f"{l['name']}": (l.get("stats") or {}).get("fragments")
        for l in manifest.get("layers", [])
    }

    f = Fidelity(
        name=name,
        source_px=Image.open(image).size,
        fitted_px=(W, H),
        ssim_ideal=round(ssim(ideal_img, original), 4),
        ssim_actual=round(ssim(actual_img, original), 4),
        pipeline_cost=round(ssim(ideal_img, original) - ssim(actual_img, original), 4),
        agreement_actual_vs_ideal=round(
            float((classify(actual_img, palette) == classify(ideal_img, palette)).mean() * 100), 2
        ),
        max_coverage_deviation_pp=max(devs.values()),
        coverage_deviation=devs,
        max_narrow_area_pct=max(narrow.values()),
        narrow_area=narrow,
        fragments=frags,
        notes=list((manifest.get("validation") or {}).get("issues") or [])[:5],
    )
    return f, {"original": original, "ideal": ideal_img, "actual": actual_img}


def contact_sheet(rows: list[tuple[str, dict[str, np.ndarray]]], dest: Path) -> Path:
    scale = 0.20
    thumbs = []
    for name, imgs in rows:
        panels = []
        for key in ("original", "ideal", "actual"):
            arr = imgs[key]
            h, w = arr.shape[:2]
            panels.append(Image.fromarray(arr).resize(
                (int(w * scale), int(h * scale)), Image.LANCZOS))
        thumbs.append((name, panels))
    pad, label_h = 8, 22
    tw = max(p.width for _, ps in thumbs for p in ps)
    th = max(p.height for _, ps in thumbs for p in ps)
    W = 3 * tw + 4 * pad
    H = len(thumbs) * (th + label_h + pad) + pad
    canvas = Image.new("RGB", (W, H), (26, 26, 26))
    d = ImageDraw.Draw(canvas)
    for i, (name, ps) in enumerate(thumbs):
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
    ap.add_argument("--fit", default="cover")
    args = ap.parse_args()

    config = load_config(None)
    if args.images:
        images = [Path(p) for p in args.images]
    else:
        images = sorted((ROOT / "bench" / "images").glob("*.*"))
        extra = ROOT / "projects" / "project_001" / "final" / "approved.png"
        if extra.exists():
            images.append(extra)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    results: list[Fidelity] = []
    panels: list[tuple[str, dict[str, np.ndarray]]] = []

    for img in images:
        print(f"\n=== {img.stem} ===", flush=True)
        try:
            f, imgs = run_one(img, config, OUT_DIR)
        except Exception as exc:  # noqa: BLE001 - 单张失败不该中断整轮
            print(f"  失败：{type(exc).__name__}: {exc}", flush=True)
            results.append(Fidelity(name=img.stem, source_px=(0, 0), fitted_px=(0, 0),
                                    notes=[f"FAILED: {exc}"]))
            continue
        results.append(f)
        panels.append((img.stem, imgs))
        print(f"  介质上限 ssim_ideal={f.ssim_ideal:.4f}  端到端 ssim_actual={f.ssim_actual:.4f}"
              f"  管线代价 {f.pipeline_cost:+.4f}  一致率 {f.agreement_actual_vs_ideal:.1f}%"
              f"  最大覆盖偏差 {f.max_coverage_deviation_pp:.2f}pp"
              f"  最大窄面积 {f.max_narrow_area_pct:.2f}%", flush=True)

    sheet = contact_sheet(panels, OUT_DIR / "contact_sheet.png")
    payload = {"images": [r.as_dict() for r in results], "contact_sheet": str(sheet)}
    (OUT_DIR / "fidelity.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n\n%-22s %10s %10s %12s %10s %10s" % (
        "图", "介质上限", "端到端", "管线代价", "一致率%", "窄面积%"))
    for r in results:
        if r.notes and str(r.notes[0]).startswith("FAILED"):
            print("%-22s  失败" % r.name)
            continue
        print("%-22s %10.4f %10.4f %12.4f %10.2f %10.2f" % (
            r.name, r.ssim_ideal, r.ssim_actual, r.pipeline_cost,
            r.agreement_actual_vs_ideal, r.max_narrow_area_pct))
    print(f"\n对照图：{sheet}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
