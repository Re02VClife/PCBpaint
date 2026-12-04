"""查看一个项目的图层统计与覆盖率（直接读 PNG 的 alpha 通道）。

    python scripts/inspect_project.py projects/project_002
"""

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

root = Path(sys.argv[1] if len(sys.argv) > 1 else "projects/project_001")
layers_dir = root / "layers"
manifest_path = layers_dir / "layer_manifest.json"

print(f"项目: {root}")
if manifest_path.exists():
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    board = m.get("board", {})
    canvas = m.get("canvas", {})
    print(f"板子: {board.get('width_mm')}x{board.get('height_mm')}mm  "
          f"画布: {canvas.get('width_px')}x{canvas.get('height_px')}px")
    print()
    print(f"{'layer':<22}{'cov(manifest)':>14}{'cov(png)':>10}{'frag':>6}{'minf':>8}  target")
    for layer in m.get("layers", []):
        png = layers_dir / layer["png"]
        cov_png = float("nan")
        if png.exists():
            arr = np.asarray(Image.open(png).convert("RGBA"))[..., 3]
            cov_png = float((arr > 0).mean())
        st = layer["stats"]
        print(f"{layer['name']:<22}{st['coverage']:>14.4f}{cov_png:>10.4f}"
              f"{st['fragments']:>6}{st['min_feature_mm']:>8.3f}  {layer['eda']['target']}")

    plan_path = root / "eda" / "batch_plan.json"
    if plan_path.exists():
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        tasks = plan.get("tasks", [])
        by_action: dict[str, int] = {}
        for t in tasks:
            by_action[t.get("action", "?")] = by_action.get(t.get("action", "?"), 0) + 1
        print(f"\n批次: {len(tasks)} 个任务  {by_action}")
        print(f"      unsupported: {[u['layer'] for u in plan.get('unsupported', [])]}")
else:
    print("还没有 layer_manifest.json")
