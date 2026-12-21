"""图像编辑模块：一对多绑定、柳叶笔色块编辑、灰度波点过渡。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from pcb_paint.editor import (
    EditorError,
    _auto_band_mask,
    _read_label_png,
    _visible_role,
    apply_editor,
    editor_snapshot,
    suggest_transitions,
)
from pcb_paint.palette import DEFAULT_LIBRARY, FIELDS, PaletteLibrary
from pcb_paint.worker import remap_one, run_one


def _five_color_source(path: Path) -> Path:
    colors = ["#F1E7D0", "#335C67", "#9E2B2B", "#DF9E3E", "#1B1B1E"]
    h, w = 200, 260
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    y = 0
    for color, bh in zip(colors, [60, 50, 40, 30, 20]):
        arr[y:y + bh] = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        y += bh
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(arr, "RGB").save(path)
    return path


def _fixture(tmp_path: Path) -> tuple[Path, dict]:
    source = _five_color_source(tmp_path / "source.png")
    out = tmp_path / "out"
    (out / "_work").mkdir(parents=True)
    _five_color_source(out / "_work" / "generated.png")
    palette = PaletteLibrary.load(DEFAULT_LIBRARY).get("blue")
    result = run_one(source, out, palette, skip_generate=True, client=None)
    assert result.ok, result.error
    return out, editor_snapshot(out)


def _colors(path: Path) -> set[str]:
    arr = np.asarray(Image.open(path).convert("RGB")).reshape(-1, 3)
    return {f"#{int(r):02X}{int(g):02X}{int(b):02X}" for r, g, b in np.unique(arr, axis=0)}


def _alpha(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGBA"))[..., 3] > 0


def test_editor_initializes_from_mapping_and_noop_matches(tmp_path: Path) -> None:
    out, snap = _fixture(tmp_path)
    w, h = snap["width"], snap["height"]
    assert (w, h) == (260, 200)
    assert snap["revision"] == 1
    mapping = json.loads((out / "_work" / "color_regions.json").read_text(encoding="utf-8"))["mapping"]
    assert snap["bindings"] == {rid: [role] for rid, role in mapping.items()}
    assert (out / "_work" / "editor" / "base_labels.png").exists()
    before = np.asarray(Image.open(out / "00_转换图.png").convert("RGB")).copy()
    result = apply_editor(out, {"bindings": snap["bindings"], "strokes": [], "transitions": []})
    after = np.asarray(Image.open(out / "00_转换图.png").convert("RGB")).copy()
    assert np.array_equal(before, after), "未改动时编辑重渲必须与原成品逐像素一致"
    assert result["revision"] == 2
    with pytest.raises(ValueError, match="图像编辑模块"):
        remap_one(out, mapping)


def test_many_to_many_bindings_show_region_in_multiple_layers(tmp_path: Path) -> None:
    out, snap = _fixture(tmp_path)
    ids = [r["id"] for r in snap["regions"]]
    label_idx = _read_label_png(out / "_work" / "editor" / "labels.png", snap["regions"])
    c1_pixels = int((label_idx == 0).sum())
    assert c1_pixels > 0
    old_silk = int(_alpha(out / "01_分层_丝印.png").sum())
    old_copper = int(_alpha(out / "02_分层_铜.png").sum())
    bindings = {k: list(v) for k, v in snap["bindings"].items()}
    bindings[ids[0]] = ["silk", "copper_mask"]  # 一对多
    res = apply_editor(out, {"bindings": bindings, "strokes": [], "transitions": []})
    assert res["bindings"][ids[0]] == ["copper_mask", "silk"]
    new_silk = int(_alpha(out / "01_分层_丝印.png").sum())
    new_copper = int(_alpha(out / "02_分层_铜.png").sum())
    assert new_silk == old_silk  # 这个样张里 c1 本来就绑着 silk，再加一层不会改变丝印
    assert new_copper == old_copper + c1_pixels
    assert res["coverage"]["silk"] > 0


def test_binding_validation_rejects_unknown_role_and_empty_binding(tmp_path: Path) -> None:
    out, snap = _fixture(tmp_path)
    ids = [r["id"] for r in snap["regions"]]
    bad = {rid: ["silk"] for rid in ids}
    bad[ids[0]] = ["nope"]
    with pytest.raises(EditorError, match="未知板层角色"):
        apply_editor(out, {"bindings": bad, "strokes": [], "transitions": []})
    empty = {rid: [] for rid in ids}
    with pytest.raises(EditorError, match="至少要保留"):
        apply_editor(out, {"bindings": empty, "strokes": [], "transitions": []})


def test_leaf_stroke_changes_region_labels_and_can_undo(tmp_path: Path) -> None:
    out, snap = _fixture(tmp_path)
    labels0 = _read_label_png(out / "_work" / "editor" / "labels.png", snap["regions"])
    # 柳叶笔：从第一条色带中间竖向画到第二条色带，使用另一色区
    stroke = {"id": "s1", "tool": "leaf", "region": snap["regions"][4]["id"], "size": 26,
              "points": [[130, 15], [130, 95]]}
    res = apply_editor(out, {"bindings": snap["bindings"], "strokes": [stroke], "transitions": []})
    labels1 = _read_label_png(out / "_work" / "editor" / "labels.png", res["regions"])
    changed = labels1 != labels0
    assert changed.sum() > 100
    assert (labels1[changed] == 4).all(), "柳叶笔画过的像素应属于选中的色区"
    assert res["strokes"][0]["tool"] == "leaf"
    # 撤销 = 把笔画数组清空，色区图与基线完全一致
    res2 = apply_editor(out, {"bindings": snap["bindings"], "strokes": [], "transitions": []})
    assert res2["strokes"] == []
    labels2 = _read_label_png(out / "_work" / "editor" / "labels.png", snap["regions"])
    assert np.array_equal(labels2, labels0)


def test_round_and_erase_strokes(tmp_path: Path) -> None:
    out, snap = _fixture(tmp_path)
    labels0 = _read_label_png(out / "_work" / "editor" / "labels.png", snap["regions"])
    round_stroke = {"tool": "round", "region": "c5", "size": 12, "points": [[100, 10], [160, 30], [180, 40]]}
    res = apply_editor(out, {"bindings": snap["bindings"], "strokes": [round_stroke], "transitions": []})
    labels1 = _read_label_png(out / "_work" / "editor" / "labels.png", res["regions"])
    assert (labels1 != labels0).sum() > 0
    erase = {"tool": "erase", "size": 20, "points": [[100, 10], [160, 30]]}
    res = apply_editor(out, {"bindings": snap["bindings"], "strokes": [round_stroke, erase], "transitions": []})
    labels2 = _read_label_png(out / "_work" / "editor" / "labels.png", res["regions"])
    assert (labels2 != labels0).sum() < (labels1 != labels0).sum()


def test_suggest_transitions_and_grayscale_halftone(tmp_path: Path) -> None:
    out, snap = _fixture(tmp_path)
    res = suggest_transitions(out, {"limit": 1})
    assert res.get("suggested"), res.get("warnings")
    tr = res["transitions"][0]
    assert tr["fromRole"] != tr["toRole"]
    assert tr["pitch"] > 0 and tr["polygons"] == []
    labels_now = _read_label_png(out / "_work" / "editor" / "labels.png", res["regions"])
    ids_now = [r["id"] for r in res["regions"]]
    m = _auto_band_mask(labels_now, ids_now.index(tr["fromRegion"]), ids_now.index(tr["toRegion"]), tr["band"])
    assert m.any()
    assert int(m.sum()) <= int(labels_now.size * 0.05), "自动建议只能是局部过渡斑块，不能把整张图铺满"
    arr = np.asarray(Image.open(out / "00_转换图.png").convert("RGB"))
    # 过渡蒙版内应只有交接两层的颜色，两种都要出现（不是单色）
    visible = arr[m]
    colors = {f"#{int(r):02X}{int(g):02X}{int(b):02X}" for r, g, b in np.unique(visible, axis=0)}
    palette = snap["palette"]["colors"]
    want = {palette[tr["fromRole"]].upper(), palette[tr["toRole"]].upper()}
    assert colors == want, (colors, want)
    # 过渡带里两种颜色都是零散分布，而不是整块纯色
    dark = min(want, key=lambda c: 0.2126 * int(c[1:3], 16) + 0.7152 * int(c[3:5], 16) + 0.0722 * int(c[5:7], 16))
    light = (want - {dark}).pop()
    rgb_dark = (int(dark[1:3], 16), int(dark[3:5], 16), int(dark[5:7], 16))
    rgb_light = (int(light[1:3], 16), int(light[3:5], 16), int(light[5:7], 16))
    assert int(np.all(visible == rgb_dark, axis=1).sum()) > 0
    assert int(np.all(visible == rgb_light, axis=1).sum()) > 0
    # 改角度 / 间距 / 点大小后画面必须变化
    before = arr.copy()
    for key, value in (("angle", 0), ("pitch", 8), ("dotSize", 1.6)):
        ts = [dict(t) for t in res["transitions"]]
        ts[0][key] = value
        res = apply_editor(out, {"bindings": res["bindings"], "strokes": res["strokes"], "transitions": ts})
        now = np.asarray(Image.open(out / "00_转换图.png").convert("RGB"))
        inside = now[m]
        assert not np.array_equal(before[m], inside), f"{key} 参数变化后过渡带应改变"


def test_transition_validation_warning_and_manual_infer(tmp_path: Path) -> None:
    out, snap = _fixture(tmp_path)
    w, h = snap["width"], snap["height"]
    # 一个只落在单个色区内的框：没有覆盖两个交接层 → 警告并跳过
    single = [[10, 10], [40, 10], [40, 30], [10, 30]]  # 只在第一条色带 c1(silk) 内
    tr = {"id": "t1", "polygons": [single], "fromRole": "silk", "toRole": "copper_mask"}
    res = apply_editor(out, {"bindings": snap["bindings"], "strokes": [], "transitions": [tr]})
    assert any("没有同时覆盖" in w for w in res["warnings"]), res["warnings"]
    # 手动矩形不填 from/to：从框内覆盖最多的两个角色自动推断
    band = [[0, 55], [w - 1, 55], [w - 1, 75], [0, 75]]
    tr2 = {"id": "t2", "polygons": [band], "dotSize": 1.0, "pitch": 6, "angle": 30, "gradient": 1.0}
    res2 = apply_editor(out, {"bindings": snap["bindings"], "strokes": [], "transitions": [tr2]})
    t2 = res2["transitions"][0]
    assert t2["fromRole"] in FIELDS and t2["toRole"] in FIELDS and t2["fromRole"] != t2["toRole"]
    assert res2["warnings"] == [] or any("没有同时覆盖" not in w for w in res2["warnings"])


def test_switch_palette_recolors_without_touching_regions(tmp_path: Path) -> None:
    out, snap = _fixture(tmp_path)
    labels_before = _read_label_png(out / "_work" / "editor" / "labels.png", snap["regions"])
    library = PaletteLibrary.load(DEFAULT_LIBRARY)
    other_slug, other = next(
        (slug, p) for slug, p in library.palettes.items()
        if slug != snap["palette"]["slug"] and all(p.enabled.get(f, True) for f in FIELDS)
    )
    res = apply_editor(out, {
        "bindings": snap["bindings"], "strokes": snap["strokes"], "transitions": snap["transitions"],
        "palette": other_slug,
    })
    assert res["palette"]["slug"] == other_slug
    other_colors = other.to_dict()["colors"]
    assert res["palette"]["colors"] == {f: other_colors[f] for f in FIELDS}
    labels_after = _read_label_png(out / "_work" / "editor" / "labels.png", snap["regions"])
    assert np.array_equal(labels_before, labels_after), "切换 PCB 色系不应改变生成色区图"
    arr = np.asarray(Image.open(out / "00_转换图.png").convert("RGB")).reshape(-1, 3)
    used = {f"#{int(r):02X}{int(g):02X}{int(b):02X}" for r, g, b in np.unique(arr, axis=0)}
    allowed = {str(v).upper() for v in other_colors.values()}
    assert used <= allowed and len(used) >= 3, (used, allowed)
    meta = json.loads((out / "_work" / "color_regions.json").read_text(encoding="utf-8"))
    assert meta["palette"]["slug"] == other_slug
    # 之后不带 palette 的普通编辑沿用刚切换的色系
    res2 = apply_editor(out, {"bindings": res["bindings"], "strokes": res["strokes"], "transitions": res["transitions"]})
    assert res2["palette"]["slug"] == other_slug
    with pytest.raises(EditorError, match="未知的 PCB 色系"):
        apply_editor(out, {
            "bindings": res["bindings"], "strokes": res["strokes"], "transitions": res["transitions"],
            "palette": "no-such-palette",
        })


def test_auto_transition_follows_current_bindings(tmp_path: Path) -> None:
    out, snap = _fixture(tmp_path)
    res = suggest_transitions(out, {"limit": 1})
    tr = res["transitions"][0]
    from_region, to_region = tr["fromRegion"], tr["toRegion"]
    assert from_region and to_region
    labels_now = _read_label_png(out / "_work" / "editor" / "labels.png", res["regions"])
    ids_now = [r["id"] for r in res["regions"]]
    m = _auto_band_mask(labels_now, ids_now.index(from_region), ids_now.index(to_region), tr["band"])
    assert (m & (labels_now == ids_now.index(from_region))).any()
    assert (m & (labels_now == ids_now.index(to_region))).any()

    # 改了 c2 的绑定后，自动过渡的 toRole 必须跟到新角色，而不是继续用旧 fromRole 画满旧边界
    bindings = {k: list(v) for k, v in res["bindings"].items()}
    old_to = next(r for r in bindings[to_region])
    new_to = next(r for r in FIELDS if r not in bindings[from_region] and r != old_to)
    bindings[to_region] = [new_to]
    res2 = apply_editor(out, {"bindings": bindings, "strokes": [], "transitions": res["transitions"]})
    tr2 = res2["transitions"][0]
    assert tr2["fromRole"] == _visible_role(from_region, bindings)
    assert tr2["toRole"] == new_to
    assert tr2["fromRole"] != tr2["toRole"]


def test_legacy_auto_polygons_migrate_to_local_band(tmp_path: Path) -> None:
    out, snap = _fixture(tmp_path)
    res = suggest_transitions(out, {"limit": 1})
    w, h = snap["width"], snap["height"]
    state_path = out / "_work" / "editor" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    tr = state["transitions"][0]
    before_role = tr["fromRole"]
    tr["fromRole"] = next(r for r in FIELDS if r != before_role and r != tr["toRole"])
    tr["polygons"] = [[[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]]]  # 旧版填满孔洞的坏数据
    tr.pop("band", None)
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    rev_before = state["revision"]
    migrated = editor_snapshot(out)
    assert migrated["revision"] == rev_before + 1
    m_tr = migrated["transitions"][0]
    assert m_tr["polygons"] == [] and "band" in m_tr
    assert m_tr["fromRole"] == before_role
    labels_now = _read_label_png(out / "_work" / "editor" / "labels.png", migrated["regions"])
    ids_now = [r["id"] for r in migrated["regions"]]
    m = _auto_band_mask(labels_now, ids_now.index(m_tr["fromRegion"]), ids_now.index(m_tr["toRegion"]), m_tr["band"])
    assert int(m.sum()) <= int(labels_now.size * 0.05)
