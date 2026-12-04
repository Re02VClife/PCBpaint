"""加粗方案横向评测台。

为什么需要它：之前所有加粗参数都是在**一张图**上目测调的，很容易过拟合——
"这一张看着变好了"不等于方案本身对。这里把评测固定成三件事：

1. **多张不同风格的图**（`bench/images/`），覆盖单人大头、多角色、双人、几何图形。
2. **统一的策略接口**：每个方案实现 ``apply(mask, px_per_mm, target_min_mm) -> mask``，
   放在 `bench/strategies/<name>.py` 里，文件名就是方案名。
3. **统一的量化指标**（见 :func:`measure`），而不是靠人眼。

跑法：

    python bench/evaluate.py                 # 跑全部策略 × 全部图
    python bench/evaluate.py --only dilate   # 只跑某个策略
    python bench/evaluate.py --list          # 看有哪些策略

输出：
    bench/out/results.csv     每行 = 策略 × 图 × 图层
    bench/out/summary.md      按策略汇总（供人读）
    bench/out/<strategy>/...  各方案的分层合成图，便于目视
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pcb_art import layer_specs
from pcb_art.color_quantize import quantize_lab
from pcb_art.config import load_config
from pcb_art.layer_mapper import build_layer_masks, enforce_negative_space
from pcb_art.pipeline import PipelineOptions, _palette_rgb, fit_to_board, load_source_image
from pcb_art.vectorizer import min_feature_mm

BENCH = Path(__file__).resolve().parent
IMAGES = BENCH / "images"
STRATEGIES = BENCH / "strategies"
OUT = BENCH / "out"


# --------------------------------------------------------------------------- #
# 策略发现
# --------------------------------------------------------------------------- #


@dataclass
class Strategy:
    name: str
    apply: object  # Callable[[np.ndarray, float, float], np.ndarray]
    path: Path


def discover() -> dict[str, Strategy]:
    found: dict[str, Strategy] = {}
    if not STRATEGIES.exists():
        return found
    for path in sorted(STRATEGIES.glob("*.py")):
        if path.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"bench_strategy_{path.stem}", path)
        if spec is None or spec.loader is None:
            continue
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except Exception as exc:  # noqa: BLE001 - 坏策略不该炸掉整个评测
            print(f"  ✗ 载入 {path.name} 失败：{type(exc).__name__}: {exc}")
            continue
        fn = getattr(mod, "apply", None)
        if not callable(fn):
            print(f"  ✗ {path.name} 没有 apply()，跳过")
            continue
        found[path.stem] = Strategy(name=path.stem, apply=fn, path=path)
    return found


# --------------------------------------------------------------------------- #
# 指标
# --------------------------------------------------------------------------- #


def _width_percentiles(mask: np.ndarray, px_per_mm: float) -> tuple[float, float, float]:
    """用骨架上的距离变换分位数刻画线宽分布。

    为什么不用 ``min_feature_mm``：它取骨架上的**最小值**，而任何凹角的骨架
    都贴着边界走、dist 恒为 1，于是"一块实心色块边缘有个小凹口"会被报成
    0.047mm。实测：加粗 0.1mm 之后它照样报 0.047——指标本身分辨不出加粗。
    分位数（p10/p50/p90）才能反映"大部分线有多粗"，同时 p10 仍能暴露真正
    细到打不出来的结构。
    """
    import cv2
    from skimage.morphology import skeletonize

    if not mask.any():
        return 0.0, 0.0, 0.0
    dist = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 5)
    skel = skeletonize(mask)
    kernel = np.ones((3, 3), np.uint8)
    kernel[1, 1] = 0
    degree = cv2.filter2D(skel.astype(np.uint8), -1, kernel, borderType=cv2.BORDER_CONSTANT)
    core = skel & (degree >= 2)  # 去掉端点短枝
    vals = dist[core] if core.any() else dist[skel]
    if vals.size == 0:
        return 0.0, 0.0, 0.0
    widths = 2.0 * vals - 1.0  # 宽度 ≈ 2×半径 - 1（奇数宽精确）
    return (
        round(float(np.percentile(widths, 10)) / px_per_mm, 4),
        round(float(np.percentile(widths, 50)) / px_per_mm, 4),
        round(float(np.percentile(widths, 90)) / px_per_mm, 4),
    )


def gap_survival(before: np.ndarray, after: np.ndarray) -> tuple[float, float]:
    """原始**细缝**的中轴在加粗后还剩多少没被填掉（0~1，越高越好）。

    为什么需要它：``gap_p10`` 会骗人。细缝一旦被填平，它就**从分布里消失**，
    于是"残留缝的 p10"反而上升——越会吃缝的方案，指标越好看。
    （skeleton_rebuild 的子代理把这个坑挖出来后我复算确认了。）

    这里改成直接盯着"加粗前就存在、且很窄的那些缝中轴"：
    逐个看它们在加粗后**还是不是背景**。这个数不会因为缝消失而虚高。
    """
    from skimage.morphology import skeletonize
    import cv2 as _cv2

    inv = ~before
    if not inv.any():
        return 1.0, 0
    dist = _cv2.distanceTransform(inv.astype(np.uint8), _cv2.DIST_L2, 5)
    skel = skeletonize(inv)
    thin = skel & (dist <= 1.5)      # 半宽 ≤1.5px 的窄缝
    all_skel = skel & (dist > 0.5)
    if not thin.any():
        return 1.0, 0
    survived = int((thin & ~after).sum())
    return round(survived / int(thin.sum()), 4), int(thin.sum())


def measure(before: np.ndarray, after: np.ndarray, px_per_mm: float) -> dict:
    """一个图层加粗前后的量化指标。

    * ``width_mm`` / ``gap_mm``：加粗后的最小线宽与最小缝宽（可制造性）。
    * ``coverage``：覆盖率变化（膨胀过多会失控）。
    * ``iou``：与原始蒙版的交并比（形状保真，1 = 没变形）。
    * ``thin_loss``：细结构丢失比例——原始里"细到不可制造"的面积有多少没保住。
    """
    inter = np.logical_and(before, after).sum()
    union = np.logical_or(before, after).sum()
    cov_b = float(before.mean())
    cov_a = float(after.mean())
    w10, w50, w90 = _width_percentiles(after, px_per_mm)
    g10, g50, _ = _width_percentiles(~after, px_per_mm)
    survival, thin_n = gap_survival(before, after)
    return {
        "gap_survival": survival,
        "thin_gap_px": thin_n,
        "width_p10": w10,
        "width_p50": w50,
        "width_p90": w90,
        "gap_p10": g10 if g10 > 0 else 999.0,
        "gap_p50": g50 if g50 > 0 else 999.0,
        "coverage": round(cov_a, 5),
        "coverage_delta": round(cov_a - cov_b, 5),
        "iou": round(float(inter / union) if union else 1.0, 4),
    }


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #


def load_images(limit: int | None = None) -> list[Path]:
    if not IMAGES.exists():
        return []
    exts = {".png", ".jpg", ".jpeg", ".webp"}
    files = sorted(p for p in IMAGES.iterdir() if p.suffix.lower() in exts)
    return files[:limit] if limit else files


def prepare(image: Path, cfg, opts: PipelineOptions) -> tuple[dict[str, np.ndarray], tuple[int, int]]:
    """图 → 四层视觉蒙版（互斥裁决后），与 pipeline 的第一步完全一致。"""
    W, H = opts.width_px, opts.height_px
    fitted = fit_to_board(load_source_image(image), W, H, mode="cover")
    rgb = np.asarray(fitted, dtype=np.uint8)
    q = quantize_lab(rgb, _palette_rgb(opts.palette))
    masks = build_layer_masks(
        q.labels, q.index_to_name, config=opts, imagenet_px=(H, W), target_px=(H, W)
    )
    return enforce_negative_space(masks.visual), (W, H)


def compose(layers: dict[str, np.ndarray], size: tuple[int, int]) -> Image.Image:
    W, H = size
    canvas = np.zeros((H, W, 3), dtype=np.uint8)
    for key in ("black_purple", "gold", "red_purple", "white"):
        spec = layer_specs.LAYER_SPECS[key]
        v = spec.color.lstrip("#")
        canvas[layers[key]] = (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16))
    return Image.fromarray(canvas)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="只跑指定策略（逗号分隔）")
    ap.add_argument("--limit", type=int, default=None, help="只跑前 N 张图")
    ap.add_argument("--target-min-mm", type=float, default=0.35,
                    help="期望的最小线宽（mm），传给各策略")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    strategies = discover()
    if args.list:
        print("可用策略：")
        for name in strategies:
            print("  -", name)
        return 0
    if not strategies:
        print("bench/strategies/ 下没有可用策略")
        return 1

    if args.only:
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        strategies = {k: v for k, v in strategies.items() if k in wanted}

    images = load_images(args.limit)
    if not images:
        print("bench/images/ 下没有图片")
        return 1

    cfg = load_config()
    opts = PipelineOptions.from_config(cfg)
    px = opts.px_per_mm
    OUT.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    print(f"画布 {opts.width_px}x{opts.height_px} @ {opts.dpi}dpi   策略 {len(strategies)} × 图 {len(images)}")
    print(f"目标最小线宽 {args.target_min_mm}mm\n")

    for image in images:
        base_layers, size = prepare(image, cfg, opts)
        base_img = compose(base_layers, size)
        Image.open(image).convert("RGB").save(OUT / f"{image.stem}_source.png")
        base_img.save(OUT / f"{image.stem}_quantized.png")

        for name, strat in strategies.items():
            t0 = time.time()
            try:
                grown = {
                    key: (mask if layer_specs.LAYER_SPECS[key].kind == "negative"
                          else strat.apply(mask.copy(), px, args.target_min_mm))
                    for key, mask in base_layers.items()
                }
            except Exception as exc:  # noqa: BLE001
                print(f"  ✗ {name} / {image.name}: {type(exc).__name__}: {exc}")
                rows.append({"strategy": name, "image": image.stem, "layer": "*",
                             "error": f"{type(exc).__name__}: {exc}"})
                continue
            elapsed = time.time() - t0

            for key in layer_specs.VISUAL_ORDER:
                if layer_specs.LAYER_SPECS[key].kind == "negative":
                    continue
                m = measure(base_layers[key], grown[key], px)
                rows.append({"strategy": name, "image": image.stem,
                             "layer": layer_specs.LAYER_SPECS[key].name,
                             "elapsed_s": round(elapsed, 2), **m})

            out_dir = OUT / name
            out_dir.mkdir(parents=True, exist_ok=True)
            compose(grown, size).save(out_dir / f"{image.stem}.png")
            print(f"  {name:<18} {image.stem:<26} {elapsed:5.2f}s")

    csv_path = OUT / "results.csv"
    if rows:
        fields = sorted({k for r in rows for k in r})
        with csv_path.open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.DictWriter(fh, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        print(f"\nCSV: {csv_path}")

    write_summary(rows)
    return 0


def write_summary(rows: list[dict]) -> None:
    """按策略汇总：均值 + 最差值，重点看"有没有真的达到目标线宽"。"""
    ok = [r for r in rows if "error" not in r and r.get("layer") != "*"]
    if not ok:
        return
    by: dict[str, list[dict]] = {}
    for r in ok:
        by.setdefault(r["strategy"], []).append(r)

    lines = ["# 加粗方案横向对比", "",
             "| 策略 | 线宽 p10 | 线宽 p50 | **缝生还率** | 覆盖Δ | IoU | 耗时 |",
             "|---|---|---|---|---|---|---|"]
    for name, rs in sorted(by.items()):
        w10 = [r["width_p10"] for r in rs]
        w50 = [r["width_p50"] for r in rs]
        surv = [r["gap_survival"] for r in rs]
        deltas = [r["coverage_delta"] for r in rs]
        ious = [r["iou"] for r in rs]
        times = [r.get("elapsed_s", 0) for r in rs]
        lines.append(
            f"| {name} | {np.mean(w10):.3f} | {np.mean(w50):.3f} | "
            f"{np.mean(surv):.3f} | "
            f"{np.mean(deltas):+.4f} | {np.mean(ious):.3f} | {np.mean(times):.2f}s |"
        )
    lines += ["",
              "判定口径：`线宽 p10 < 0.15mm` 说明仍有打不出来的细节；"
              "`缝生还率` = 加粗前那些窄缝的中轴，加粗后还有多少没被填掉（越高越好，"
              "它不会因为缝被吃而虚高）；"
              "`覆盖Δ` 大幅正数 = 膨胀失控；`IoU` 越低形状变形越大。", ""]
    (OUT / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n" + "\n".join(lines))


if __name__ == "__main__":
    raise SystemExit(main())
