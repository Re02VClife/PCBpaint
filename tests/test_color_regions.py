"""五色识色 + 自动匹配板层 + 手动 remap 的回归测试（不调用 ComfyUI）。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

from pcb_paint.palette import FIELDS
from pcb_paint.regions import (
    ColorRegionError,
    auto_assign,
    detect_regions,
    quantize_palette,
    validate_mapping,
)
from pcb_paint.worker import remap_one, run_one


def _five_color_image(path: Path, *, width: int = 260, height: int = 200) -> tuple[Path, list[str]]:
    """五个纯色横条，颜色故意不是任何内置色号库里的颜色。"""
    colors = ["#F1E7D0", "#335C67", "#9E2A2B", "#E09F3E", "#1B1B1E"]
    heights = [60, 50, 40, 30, 20]
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    y0 = 0
    for color, bh in zip(colors, heights):
        rgb = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        arr[y0:y0 + bh] = rgb
        y0 += bh
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, "RGB").save(path)
    return path, colors


def test_detect_regions_finds_five_arbitrary_colors(tmp_path: Path) -> None:
    path, colors = _five_color_image(tmp_path / "gen.png")
    regions = detect_regions(path)
    assert len(regions) == 5
    assert [r["id"] for r in regions] == ["c1", "c2", "c3", "c4", "c5"]
    assert {r["hex"] for r in regions} == set(colors)
    assert abs(sum(float(r["share"]) for r in regions) - 1.0) < 1e-4
    # 占比排序：第一条横带最大 → c1
    assert regions[0]["hex"] == colors[0]
    assert abs(float(regions[0]["share"]) - 0.30) < 0.01


def test_detect_regions_rejects_single_color(tmp_path: Path) -> None:
    path = tmp_path / "solid.png"
    Image.new("RGB", (80, 80), "#335C67").save(path)
    try:
        detect_regions(path)
    except ColorRegionError:
        pass
    else:  # pragma: no cover
        raise AssertionError("纯色图应被拒绝，而不是硬拆出 5 个假色区")


def test_auto_assign_is_bijection_and_matches_palette_anchors(tmp_path: Path) -> None:
    from pcb_paint.palette import PaletteLibrary

    lib = PaletteLibrary.load(tmp_path / "palettes.json")
    palette = lib.get("blue")
    q = palette.quantize_map()
    anchors = {
        "silk": q["white"],
        "copper_mask": q["red_purple"],
        "mask": q["black_purple"],
        "copper": q["gold"],
        "substrate": q["substrate"],
    }
    # 打乱 id / 顺序，auto_assign 仍应按最近色把每个色区放回正确角色
    order = ["copper", "mask", "silk", "substrate", "copper_mask"]
    regions = [
        {"id": f"c{i}", "hex": anchors[role], "share": 0.2}
        for i, role in enumerate(order, 1)
    ]
    mapping = auto_assign(regions, palette)
    assert sorted(mapping.values()) == sorted(FIELDS)
    for i, role in enumerate(order, 1):
        assert mapping[f"c{i}"] == role


def test_validate_mapping_rejects_duplicates_and_missing_roles() -> None:
    ids = [f"c{i}" for i in range(1, 6)]
    bad = {"c1": "silk", "c2": "silk", "c3": "mask", "c4": "copper", "c5": "substrate"}
    try:
        validate_mapping(bad, ids)
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("重复角色应被拒绝")
    good = validate_mapping({ids[i]: FIELDS[i] for i in range(5)}, ids)
    q = quantize_palette([{"id": i, "hex": f"#00000{n}"} for n, i in enumerate(ids, 1)], good)
    assert set(q) == {"white", "red_purple", "black_purple", "gold", "substrate"}


def test_run_one_detects_regions_then_remap_rerenders(tmp_path: Path) -> None:
    source = tmp_path / "source.png"
    Image.new("RGB", (260, 200), "#808080").save(source)
    out_root = tmp_path / "outs"
    out_dir = out_root / "01_item"
    work = out_dir / "_work"
    work.mkdir(parents=True)
    _five_color_image(work / "generated.png")
    results_path = out_root / "results.json"
    results_path.write_text(json.dumps([
        {"index": 1, "out_dir": str(out_dir), "ok": True, "palette": "blue"},
    ], ensure_ascii=False), encoding="utf-8")

    from pcb_paint.palette import PaletteLibrary
    from pcb_paint.palette import DEFAULT_LIBRARY

    lib = PaletteLibrary.load(DEFAULT_LIBRARY)
    palette = lib.get("blue")
    result = run_one(source, out_dir, palette, skip_generate=True, client=None)
    assert result.ok, result.error
    assert result.color_regions["auto"] is True
    assert len(result.color_regions["regions"]) == 5
    assert sorted(result.color_regions["mapping"].values()) == sorted(FIELDS)
    assert (out_dir / "00_转换图.png").exists()
    assert (out_dir / "_work" / "color_regions.json").exists()
    canvas = np.asarray(Image.open(out_dir / "00_转换图.png").convert("RGB"))
    got_colors = {tuple(int(v) for v in rgb) for rgb in np.unique(canvas.reshape(-1, 3), axis=0)}
    want_colors = {tuple(int(h[i:i + 2], 16) for i in (1, 3, 5)) for h in palette.render_map().values()}
    assert got_colors == want_colors, "成品应使用色号库真实颜色渲染（不是生成稿的自选色）"

    before = np.asarray(Image.open(out_dir / "00_转换图.png").convert("RGB")).copy()
    old_mapping = dict(result.color_regions["mapping"])
    # 循环换角色：5 个角色全部变化
    new_mapping = {
        rid: FIELDS[(FIELDS.index(role) + 1) % 5] for rid, role in old_mapping.items()
    }
    remapped = remap_one(out_dir, new_mapping)
    assert remapped["color_regions"]["mapping"] == new_mapping
    assert remapped["color_regions"]["auto"] is False
    after = np.asarray(Image.open(out_dir / "00_转换图.png").convert("RGB"))
    assert not np.array_equal(before, after), "改映射后成品应重新着色"

    rows = json.loads(results_path.read_text(encoding="utf-8"))
    assert rows[0]["color_regions"]["mapping"] == new_mapping
    meta = json.loads((out_dir / "_work" / "color_regions.json").read_text(encoding="utf-8"))
    assert meta["mapping"] == new_mapping
    assert meta["auto"] is False

    # 复用生成稿不重置手动 mapping
    again = run_one(source, out_dir, palette, skip_generate=True, client=None)
    assert again.ok, again.error
    assert again.color_regions["mapping"] == new_mapping
    assert again.color_regions["auto"] is False
