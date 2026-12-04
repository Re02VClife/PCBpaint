"""Gerber 逐层数值审计的测试（V1.1 §9 / Gate C）。

重点不是"能解析"，而是**能抓住几何错误**。这里合成几种 Gerber：

* 正常：各层 bbox 落在板框内，区域数与源几何一致
* Y 平移 86mm：复现本项目真实踩过的坑（板框在 Y-86..0、艺术图在 Y0..84）
* 区域翻倍：复现"清理失败导致叠画"
* 开窗超出铜范围：开窗处无铜

这些用例如果用"导出成功"作判据，全部会通过——所以必须靠数值审计。
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from pcb_art.gerber_audit import audit_gerber, parse_gerber_layers

HEADER = """G04 Layer: {layer}*
G04 Dimensions in millimeters*
%FSLAX35Y35*%
%MOMM*%
"""


def rect_region(x0: float, y0: float, x1: float, y1: float) -> str:
    """一个 G36/G37 矩形区域，单位 mm，3.5 格式。"""
    def c(v: float) -> int:
        return int(round(v * 1e5))

    return (
        "G36*\n"
        f"G01X{c(x0)}Y{c(y0)}D02*\n"
        f"G01X{c(x0)}Y{c(y1)}D01*\n"
        f"G01X{c(x1)}Y{c(y1)}D01*\n"
        f"G01X{c(x1)}Y{c(y0)}D01*\n"
        f"G01X{c(x0)}Y{c(y0)}D01*\n"
        "G37*\n"
    )


def body(layer: str, rects: list[tuple[float, float, float, float]]) -> str:
    return HEADER.format(layer=layer) + "".join(rect_region(*r) for r in rects) + "M02*\n"


def make_zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


def default_files(*, copper=((10, 10, 20, 20),), outline=(0, 0, 54, 86), mask=None,
                  copper_shift=(0.0, 0.0)) -> dict[str, str]:
    dx, dy = copper_shift
    shifted = [(a + dx, b + dy, c + dx, d + dy) for a, b, c, d in copper]
    files = {
        "Gerber_BoardOutlineLayer.GKO": body("BoardOutlineLayer", [outline]),
        "Gerber_TopLayer.GTL": body("TopLayer", shifted),
        "Gerber_TopSilkscreenLayer.GTO": body("TopSilkscreenLayer", [(2, 60, 8, 66)]),
    }
    files["Gerber_TopSolderMaskLayer.GTS"] = body("TopSolderMaskLayer",
                                                  mask or [(11, 11, 19, 19)])
    return files


def test_parse_extracts_bbox_and_regions(tmp_path: Path) -> None:
    z = make_zip(tmp_path / "ok.zip", default_files())
    layers, scale = parse_gerber_layers(z)
    assert scale == pytest.approx(1e5)
    cu = layers["top_copper"]
    assert cu.regions == 1
    assert (cu.xmin, cu.xmax, cu.ymin, cu.ymax) == (10, 20, 10, 20)
    assert layers["board_outline"].width == 54


def test_healthy_board_passes(tmp_path: Path) -> None:
    z = make_zip(tmp_path / "ok.zip", default_files())
    audit = audit_gerber(z, expected={
        "top_copper": {"subpaths": 1, "bbox": [10, 20, 10, 20]},
        "top_silkscreen": {"subpaths": 1, "bbox": [2, 8, 60, 66]},
        "top_soldermask": {"subpaths": 1, "bbox": [11, 19, 11, 19]},
        "gold": {"subpaths": 1, "bbox": [11, 19, 11, 19]},
    })
    assert audit.status == "PASS", [c for c in audit.checks if c["status"] != "PASS"]


def test_y_shift_86mm_is_caught(tmp_path: Path) -> None:
    """真实踩过的坑：板框在 Y-86..0，艺术图在 Y0..84，图整体在框外。"""
    files = default_files(outline=(0, -86, 54, 0))
    z = make_zip(tmp_path / "shift.zip", files)
    audit = audit_gerber(z, expected={})
    names = {c["check"]: c["status"] for c in audit.checks}
    assert names["top_copper_inside_outline"] == "FAIL"
    assert audit.status == "FAIL"


def test_bbox_mismatch_vs_source_is_caught(tmp_path: Path) -> None:
    """Gerber 几何本身合法、在板框内，但和源 SVG 对不上（漏画/错位）。"""
    z = make_zip(tmp_path / "bbox.zip", default_files())
    audit = audit_gerber(z, expected={
        "top_copper": {"subpaths": 1, "bbox": [10, 20, 40, 50]},
    })
    names = {c["check"]: c["status"] for c in audit.checks}
    assert names["top_copper_bbox_matches_source"] == "FAIL"


def test_doubled_regions_are_caught(tmp_path: Path) -> None:
    """复现"清理失败→叠画两遍"：区域数是源的两倍。"""
    files = default_files(copper=((10, 10, 20, 20), (10, 10, 20, 20)))
    z = make_zip(tmp_path / "double.zip", files)
    audit = audit_gerber(z, expected={
        "top_copper": {"subpaths": 1, "bbox": [10, 20, 10, 20]},
    })
    names = {c["check"]: c["status"] for c in audit.checks}
    assert names["top_copper_region_count"] == "FAIL"
    assert layers_of(audit)["top_copper"].regions == 2


def layers_of(audit):
    return audit.layers


def test_mask_outside_copper_is_caught(tmp_path: Path) -> None:
    """开窗跑到铜范围外 = 那里会露出基板。"""
    z = make_zip(tmp_path / "mask.zip", default_files(mask=[(40, 40, 45, 45)]))
    audit = audit_gerber(z, expected={})
    names = {c["check"]: c["status"] for c in audit.checks}
    assert names["gold_mask_within_copper"] == "FAIL"


def test_missing_layer_fails(tmp_path: Path) -> None:
    files = default_files()
    files.pop("Gerber_TopSolderMaskLayer.GTS")
    z = make_zip(tmp_path / "missing.zip", files)
    audit = audit_gerber(z, required_layers=("top_copper", "top_silkscreen", "top_soldermask"))
    names = {c["check"]: c["status"] for c in audit.checks}
    assert names["top_soldermask_present"] == "FAIL"


def test_missing_zip_fails(tmp_path: Path) -> None:
    audit = audit_gerber(tmp_path / "nope.zip")
    assert audit.status == "FAIL"
    assert audit.checks[0]["check"] == "zip_exists"
