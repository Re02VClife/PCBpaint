"""量各层的可制造性指标（命令行入口）。

实现已搬到 ``pcb_art/manufacturing.py``——`pcb-art measure` 用的是同一份代码，
这里只保留一个直接可跑的入口（不依赖 config.yaml 的项目解析）。

    python scripts/measure_features.py --project projects/project_002
    python scripts/measure_features.py --project projects/project_002 --px-per-mm 60
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pcb_art.manufacturing import (  # noqa: E402
    DEFAULT_PX_PER_MM,
    dump,
    measure_mask,
    min_edge_clearance_mm,
    rasterize_polys,
)
from pcb_art.svg_layers import parse_svg_paths  # noqa: E402

#: JLCPCB 两层板常规能力：5 mil = 0.127mm
JLCPCB_STANDARD_MM = 0.127


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="projects/project_002")
    ap.add_argument("--layer", action="append", default=None,
                    help="只量这几个层；默认全部有 SVG 的层")
    ap.add_argument("--px-per-mm", type=float, default=DEFAULT_PX_PER_MM)
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args()

    layers_dir = Path(args.project) / "layers"
    names = args.layer or sorted(p.stem for p in layers_dir.glob("*.svg"))
    if not names:
        print(f"{layers_dir} 下没有 SVG")
        return 1

    measurements = []
    copper: list = []
    board = (54.0, 86.0)

    for name in names:
        svg = layers_dir / f"{name}.svg"
        polys, (bw, bh) = parse_svg_paths(svg.read_text(encoding="utf-8"))
        board = (bw, bh)
        mask = rasterize_polys(polys, bw, bh, args.px_per_mm)
        m = measure_mask(mask, layer=name, px_per_mm=args.px_per_mm,
                         min_width_mm=JLCPCB_STANDARD_MM)
        measurements.append(m)
        print(f"\n{name}:  {len(polys)} 子路径  覆盖 {m.coverage_pct:.2f}%")
        print(f"  线宽 min {m.min_width_mm}mm  p5 {m.p5_width_mm}mm  中位 {m.median_width_mm}mm")
        print(f"  间隙 min {m.min_gap_mm}mm  p5 {m.p5_gap_mm}mm")
        print(f"  窄于 {JLCPCB_STANDARD_MM}mm 的面积 {m.narrow_area_px}px"
              f" / {m.total_area_px}px = {m.narrow_area_ratio*100:.3f}%")
        if name != "white_silkscreen":
            copper.extend(polys)

    edge = min_edge_clearance_mm(copper, *board) if copper else None
    print(f"\n铜到板边最近距离：{'未知' if edge is None else f'{edge:.3f}mm'}")

    if args.json_out:
        dump(measurements, args.json_out)
        print(f"报告：{args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
