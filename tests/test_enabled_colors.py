"""色卡勾选框：默认全选、可持久化、取消后成品不再出现该颜色。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from pcb_paint.palette import DEFAULT_LIBRARY, FIELDS, PaletteLibrary, PcbPalette
from pcb_paint.worker import remap_one, render_outputs, run_one


def _five_color_source(path: Path) -> Path:
    colors = ["#F1E7D0", "#335C67", "#9E2A2B", "#E09F3E", "#1B1B1E"]
    h, w = 200, 260
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    bands = [60, 50, 40, 30, 20]
    y = 0
    for color, bh in zip(colors, bands):
        arr[y:y + bh] = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        y += bh
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, "RGB").save(path)
    return path


def _run_fixture(tmp_path: Path, palette: PcbPalette | None = None) -> tuple[Path, PcbPalette]:
    source = _five_color_source(tmp_path / "source.png")
    out = tmp_path / "out"
    work = out / "_work"
    work.mkdir(parents=True)
    _five_color_source(work / "generated.png")
    pal = palette or PaletteLibrary.load(DEFAULT_LIBRARY).get("blue")
    result = run_one(source, out, pal, skip_generate=True, client=None)
    assert result.ok, result.error
    return out, pal


def _unique_colors(path: Path) -> set[str]:
    arr = np.asarray(Image.open(path).convert("RGB")).reshape(-1, 3)
    return {f"#{int(r):02X}{int(g):02X}{int(b):02X}" for r, g, b in np.unique(arr, axis=0)}


def test_enabled_defaults_true_and_persists_with_revision(tmp_path: Path) -> None:
    lib = PaletteLibrary.load(tmp_path / "palettes.json")
    blue = lib.get("blue")
    assert all(blue.enabled[name] for name in FIELDS)
    assert blue.to_dict()["enabled"] == {name: True for name in FIELDS}

    before = lib.revision
    updated = lib.set_enabled("blue", "substrate", False)
    assert updated.enabled["substrate"] is False
    assert all(updated.enabled[name] for name in FIELDS if name != "substrate")
    assert lib.revision == before + 1

    reloaded = PaletteLibrary.load(lib.path)
    assert reloaded.get("blue").enabled["substrate"] is False
    raw = json.loads(lib.path.read_text(encoding="utf-8"))
    blue_raw = next(p for p in raw["palettes"] if p["slug"] == "blue")
    assert blue_raw["enabled"]["substrate"] is False
    # 改色号不会把勾选状态丢掉
    assert reloaded.get("blue").with_color("silk", "#FAFAFA").enabled["substrate"] is False


def test_cannot_disable_all_colors(tmp_path: Path) -> None:
    lib = PaletteLibrary.load(tmp_path / "palettes.json")
    for name in ("substrate", "copper", "copper_mask", "mask"):
        lib.set_enabled("blue", name, False)
    with pytest.raises(ValueError, match="至少"):
        lib.set_enabled("blue", "silk", False)
    assert lib.get("blue").enabled["silk"] is True


def test_disabled_substrate_turns_five_color_preview_into_four(tmp_path: Path) -> None:
    out, palette = _run_fixture(tmp_path)
    full = _unique_colors(out / "00_转换图.png")
    assert full == set(palette.render_map().values())
    assert len(full) == 5

    p2 = palette.with_enabled("substrate", False)
    out2 = tmp_path / "out2"
    out2.mkdir()
    metrics = render_outputs(out / "_work" / "layers", p2, out2)
    four = _unique_colors(out2 / "00_转换图.png")
    assert len(four) == 4
    assert four == set(palette.render_map().values()) - {palette.substrate}
    assert metrics["coverage"]["substrate"] == 0
    assert abs(sum(metrics["coverage"].values()) - 1.0) < 1e-3
    alpha = np.asarray(Image.open(out2 / "04_分层_基材.png").convert("RGBA"))[..., 3]
    assert not alpha.any(), "取消基材后，基材分层应是全透明，不残留该颜色"


def test_disabling_any_role_never_shows_that_color_in_outputs(tmp_path: Path) -> None:
    out, palette = _run_fixture(tmp_path)
    layers = out / "_work" / "layers"
    names = ["00_转换图.png", "01_分层_丝印.png", "02_分层_铜.png", "03_分层_露铜.png", "04_分层_基材.png"]
    for role in FIELDS:
        p2 = palette.with_enabled(role, False)
        dest = tmp_path / f"off_{role}"
        dest.mkdir()
        metrics = render_outputs(layers, p2, dest)
        colors = _unique_colors(dest / "00_转换图.png")
        assert len(colors) == 4, role
        assert p2.color(role) not in colors, role
        assert colors == set(palette.render_map().values()) - {p2.color(role)}, role
        coverage_key = "base" if role == "mask" else role
        assert metrics["coverage"][coverage_key] == 0, role
        # 每个输出 PNG 的可见像素里都不能出现被停用的颜色
        stop = np.array([int(p2.color(role)[i:i + 2], 16) for i in (1, 3, 5)], dtype=np.uint8)
        for name in names:
            arr = np.asarray(Image.open(dest / name).convert("RGBA"))
            visible = arr[..., 3] > 0
            if visible.any():
                assert not np.all(arr[visible][:, :3] == stop, axis=1).any(), (role, name)


def test_run_one_honours_disabled_palette_color(tmp_path: Path) -> None:
    base = PaletteLibrary.load(DEFAULT_LIBRARY).get("blue")
    p2 = base.with_enabled("substrate", False)
    out, _ = _run_fixture(tmp_path, p2)
    colors = _unique_colors(out / "00_转换图.png")
    assert len(colors) == 4
    assert p2.substrate not in colors
    meta = json.loads((out / "_work" / "color_regions.json").read_text(encoding="utf-8"))
    assert meta["palette"]["enabled"]["substrate"] is False
    old_mapping = dict(meta["mapping"])
    new_mapping = {rid: FIELDS[(FIELDS.index(role) + 1) % 5] for rid, role in old_mapping.items()}
    remapped = remap_one(out, new_mapping)
    assert remapped["coverage"]["substrate"] == 0
    re_colors = _unique_colors(out / "00_转换图.png")
    assert len(re_colors) == 4 and p2.substrate not in re_colors
    assert remapped["color_regions"]["disabled_roles"] == ["substrate"]
