"""validators 的阈值与判定测试。

覆盖：0.1mm 细条、噪点/孤立面积、碎片数、自交 SVG、stroke、越界、
尺寸/模式不一致、manifest 尺寸对不上 config、汇总计数。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pcb_art.config import Config, ValidationConfig  # noqa: E402
from pcb_art.errors import ValidationError  # noqa: E402
from pcb_art.validators import (  # noqa: E402
    Issue,
    summarize,
    validate_alignment,
    validate_dimensions,
    validate_mask,
    validate_svg,
)

#: 300dpi
PX = 300 / 25.4


def _rules(**overrides) -> ValidationConfig:
    base = dict(min_feature_mm=0.25, min_gap_mm=0.20, min_island_mm2=0.50, max_fragments=400)
    base.update(overrides)
    return ValidationConfig(**base)


def _svg_file(tmp_path: Path, name: str, body: str, viewbox: str = "0 0 10 10") -> Path:
    path = tmp_path / name
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" version="1.1" '
        f'width="10mm" height="10mm" viewBox="{viewbox}">\n{body}\n</svg>\n',
        encoding="utf-8",
    )
    return path


def _codes(issues: list[Issue], level: str | None = None) -> set[str]:
    return {i.code for i in issues if level is None or i.level == level}


# --------------------------------------------------------------------------
# validate_mask
# --------------------------------------------------------------------------


def test_thin_strip_010mm_reports_min_feature_error() -> None:
    mask = np.zeros((200, 200), dtype=bool)
    mask[50:51, 20:180] = True  # 1px 宽 = 0.0847mm < 0.25mm

    issues = validate_mask(mask, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    errors = [i for i in issues if i.level == "error" and i.code == "min_feature"]
    assert errors, f"0.1mm 细条必须报 min_feature error，实际：{issues}"
    issue = errors[0]
    assert issue.value == pytest.approx(0.0847, abs=0.01)
    assert issue.limit == pytest.approx(0.25)
    assert issue.layer == "white_silkscreen"
    assert "0.0847" in issue.message or "0.084" in issue.message


def test_wide_block_passes_min_feature() -> None:
    mask = np.zeros((300, 300), dtype=bool)
    mask[50:250, 50:250] = True  # 200px ≈ 16.9mm

    issues = validate_mask(mask, layer="gold_exposed_copper", px_per_mm=PX, rules=_rules())
    assert "min_feature" not in _codes(issues)
    assert not [i for i in issues if i.level == "error"]


def test_tiny_noise_pixel_reports_min_island_warning() -> None:
    mask = np.zeros((300, 300), dtype=bool)
    mask[50:200, 50:200] = True
    mask[20, 20] = True  # 孤立单像素

    issues = validate_mask(mask, layer="purple_top_art", px_per_mm=PX, rules=_rules())
    islands = [i for i in issues if i.code == "min_island"]
    assert islands, f"孤立噪点应报 min_island，实际：{issues}"
    assert islands[0].level == "warning"
    assert islands[0].value < 0.5
    # 大块本身够宽，不该报 min_feature
    assert "min_feature" not in _codes(issues, "error")


def test_fragment_count_exceeds_limit_only_warns() -> None:
    """碎片超过提示线只记 warning：不阻断分层，也不影响写板（还原优先）。"""
    mask = np.zeros((400, 400), dtype=bool)
    for row in range(0, 200, 40):
        for col in range(0, 200, 40):
            mask[row : row + 20, col : col + 20] = True  # 25 个 20×20 块

    issues = validate_mask(
        mask, layer="purple_top_art", px_per_mm=PX, rules=_rules(max_fragments=10)
    )
    hits = [i for i in issues if i.code == "fragment_count"]
    assert hits
    assert hits[0].level == "warning"
    assert hits[0].value == 25
    assert hits[0].limit == 10
    assert not [i for i in issues if i.code == "fragment_count" and i.level == "error"]


def test_fragment_count_within_limit() -> None:
    mask = np.zeros((300, 300), dtype=bool)
    mask[10:100, 10:100] = True
    mask[150:250, 150:250] = True
    issues = validate_mask(mask, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert "fragment_count" not in _codes(issues)


def test_touches_border_warning() -> None:
    mask = np.zeros((300, 300), dtype=bool)
    mask[0:50, 0:50] = True
    issues = validate_mask(mask, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert "touches_border" in _codes(issues, "warning")


def test_empty_mask_has_no_issues() -> None:
    issues = validate_mask(
        np.zeros((100, 100), dtype=bool), layer="white_silkscreen", px_per_mm=PX, rules=_rules()
    )
    assert issues == []


def test_validate_mask_rejects_non_2d() -> None:
    with pytest.raises(ValidationError, match="二维"):
        validate_mask(np.zeros((4, 4, 3), dtype=bool), layer="x", px_per_mm=PX, rules=_rules())


def test_validate_mask_rejects_bad_px_per_mm() -> None:
    with pytest.raises(ValidationError, match="px_per_mm"):
        validate_mask(np.zeros((4, 4), dtype=bool), layer="x", px_per_mm=0.0, rules=_rules())


# --------------------------------------------------------------------------
# validate_svg
# --------------------------------------------------------------------------


def _simple_square(fill_rule: str = "evenodd") -> str:
    return (
        '<path d="M 1 1 L 9 1 L 9 9 L 1 9 Z" fill="#FFFFFF" '
        f'fill-rule="{fill_rule}"/>'
    )


def test_good_svg_has_no_errors(tmp_path: Path) -> None:
    path = _svg_file(tmp_path, "ok.svg", _simple_square())
    issues = validate_svg(path, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert [i for i in issues if i.level == "error"] == []


def test_self_intersecting_path_detected(tmp_path: Path) -> None:
    # 蝴蝶结：M 0,0 → 10,10 → 10,0 → 0,10 → Z
    body = '<path d="M 0 0 L 10 10 L 10 0 L 0 10 Z" fill="#FFFFFF" fill-rule="evenodd"/>'
    path = _svg_file(tmp_path, "bowtie.svg", body)
    issues = validate_svg(path, layer="purple_top_art", px_per_mm=PX, rules=_rules())
    errors = [i for i in issues if i.code == "self_intersect"]
    assert errors, f"自交必须被 shapely 抓出来，实际：{issues}"
    assert errors[0].level == "error"
    assert "Self-intersection" in errors[0].message or "自交" in errors[0].message


def test_stroke_is_rejected(tmp_path: Path) -> None:
    body = '<path d="M 1 1 L 9 1 L 9 9 L 1 9 Z" fill="none" stroke="red" fill-rule="evenodd"/>'
    path = _svg_file(tmp_path, "stroke.svg", body)
    issues = validate_svg(path, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert "stroke" in _codes(issues, "error")


def test_stroke_none_is_allowed(tmp_path: Path) -> None:
    body = '<path d="M 1 1 L 9 1 L 9 9 L 1 9 Z" fill="#FFFFFF" stroke="none" fill-rule="evenodd"/>'
    path = _svg_file(tmp_path, "stroke-none.svg", body)
    issues = validate_svg(path, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert "stroke" not in _codes(issues)


def test_transform_is_rejected(tmp_path: Path) -> None:
    body = '<g transform="translate(1,1)"><path d="M 1 1 L 9 1 L 9 9 L 1 9 Z" fill-rule="evenodd"/></g>'
    path = _svg_file(tmp_path, "transform.svg", body)
    issues = validate_svg(path, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert "transform" in _codes(issues, "error")


def test_out_of_bounds_is_rejected(tmp_path: Path) -> None:
    body = '<path d="M 20 20 L 25 20 L 25 25 L 20 25 Z" fill="#FFFFFF" fill-rule="evenodd"/>'
    path = _svg_file(tmp_path, "oob.svg", body)
    issues = validate_svg(path, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    errors = [i for i in issues if i.code == "out_of_bounds"]
    assert errors
    assert errors[0].value == pytest.approx(15.0, abs=0.01)  # 25 - 10


def test_thin_svg_geometry_reports_min_feature(tmp_path: Path) -> None:
    # 0.1mm 宽 × 5mm 高的矩形
    body = '<path d="M 1 1 L 1.1 1 L 1.1 6 L 1 6 Z" fill="#FFFFFF" fill-rule="evenodd"/>'
    path = _svg_file(tmp_path, "thin.svg", body)
    issues = validate_svg(path, layer="gold_exposed_copper", px_per_mm=PX, rules=_rules())
    errors = [i for i in issues if i.code == "min_feature"]
    assert errors, f"0.1mm 的 SVG 几何应报 min_feature，实际：{issues}"
    assert errors[0].level == "error"
    assert errors[0].value == pytest.approx(0.1, abs=0.01)


def test_missing_viewbox_and_fill_rule(tmp_path: Path) -> None:
    path = tmp_path / "bare.svg"
    path.write_text(
        '<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg">'
        '<path d="M 1 1 L 9 1 L 9 9 L 1 9 Z" fill="#000000"/></svg>',
        encoding="utf-8",
    )
    issues = validate_svg(path, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert "viewbox_missing" in _codes(issues, "error")
    assert "size_missing" in _codes(issues, "warning")
    assert "fill_rule_missing" in _codes(issues, "warning")


def test_open_path_warning(tmp_path: Path) -> None:
    body = '<path d="M 1 1 L 9 1 L 9 9 L 1 9" fill="#FFFFFF" fill-rule="evenodd"/>'
    path = _svg_file(tmp_path, "open.svg", body)
    issues = validate_svg(path, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert "open_path" in _codes(issues, "warning")


def test_unsupported_curve_command_warns(tmp_path: Path) -> None:
    body = '<path d="M 1 1 C 2 2 3 3 4 4 L 9 1 L 9 9 Z" fill="#FFFFFF" fill-rule="evenodd"/>'
    path = _svg_file(tmp_path, "curve.svg", body)
    issues = validate_svg(path, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert "unsupported_command" in _codes(issues, "warning")


def test_empty_svg_warns(tmp_path: Path) -> None:
    path = _svg_file(tmp_path, "empty.svg", "")
    issues = validate_svg(path, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert "empty_svg" in _codes(issues, "warning")


def test_broken_xml_reported_as_issue(tmp_path: Path) -> None:
    path = tmp_path / "broken.svg"
    path.write_text("<svg><path", encoding="utf-8")
    issues = validate_svg(path, layer="white_silkscreen", px_per_mm=PX, rules=_rules())
    assert "svg_parse" in _codes(issues, "error")


def test_missing_svg_raises(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="不存在"):
        validate_svg(tmp_path / "nope.svg", layer="x", px_per_mm=PX, rules=_rules())


# --------------------------------------------------------------------------
# validate_alignment
# --------------------------------------------------------------------------


def _png(path: Path, size: tuple[int, int], mode: str = "RGBA") -> Path:
    from PIL import Image

    Image.new(mode, size, (255, 0, 0, 255) if mode == "RGBA" else (255, 0, 0)).save(path)
    return path


def test_alignment_ok(tmp_path: Path) -> None:
    pngs = {
        "white_silkscreen": _png(tmp_path / "a.png", (638, 1016)),
        "gold_exposed_copper": _png(tmp_path / "b.png", (638, 1016)),
    }
    assert validate_alignment(pngs) == []


def test_alignment_size_mismatch(tmp_path: Path) -> None:
    pngs = {
        "white_silkscreen": _png(tmp_path / "a.png", (638, 1016)),
        "purple_top_art": _png(tmp_path / "b.png", (100, 100)),
    }
    issues = validate_alignment(pngs)
    codes = _codes(issues, "error")
    assert "alignment_size" in codes
    assert any(i.layer == "purple_top_art" for i in issues if i.code == "alignment_size")


def test_alignment_mode_must_be_rgba(tmp_path: Path) -> None:
    pngs = {
        "white_silkscreen": _png(tmp_path / "a.png", (100, 100)),
        "dark_purple_negative": _png(tmp_path / "b.png", (100, 100), mode="RGB"),
    }
    issues = validate_alignment(pngs)
    mode_issues = [i for i in issues if i.code == "alignment_mode"]
    assert mode_issues
    assert mode_issues[0].layer == "dark_purple_negative"


def test_alignment_missing_file(tmp_path: Path) -> None:
    issues = validate_alignment({"white_silkscreen": tmp_path / "nope.png"})
    assert "alignment_missing" in _codes(issues, "error")


# --------------------------------------------------------------------------
# validate_dimensions
# --------------------------------------------------------------------------


def _manifest(config: Config) -> dict:
    return {
        "version": "1.0",
        "generated_at": "2026-01-01T00:00:00Z",
        "board": {
            "width_mm": config.board.width_mm,
            "height_mm": config.board.height_mm,
            "dpi": config.board.dpi,
            "units": "mil",
        },
        "canvas": {
            "width_px": config.board.width_px,
            "height_px": config.board.height_px,
            "origin": "top_left",
        },
        "palette": config.palette.as_dict(),
        "layers": [
            {
                "name": "white_silkscreen",
                "type": "silkscreen",
                "color": "#F5F3ED",
                "png": "white_silkscreen.png",
                "svg": None,
                "eda": {
                    "supported": True,
                    "action": "pcb.silk.import_svg",
                    "target": "TOP_SILKSCREEN",
                },
            }
        ],
        "validation": {
            "alignment": True,
            "dimensions": True,
            "geometry": False,
            "manufacturing_rules": False,
        },
    }


def test_dimensions_ok() -> None:
    config = Config()
    assert validate_dimensions(_manifest(config), config) == []


def test_dimensions_board_mismatch() -> None:
    config = Config()
    manifest = _manifest(config)
    manifest["board"]["width_mm"] = 50.0
    issues = validate_dimensions(manifest, config)
    assert "dimension_board" in _codes(issues, "error")


def test_dimensions_canvas_mismatch() -> None:
    config = Config()
    manifest = _manifest(config)
    manifest["canvas"]["width_px"] = 600
    issues = validate_dimensions(manifest, config)
    assert "dimension_canvas" in _codes(issues, "error")
    assert any(i.layer == "canvas" for i in issues)


def test_dimensions_dpi_and_origin() -> None:
    config = Config()
    manifest = _manifest(config)
    manifest["board"]["dpi"] = 254
    manifest["canvas"]["origin"] = "bottom_left"
    codes = _codes(validate_dimensions(manifest, config), "error")
    assert "dimension_dpi" in codes
    assert "dimension_origin" in codes


def test_dimensions_palette_mismatch_is_warning() -> None:
    config = Config()
    manifest = _manifest(config)
    manifest["palette"]["white"] = "#000000"
    issues = validate_dimensions(manifest, config)
    assert "palette_mismatch" in _codes(issues, "warning")
    assert not [i for i in issues if i.level == "error"]


def test_dimensions_missing_blocks() -> None:
    config = Config()
    manifest = _manifest(config)
    del manifest["board"]
    del manifest["canvas"]
    del manifest["palette"]
    codes = _codes(validate_dimensions(manifest, config), "error")
    assert {"dimension_board", "dimension_canvas", "palette_missing"} <= codes


# --------------------------------------------------------------------------
# summarize
# --------------------------------------------------------------------------


def test_summarize_counts() -> None:
    issues = [
        Issue("error", "min_feature", "white_silkscreen", "细"),
        Issue("error", "min_feature", "gold_exposed_copper", "细"),
        Issue("warning", "min_island", "white_silkscreen", "小"),
    ]
    summary = summarize(issues)
    assert summary == {
        "errors": 2,
        "warnings": 1,
        "by_code": {"min_feature": 2, "min_island": 1},
    }
    assert summarize([]) == {"errors": 0, "warnings": 0, "by_code": {}}


def test_issue_dict_and_str() -> None:
    issue = Issue("error", "min_feature", "white", "太细", value=0.1, limit=0.25)
    assert issue.to_dict()["value"] == 0.1
    assert "min_feature" in str(issue)
    assert "0.1" in str(issue)
