"""按**实际制造材质**合成一张预览图：做出来的板子长什么样。

和 EasyEDA 画布的区别
---------------------
EasyEDA 画布是按"层"上色的：顶层铜一律红色、丝印一律黄色。而真实板子的颜色
由**工艺**决定：

    基板（无铜）            → 黑紫 #292333
    铜 + 阻焊覆盖            → 紫红 #A34A82（阻焊颜色，板厂选项）
    铜 + 阻焊开窗            = 露铜 → 金色 #D9A43B（沉金/喷锡）
    丝印                    → 白 #F5F3ED（印在最上层）

所以金色的成立条件是 ``铜 ∩ 阻焊开窗``。只画铜不开窗，位置就是紫红；只开窗
不画铜，位置就是基板色——两者都看不到金。这张图直接把这个交集画出来，
是一眼判断"开窗对不对"的最快办法，也是给板厂/自己看效果用的。

用法
----
    python scripts/preview_materials.py --project projects/project_002
    python scripts/preview_materials.py --project projects/project_002 --dpi 1084
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pcb_art.config import load_config  # noqa: E402
from pcb_art.svg_layers import parse_svg_paths  # noqa: E402

#: 材质顺序表：越靠后越"盖在上面"
MATERIALS = (
    ("base", "black_purple"),      # 基板
    ("copper", "red_purple"),      # 阻焊下的铜
    ("gold", "gold"),              # 露铜
    ("silk", "white"),             # 丝印
)


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def rasterize(polys, board_w: float, board_h: float, dpi: float) -> np.ndarray:
    px_per_mm = dpi / 25.4
    w = int(round(board_w * px_per_mm))
    h = int(round(board_h * px_per_mm))
    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)
    for poly in polys:
        # SVG 的 y 本来就是"自上而下"的（和图片数组一致），**不要再翻**。
        # 翻一次就得到上下镜像——而且头像这种构图一眼看不出来是镜像。
        # （写进 EasyEDA 时另当别论：EDA 的 y 向上，那里必须 y_eda = h - y_svg。）
        pts = [(x * px_per_mm, y * px_per_mm) for x, y in poly]
        if len(pts) >= 3:
            draw.polygon(pts, fill=255)
    return np.asarray(img) > 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="projects/project_002")
    ap.add_argument("--dpi", type=float, default=542.0)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--config", type=Path, default=None)
    args = ap.parse_args()

    config = load_config(args.config)
    palette = config.palette.as_dict()
    layers_dir = Path(args.project) / "layers"
    out = args.out or Path(args.project) / "previews" / "materials.png"

    masks: dict[str, np.ndarray] = {}
    board = (config.board.width_mm, config.board.height_mm)

    for name, key in (("white_silkscreen", "silk"),
                      ("purple_top_art", "copper_purple"),
                      ("gold_exposed_copper", "copper_gold")):
        svg = layers_dir / f"{name}.svg"
        if not svg.exists():
            print(f"缺 {svg}")
            return 1
        polys, (bw, bh) = parse_svg_paths(svg.read_text(encoding="utf-8"))
        board = (bw, bh)
        masks[key] = rasterize(polys, bw, bh, args.dpi)
        print(f"{name}: {len(polys)} 子路径  覆盖 {masks[key].mean()*100:.2f}%")

    h, w = masks["silk"].shape
    copper = masks["copper_purple"] | masks["copper_gold"]
    # 阻焊开窗 = 金色那一层（层 5 画的就是开窗）
    mask_open = masks["copper_gold"]
    gold = copper & mask_open

    canvas = np.zeros((h, w, 3), dtype=np.uint8)
    canvas[:, :] = hex_to_rgb(palette["black_purple"])
    canvas[copper] = hex_to_rgb(palette["red_purple"])
    canvas[gold] = hex_to_rgb(palette["gold"])
    canvas[masks["silk"]] = hex_to_rgb(palette["white"])

    total = h * w
    stats = {
        "基板": 1.0 - copper.mean() - (masks["silk"] & ~copper).mean(),
        "紫红铜": (copper & ~gold).mean(),
        "露铜(金)": gold.mean(),
        "丝印": masks["silk"].mean(),
    }
    print()
    for k, v in stats.items():
        print(f"  {k:<8} {v*100:6.2f}%")

    # 开窗覆盖检查：金色铜没开窗 = 该露的没露；开窗没铜 = 空开
    gold_no_open = masks["copper_gold"] & ~mask_open
    open_no_copper = mask_open & ~copper
    print(f"  金色未开窗 {gold_no_open.sum()} px   开窗处无铜 {open_no_copper.sum()} px")

    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(canvas).save(out)
    print(f"\n预览：{out}  ({w}×{h})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
