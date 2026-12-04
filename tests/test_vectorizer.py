"""vectorizer 的几何与规范测试。

覆盖：单矩形 / 甜甜圈孔洞 / 多块 / 噪点过滤 / 空蒙版 / 坐标方向 /
简化不自交 / SVG 规范 / 真实尺寸样例（638×1016）。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import Polygon

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:  # 直接 `pytest` 运行时也能 import pcb_art
    sys.path.insert(0, str(_REPO_ROOT))

from pcb_art.errors import VectorizeError  # noqa: E402
from pcb_art.vectorizer import (  # noqa: E402
    VectorizeResult,
    mask_to_paths,
    mask_to_polygons,
    mask_to_svg,
    min_feature_mm,
    svg_dimensions,
)

#: 用 10 px/mm 让毫米数一眼能对：1px = 0.1mm
PX = 10.0
W_MM = 10.0
H_MM = 10.0


def _empty(size: int = 100) -> np.ndarray:
    return np.zeros((size, size), dtype=bool)


def _ray_crossings(rings, px: float, py: float) -> int:
    """evenodd 的射线法：数水平射线与所有子路径边的交点数。"""

    count = 0
    for ring in rings:
        n = len(ring)
        for i in range(n):
            x1, y1 = ring[i]
            x2, y2 = ring[(i + 1) % n]
            if (y1 > py) != (y2 > py):
                x_hit = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
                if x_hit > px:
                    count += 1
    return count


# --------------------------------------------------------------------------
# 基础几何
# --------------------------------------------------------------------------


def test_single_rectangle(tmp_path: Path) -> None:
    mask = _empty()
    mask[30:60, 40:100] = True  # 60×30 px = 6×3 mm

    dest = tmp_path / "rect.svg"
    result = mask_to_svg(mask, dest, width_mm=W_MM, height_mm=H_MM, px_per_mm=PX)

    assert isinstance(result, VectorizeResult)
    assert result.path == dest
    assert result.contours == 1
    assert result.holes == 0
    assert result.vertices == 4, "矩形简化后必须只剩 4 个角点"
    # 半像素边界修正后，几何精确等于像素覆盖：60×30 px → 6×3 mm
    assert result.bbox_mm == pytest.approx((4.0, 3.0, 6.0, 3.0), abs=0.01)
    assert result.area_mm2 == pytest.approx(6.0 * 3.0, rel=1e-3)
    assert result.self_intersections == 0
    assert result.invalid_parts == 0
    assert result.min_feature_mm == pytest.approx(2.9, abs=0.05)

    assert svg_dimensions(dest) == (10.0, 10.0, "mm")
    text = dest.read_text(encoding="utf-8")
    assert 'viewBox="0 0 10 10"' in text
    assert 'width="10mm"' in text
    assert 'height="10mm"' in text
    assert 'fill-rule="evenodd"' in text
    assert "stroke" not in text.lower()
    assert "transform" not in text.lower()


def test_donut_hole_uses_evenodd(tmp_path: Path) -> None:
    mask = _empty()
    mask[10:90, 10:90] = True
    mask[40:60, 40:60] = False  # 20×20 px 的孔

    result = mask_to_svg(mask, tmp_path / "donut.svg", width_mm=W_MM, height_mm=H_MM, px_per_mm=PX)
    assert result.contours == 1
    assert result.holes == 1
    # 外轮廓 4 点；孔洞轮廓在四个角有 1px 的 45° 倒角（cv2 沿像素边界走的结果），8 点
    assert result.vertices == 12
    # 半像素修正后净面积 = 80×80 - 20×20 = 6000 px² = 60 mm²
    assert result.area_mm2 == pytest.approx(60.0, rel=0.01)

    paths = mask_to_paths(mask, px_per_mm=PX, min_area_px=4.0, simplify_px=0.6)
    assert len(paths) == 1
    assert len(paths[0]["holes"]) == 1

    text = (tmp_path / "donut.svg").read_text(encoding="utf-8")
    # 一个 <path> 里两个子路径
    assert text.count("<path") == 1
    assert text.count("M ") == 2
    assert text.count("Z") == 2

    rings = [paths[0]["outer"]] + paths[0]["holes"]
    # 孔中心：穿过偶数次子路径 → evenodd 不填充
    assert _ray_crossings(rings, 5.0, 5.0) % 2 == 0
    # 环上的点：穿过奇数次 → 填充
    assert _ray_crossings(rings, 2.0, 5.0) % 2 == 1
    # 孔洞面积确实从总面积里扣掉了
    hole_area = abs(Polygon(paths[0]["holes"][0]).area)
    assert result.area_mm2 == pytest.approx(
        abs(Polygon(paths[0]["outer"]).area) - hole_area, rel=1e-3
    )


def test_two_disconnected_blocks(tmp_path: Path) -> None:
    mask = _empty()
    mask[10:30, 10:30] = True
    mask[60:80, 60:80] = True

    result = mask_to_svg(mask, tmp_path / "two.svg", width_mm=W_MM, height_mm=H_MM, px_per_mm=PX)
    assert result.contours == 2
    assert result.holes == 0
    polygons = mask_to_polygons(mask, px_per_mm=PX)
    assert len(polygons) == 2
    assert (tmp_path / "two.svg").read_text(encoding="utf-8").count("M ") == 2


def test_single_pixel_noise_filtered_by_min_area(tmp_path: Path) -> None:
    only_noise = _empty()
    only_noise[50, 50] = True
    result = mask_to_svg(
        only_noise, tmp_path / "noise.svg", width_mm=W_MM, height_mm=H_MM, px_per_mm=PX
    )
    assert result.contours == 0
    assert result.vertices == 0
    text = (tmp_path / "noise.svg").read_text(encoding="utf-8")
    assert "<path" not in text  # 只有 svg 根

    with_block = _empty()
    with_block[20:80, 20:80] = True
    with_block[5, 5] = True
    result2 = mask_to_svg(
        with_block, tmp_path / "noise2.svg", width_mm=W_MM, height_mm=H_MM, px_per_mm=PX
    )
    assert result2.contours == 1, "1 像素噪点应被 min_area_px=4 过滤"


def test_empty_mask_writes_empty_svg(tmp_path: Path) -> None:
    dest = tmp_path / "empty.svg"
    result = mask_to_svg(_empty(), dest, width_mm=54.0, height_mm=86.0, px_per_mm=300 / 25.4)

    assert result.contours == 0
    assert result.holes == 0
    assert result.vertices == 0
    assert result.area_mm2 == 0.0
    assert result.bbox_mm == (0.0, 0.0, 0.0, 0.0)
    assert result.min_feature_mm == 0.0
    assert dest.exists()

    text = dest.read_text(encoding="utf-8")
    assert "<svg" in text and "</svg>" in text
    assert "<path" not in text
    assert svg_dimensions(dest) == (54.0, 86.0, "mm")


def test_one_pixel_line_cannot_be_filled(tmp_path: Path) -> None:
    """1px 宽线的轮廓面积为 0，填充路径无法表达，只能丢弃。

    这是 OpenCV 栅格几何的固有限制（不是崩溃点）：真正的拦截点在
    ``validators.validate_mask`` 的 ``min_feature``——1px @300dpi = 0.085mm
    远低于 0.25mm，本来就不该进入 EDA。
    """

    mask = _empty()
    mask[50:51, 10:90] = True
    result = mask_to_svg(
        mask, tmp_path / "hairline.svg", width_mm=W_MM, height_mm=H_MM, px_per_mm=PX
    )
    assert result.contours == 0
    assert result.min_feature_mm == pytest.approx(0.1, abs=0.01), "但特征统计仍如实报告"

    # 2px 线就有面积了，必须被保留
    thicker = _empty()
    thicker[50:52, 10:90] = True
    result2 = mask_to_svg(
        thicker, tmp_path / "thin.svg", width_mm=W_MM, height_mm=H_MM, px_per_mm=PX
    )
    assert result2.contours == 1
    assert result2.area_mm2 == pytest.approx(8.0 * 0.2, rel=0.02)


def test_full_canvas_mask_stays_within_viewbox(tmp_path: Path) -> None:
    """满画布蒙版：638px 按 dpi 是 54.0173mm，必须被压回 54mm 而不是越界。"""

    from pcb_art.config import ValidationConfig
    from pcb_art.validators import validate_svg

    mask = np.ones((1016, 638), dtype=bool)
    dest = tmp_path / "full.svg"
    result = mask_to_svg(mask, dest, width_mm=54.0, height_mm=86.0, px_per_mm=300 / 25.4)

    assert result.bbox_mm == pytest.approx((0.0, 0.0, 54.0, 86.0), abs=1e-4)
    assert result.area_mm2 == pytest.approx(54.0 * 86.0, rel=1e-4)

    issues = validate_svg(dest, layer="white_silkscreen", px_per_mm=300 / 25.4,
                          rules=ValidationConfig())
    assert not [i for i in issues if i.code == "out_of_bounds"], issues


def test_tiny_hole_is_ignored_not_crashed(tmp_path: Path) -> None:
    mask = _empty()
    mask[10:90, 10:90] = True
    mask[50, 50] = False  # 单像素孔，面积 0 < min_area_px

    result = mask_to_svg(mask, tmp_path / "pinhole.svg", width_mm=W_MM, height_mm=H_MM, px_per_mm=PX)
    assert result.contours == 1
    assert result.holes == 0, "面积不足以影响制造的孔洞应填上而不是挖掉"


# --------------------------------------------------------------------------
# 坐标方向
# --------------------------------------------------------------------------


def test_bbox_top_edge_not_flipped(tmp_path: Path) -> None:
    """顶部方块必须留在顶部：y 不翻转。"""

    mask = _empty()
    mask[2:12, 10:20] = True
    result = mask_to_svg(mask, tmp_path / "top.svg", width_mm=W_MM, height_mm=H_MM, px_per_mm=PX)

    x, y, _, _ = result.bbox_mm
    assert y == pytest.approx(0.2, abs=0.01), "row 2 → y=0.2mm（顶部），不是 9.8mm"
    assert y < H_MM / 2
    assert x == pytest.approx(1.0, abs=0.01)


def test_bottom_bbox_is_larger_y(tmp_path: Path) -> None:
    mask = _empty()
    mask[80:90, 10:20] = True
    result = mask_to_svg(mask, tmp_path / "bottom.svg", width_mm=W_MM, height_mm=H_MM, px_per_mm=PX)
    assert result.bbox_mm[1] == pytest.approx(8.0, abs=0.01)


# --------------------------------------------------------------------------
# 简化 / 有效性
# --------------------------------------------------------------------------


def test_simplify_never_produces_self_intersection(tmp_path: Path) -> None:
    """带细颈与斜边的形状，简化后每个多边形仍必须 is_valid。"""

    mask = _empty(200)
    # U 形：底部横条 + 两侧竖条
    mask[40:160, 30:55] = True
    mask[40:160, 145:170] = True
    mask[135:160, 30:170] = True
    # 一个斜三角，制造斜边
    for offset in range(0, 40):
        mask[10 + offset, 120 + offset : 130 + offset] = True

    result = mask_to_svg(
        mask, tmp_path / "u.svg", width_mm=20.0, height_mm=20.0, px_per_mm=PX
    )
    assert result.contours >= 1
    assert result.invalid_parts == 0, f"输出里有无效多边形：{result}"

    for path in mask_to_paths(mask, px_per_mm=PX):
        assert Polygon(path["outer"]).is_valid
        for hole in path["holes"]:
            assert Polygon(hole).is_valid


def test_area_change_guard_keeps_original_when_simplify_too_aggressive(
    tmp_path: Path,
) -> None:
    """epsilon 大到会吃掉面积时，必须回退而不是输出缩水的形状。"""

    mask = _empty()
    mask[40:60, 10:90] = True  # 80×20 px 的细长条

    result = mask_to_svg(
        mask,
        tmp_path / "thin.svg",
        width_mm=W_MM,
        height_mm=H_MM,
        px_per_mm=PX,
        simplify_px=50.0,  # 远超图形尺寸
    )
    assert result.contours == 1
    # 回退到原始轮廓后有 4 个角点，面积按像素覆盖（80×20 px → 8×2 mm）
    assert result.vertices == 4
    assert result.area_mm2 == pytest.approx(8.0 * 2.0, rel=0.02)


def test_min_feature_measurement(tmp_path: Path) -> None:
    block = _empty()
    block[20:80, 20:80] = True
    assert min_feature_mm(block, px_per_mm=PX) == pytest.approx(5.9, abs=0.05)

    line = _empty()
    line[50:51, 10:90] = True  # 1 px = 0.1 mm
    assert min_feature_mm(line, px_per_mm=PX) == pytest.approx(0.1, abs=0.01)

    assert min_feature_mm(_empty(), px_per_mm=PX) == 0.0


# --------------------------------------------------------------------------
# 输入校验
# --------------------------------------------------------------------------


def test_wrong_ndim_raises(tmp_path: Path) -> None:
    with pytest.raises(VectorizeError, match="二维"):
        mask_to_svg(np.zeros((4, 4, 3), dtype=bool), tmp_path / "x.svg",
                    width_mm=1.0, height_mm=1.0, px_per_mm=10.0)


def test_zero_size_raises(tmp_path: Path) -> None:
    with pytest.raises(VectorizeError):
        mask_to_svg(np.zeros((0, 0), dtype=bool), tmp_path / "x.svg",
                    width_mm=1.0, height_mm=1.0, px_per_mm=10.0)


def test_bad_fill_color_raises(tmp_path: Path) -> None:
    with pytest.raises(VectorizeError, match="#RRGGBB"):
        mask_to_svg(_empty(), tmp_path / "x.svg", width_mm=1.0, height_mm=1.0,
                    px_per_mm=10.0, fill_color="red")


def test_non_positive_px_per_mm_raises(tmp_path: Path) -> None:
    with pytest.raises(VectorizeError):
        mask_to_svg(_empty(), tmp_path / "x.svg", width_mm=1.0, height_mm=1.0, px_per_mm=0.0)


def test_svg_dimensions_on_missing_or_broken_file(tmp_path: Path) -> None:
    assert svg_dimensions(tmp_path / "nope.svg") is None

    broken = tmp_path / "broken.svg"
    broken.write_text("<svg", encoding="utf-8")
    assert svg_dimensions(broken) is None

    not_svg = tmp_path / "not.svg"
    not_svg.write_text('<?xml version="1.0"?><html/>', encoding="utf-8")
    assert svg_dimensions(not_svg) is None

    viewbox_only = tmp_path / "vb.svg"
    viewbox_only.write_text(
        '<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" '
        'viewBox="0 0 54 86"/>',
        encoding="utf-8",
    )
    assert svg_dimensions(viewbox_only) == (54.0, 86.0, "viewbox")


# --------------------------------------------------------------------------
# 真实尺寸样例（638×1016 @ 300dpi = 54×86mm）
# --------------------------------------------------------------------------


def test_real_size_sample_638x1016(tmp_path: Path) -> None:
    import cv2

    px_per_mm = 300 / 25.4
    width_px, height_px = 638, 1016
    mask = np.zeros((height_px, width_px), dtype=np.uint8)

    # 1) 圆
    cv2.circle(mask, (200, 300), 120, 1, -1)
    # 2) 带孔矩形
    mask[520:720, 320:520] = 1
    mask[580:660, 380:460] = 0
    # 3) 细线（2px ≈ 0.169mm，低于 min_feature 但仍应被矢量化）
    mask[880:882, 100:500] = 1

    out_dir = _REPO_ROOT / "tmp" / "vector_sample"
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / "sample.svg"

    started = time.perf_counter()
    result = mask_to_svg(
        mask,
        dest,
        width_mm=54.0,
        height_mm=86.0,
        px_per_mm=px_per_mm,
        min_area_px=4.0,
        simplify_px=0.6,
    )
    elapsed = time.perf_counter() - started

    assert elapsed < 2.0, f"638×1016 应该 2 秒内出 SVG，实际 {elapsed:.3f}s"
    assert result.contours == 3
    assert result.holes == 1
    assert result.invalid_parts == 0
    assert result.bbox_mm[0] >= 0 and result.bbox_mm[1] >= 0
    assert result.bbox_mm[0] + result.bbox_mm[2] <= 54.0 + 1e-6
    assert result.bbox_mm[1] + result.bbox_mm[3] <= 86.0 + 1e-6

    # 用户要求：用 svg_dimensions 回读确认 viewBox 是 0 0 54 86
    assert svg_dimensions(dest) == (54.0, 86.0, "mm")
    text = dest.read_text(encoding="utf-8")
    assert 'viewBox="0 0 54 86"' in text

    # 打印出来，方便报告里引用真实数字（-s 时可见）
    print(
        f"\n[sample] {dest} 字节={dest.stat().st_size} 顶点={result.vertices} "
        f"轮廓={result.contours} 孔={result.holes} 面积={result.area_mm2}mm² "
        f"min_feature={result.min_feature_mm}mm 耗时={elapsed * 1000:.1f}ms"
    )
