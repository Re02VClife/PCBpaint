"""把 pipeline 产出的**单层** SVG 画进 EasyEDA Pro（调试用入口）。

    python scripts/svg_to_eda.py --layer white_silkscreen --dry-run
    python scripts/svg_to_eda.py --layer white_silkscreen

整板请用 ``pcb-art to-eda``（一条命令画完所有层 + 阻焊开窗 + 板框 + Gerber），
本脚本只保留"单独重画某一层"的调试用途。

解析与坐标换算已经搬到 ``pcb_art/svg_layers.py``，这里不再自己实现一份，
免得两处逻辑漂移。三个必须记住的约束见那个模块的文档字符串。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pcb_art.eda_bridge import BridgeError, EdaBridge  # noqa: E402
from pcb_art.svg_layers import (  # noqa: E402
    LAYER_TARGETS,
    area_mm2,
    load_layer_svg,
    polygons_json,
)

LAYERS = LAYER_TARGETS

#: 一次 execute 里塞多少个多边形。太多会让单条 JS 字符串过长、超时。
BATCH = 8


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", required=True, choices=sorted(LAYERS))
    ap.add_argument("--project", default="projects/project_002")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--min-area", type=float, default=0.02, help="小于这个面积的子路径丢弃（mm²）")
    ap.add_argument("--limit", type=int, default=0, help="只画前 N 个（调试用）")
    ap.add_argument("--target", type=int, default=None,
                    help="只画到指定层号（默认按 LAYER_TARGETS 全部目标层）")
    args = ap.parse_args()

    svg_path = Path(args.project) / "layers" / f"{args.layer}.svg"
    if not svg_path.exists():
        print(f"找不到 {svg_path}")
        return 1

    geom = load_layer_svg(svg_path, name=args.layer, min_area_mm2=args.min_area, limit=args.limit)
    targets = (args.target,) if args.target else LAYERS[args.layer]
    print(f"{args.layer}: 板 {geom.board_w}×{geom.board_h}mm  子路径 {geom.count + geom.dropped} 个，"
          f"过滤掉 {geom.dropped} 个 <{args.min_area}mm²，保留 {geom.count}  → 层 "
          f"{'+'.join(str(t) for t in targets)}")

    arrays = geom.source_arrays()
    if args.dry_run:
        for i, pts in enumerate(geom.polygons[:3], 1):
            print(f"  样例{i}: {len(pts)} 点, 面积 {area_mm2(pts):.3f}mm², 首点 {pts[0]}")
        print("dry-run，未写板")
        return 0

    bridge = EdaBridge()
    info = bridge.check()
    print(f"bridge :{info.port}  edaConnected={info.eda_connected}")
    if not info.eda_connected:
        print("EasyEDA 没连上，先在软件里点「API Gateway → 重新连接」")
        return 2

    ok = fail = 0
    t0 = time.time()
    for layer_id in targets:
        for start in range(0, len(arrays), BATCH):
            chunk = arrays[start:start + BATCH]
            # json.dumps 生成字面量：单引号的 'L' 在 JS 里非法，整批会静默失败
            arr = polygons_json(chunk)
            code = (
                f"const polys = {arr};\n"
                "let made = 0, failed = 0;\n"
                "for (const src of polys) {\n"
                "  try {\n"
                "    const p = eda.pcb_MathPolygon.createPolygon(src);\n"
                "    if (!p) { failed++; continue; }\n"
                f"    const f = await eda.pcb_PrimitiveFill.create({layer_id}, p, '');\n"
                "    if (f) made++; else failed++;\n"
                "  } catch (e) { failed++; }\n"
                "}\n"
                "return JSON.stringify({made, failed});"
            )
            try:
                r = bridge.exec_async(code, timeout=120)
                d = json.loads(r) if isinstance(r, str) else r
                ok += int(d.get("made", 0))
                fail += int(d.get("failed", 0))
                done = min(start + BATCH, len(arrays))
                print(f"  层 {layer_id} [{done}/{len(arrays)}] +{d.get('made')} (失败 {d.get('failed')})")
            except BridgeError as exc:
                print(f"  批次 {start} 失败：{exc}")
                fail += len(chunk)

    dt = time.time() - t0
    print(f"\n完成：成功 {ok}，失败 {fail}，用时 {dt:.1f}s")
    for layer_id in targets:
        print(f"板上层 {layer_id} 现有填充：{bridge.fill_count(layer_id)}")
    return 0 if fail == 0 else 3


if __name__ == "__main__":
    raise SystemExit(main())
