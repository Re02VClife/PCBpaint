"""分层 SVG → EasyEDA 的几何换算测试。

这里守的三件事，每一条都对应一个踩过的坑：

1. **坐标单位是 mil**，不是 mm —— 弄错整张图缩到 1/39.37
2. **Y 轴要翻转**（SVG 向下、EDA 向上），不翻图案上下颠倒
3. **`L` 模式多边形必须显式闭合**，否则 createPolygon 成功但 fill 失败

另外守着"金色 = 铜 + 阻焊开窗"这条落层规则，以及 `json.dumps` 生成字面量
（`repr()` 会产出单引号 `'L'`，JS 里非法，整批静默失败）。
"""

from __future__ import annotations

import json

import pytest

from pcb_art.eda_bridge import MIL_PER_MM, poly_line
from pcb_art.svg_layers import (
    LAYER_TARGETS,
    area_mm2,
    load_layer_svg,
    parse_svg_paths,
    polygons_json,
    to_polygon,
)

MINI_SVG = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="54mm" height="86mm" viewBox="0 0 54 86">
<path d="M 10 20 L 20 20 L 20 30 L 10 30 Z M 40 50 L 42 50 L 42 52 Z"/>
</svg>
"""


def test_viewbox_and_subpaths() -> None:
    polys, (bw, bh) = parse_svg_paths(MINI_SVG)
    assert (bw, bh) == (54.0, 86.0)
    assert len(polys) == 2
    assert polys[0][0] == (10.0, 20.0)
    assert len(polys[0]) == 4


def test_area_uses_shoelace() -> None:
    polys, _ = parse_svg_paths(MINI_SVG)
    assert area_mm2(polys[0]) == pytest.approx(100.0)
    assert area_mm2(polys[1]) == pytest.approx(2.0)


def test_to_polygon_converts_mm_to_mil_and_flips_y() -> None:
    poly = to_polygon([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)], board_h=86.0)
    # 布局：[x0, y0, 'L', x1, y1, x2, y2, ...]
    assert poly[2] == "L"
    assert poly[0] == 0.0
    assert poly[1] == pytest.approx(86.0 * MIL_PER_MM, abs=0.01)   # (0,0) → y=86mm
    assert poly[3] == pytest.approx(1.0 * MIL_PER_MM, abs=0.01)
    assert poly[4] == pytest.approx(86.0 * MIL_PER_MM, abs=0.01)   # (1,0) → y=86mm
    assert poly[6] == pytest.approx(85.0 * MIL_PER_MM, abs=0.01)   # (1,1) → y=85mm


def test_to_polygon_closes_the_ring() -> None:
    poly = to_polygon([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)], board_h=86.0)
    assert (poly[-2], poly[-1]) == (poly[0], poly[1]), "首点必须在末尾重复一次"


def test_to_polygon_does_not_duplicate_when_already_closed() -> None:
    pts = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0)]
    poly = to_polygon(pts, board_h=86.0)
    # 已经是闭合的，末尾不该再多一个点
    assert len(poly) == 3 + 2 * len(pts) - 2


def test_polygons_json_is_valid_javascript() -> None:
    text = polygons_json([[0.0, 0.0, "L", 1.0, 1.0]])
    assert '"L"' in text, "必须用双引号：单引号在 JS 里非法，整批会静默返回 undefined"
    assert "'L'" not in text
    assert json.loads(text) == [[0.0, 0.0, "L", 1.0, 1.0]]


def test_gold_layer_goes_to_copper_and_mask() -> None:
    # 金色成立的条件是「铜 ∩ 阻焊开窗」，所以必须落到两层
    assert LAYER_TARGETS["gold_exposed_copper"] == (1, 5)
    assert LAYER_TARGETS["purple_top_art"] == (1,)
    assert LAYER_TARGETS["white_silkscreen"] == (3,)


def test_shrink_can_drop_hairline_features() -> None:
    """内缩会把细特征整块吃掉——这正是 `--copper-inset 0.3` 会毁图的原因，
    测试把这个行为钉住，避免有人以为内缩只是"细一点"。"""
    from pcb_art.svg_layers import LayerGeometry

    geom = LayerGeometry(
        name="t", board_w=54.0, board_h=86.0,
        polygons=[[(10.0, 10.0), (10.1, 10.0), (10.1, 20.0), (10.0, 20.0)]],
    )
    assert len(geom.source_arrays()) == 1
    assert geom.source_arrays(shrink_mm=0.3) == [], "0.1mm 宽的特征缩 0.3mm 应该整块消失"


def test_load_layer_svg_filters_and_limits(tmp_path) -> None:
    svg = tmp_path / "l.svg"
    svg.write_text(MINI_SVG, encoding="utf-8")
    geom = load_layer_svg(svg, min_area_mm2=10.0)
    assert geom.count == 1 and geom.dropped == 1
    geom2 = load_layer_svg(svg, min_area_mm2=0.0, limit=1)
    assert geom2.count == 1


def test_poly_line_closes_with_repeated_point() -> None:
    flat = poly_line((0.0, 0.0), (1.0, 0.0), (0.0, 0.0))
    assert flat[2] == "L"
    assert (flat[-2], flat[-1]) == (flat[0], flat[1])
