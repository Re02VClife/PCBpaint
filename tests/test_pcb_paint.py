"""pcb_paint 插件：色号库与渲染的最小回归测试。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

from pcb_art.color_quantize import srgb_to_lab
from pcb_paint.palette import (
    CARD_PALETTES,
    FIELDS,
    FREE_COLOR_PROMPT,
    PaletteLibrary,
    PcbPalette,
    preview_image,
)
from pcb_paint.worker import render_outputs


def _lib(tmp_path: Path) -> PaletteLibrary:
    path = tmp_path / "palettes.json"
    lib = PaletteLibrary.load(path)
    return lib


def test_default_library_has_five_cards(tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    assert set(CARD_PALETTES) <= set(lib.palettes)
    for slug in CARD_PALETTES:
        assert lib.get(slug).source == "card"


def test_library_roundtrip_and_edit(tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    lib.set_color("blue", "copper_mask", "#0066CC")
    reloaded = PaletteLibrary.load(lib.path)
    assert reloaded.get("blue").copper_mask == "#0066CC"

    lib.add(PcbPalette("teal", "青阻焊", "#AEAE67", "#E6BC4E", "#2AA198", "#0E3A38", "#FFFFFF"))
    assert lib.get("teal").label == "青阻焊"
    lib.remove("teal")
    assert "teal" not in lib.palettes


def test_set_color_rejects_bad_hex(tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    try:
        lib.set_color("blue", "silk", "not-a-color")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("非法色号应当被拒绝")


def test_quantize_map_separates_black_and_white(tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    for slug in ("black", "white"):
        p = lib.get(slug)
        q = p.quantize_map(min_separation=18.0)
        a = srgb_to_lab(np.array(_rgb(q["black_purple"]))[None, None, :] / 255.0)[0, 0]
        b = srgb_to_lab(np.array(_rgb(q["red_purple"]))[None, None, :] / 255.0)[0, 0]
        assert float(np.linalg.norm(a - b)) >= 17.0, slug


def test_render_outputs_writes_four_png(tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    layer_dir = tmp_path / "layers"
    layer_dir.mkdir()
    h, w = 40, 30

    def write(name: str, mask: np.ndarray) -> None:
        arr = np.zeros((h, w, 4), np.uint8)
        arr[..., 3] = np.where(mask, 255, 0)
        Image.fromarray(arr, "RGBA").save(layer_dir / name)

    silk = np.zeros((h, w), bool)
    silk[2:8, 2:10] = True
    copper = np.zeros((h, w), bool)
    copper[10:30, 5:25] = True
    gold = np.zeros((h, w), bool)
    gold[12:16, 8:12] = True
    write("white_silkscreen.png", silk)
    write("purple_top_art.png", copper & ~gold)
    write("gold_exposed_copper.png", gold)
    # 第五层：基材（开窗无铜）。2026-12-10 起 render_outputs 要求它存在。
    substrate = np.zeros((h, w), bool)
    substrate[30:34, 18:24] = True
    write("substrate_exposed.png", substrate)

    out = tmp_path / "out"
    out.mkdir()
    metrics = render_outputs(layer_dir, lib.get("blue"), out)
    assert metrics["canvas"] == [w, h]
    for name in ("00_转换图.png", "01_分层_丝印.png", "02_分层_铜.png",
                 "03_分层_露铜.png", "04_分层_基材.png"):
        assert (out / name).exists()
    arr = np.asarray(Image.open(out / "00_转换图.png").convert("RGB"))
    assert tuple(arr[3, 3]) == _rgb("#FFFFFF")      # 丝印
    assert tuple(arr[20, 20]) == _rgb("#0061BE")    # 铺铜阻焊
    assert tuple(arr[13, 9]) == _rgb("#E6BC4E")     # 裸铜
    assert tuple(arr[31, 20]) == _rgb("#AEAE67")    # 基材
    assert tuple(arr[35, 2]) == _rgb("#002B6B")     # 板底

    # 分层必须是透明底：无墨迹处 alpha=0，不能被板底色填成实色
    silk_png = np.asarray(Image.open(out / "01_分层_丝印.png"))
    copper_png = np.asarray(Image.open(out / "02_分层_铜.png"))
    gold_png = np.asarray(Image.open(out / "03_分层_露铜.png"))
    substrate_png = np.asarray(Image.open(out / "04_分层_基材.png"))
    for name, png in (("丝印", silk_png), ("铜", copper_png),
                      ("露铜", gold_png), ("基材", substrate_png)):
        assert png.shape[-1] == 4, f"{name} 层应为 RGBA"
        assert png[35, 2][3] == 0, f"{name} 层板底处应透明"
    assert tuple(silk_png[3, 3]) == (*_rgb("#FFFFFF"), 255)
    assert tuple(copper_png[20, 20]) == (*_rgb("#0061BE"), 255)
    assert tuple(gold_png[13, 9]) == (*_rgb("#E6BC4E"), 255)
    assert tuple(substrate_png[31, 20]) == (*_rgb("#AEAE67"), 255)


def test_prompt_is_free_five_color(tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    prompt = lib.get("purple").prompt()
    assert prompt == lib.get("blue").prompt(), "默认提示词不应再随色号库变化"
    assert "5 种颜色" in prompt and "自由决定" in prompt
    assert "原图" in prompt
    assert "平涂" in prompt and "硬边色块" in prompt, "默认提示词应吸收平涂风格共性"
    assert "#" not in prompt, "自由五色提示词不应出现固定十六进制色号"


def test_style_prompt_doc_covers_all_reference_images() -> None:
    repo = Path(__file__).resolve().parents[1]
    doc = (repo / "docs/style-prompts/平涂风格.md").read_text(encoding="utf-8")
    assert FREE_COLOR_PROMPT.strip() in doc, "文档里的共性提示词必须与代码同步"
    names = [
        "090f2484757f07ab7affa5888e062fe41580380943.png",
        "0a269f91-a6ef-4c38-9cf8-b85e43cee7da.png",
        "1740076578895.jpg",
        "1792977202469.jpeg",
        "479e7636-7697-4d8a-ac08-9f17931c3fd1.png",
        "508ad6426da9ae83be7ecf30bb86e2b01580380943.png",
        "6e701fc5-e852-41fe-bff0-96b327b9d4f3.png",
        "a241f5653f4befd62645a82c900ad75f1580380943.png",
        "a9b1a50f-3ba0-46fb-9902-dd22e9cd2302.png",
        "b63bb769ece4625c7ba253d42931d27d1580380943.png",
        "Camera_1040g3k031bt4tooj0e005p959hpaj8pekbplfsg.jpg",
        "Camera_XHS_17497179528011040g00831hrs1ubhj4005pp8kah21cdcj5qo098.jpg",
        "Camera_XHS_17646812008651040g2sg31jhtpdot32605p360jm3otcusksea28.jpg",
        "Camera_XHS_17646812108661040g2sg31jhtpdot324g5p360jm3otcul3nalq0.jpg",
        "Camera_XHS_17759744534331040g2sg31ir9g3jg1ed048t18ajo3g53fjkbgg8.jpg",
        "Camera_XHS_17791767293471040g2sg3205djt7el4i05plgrm17c1v5otrt2s8.jpg",
        "Camera_XHS_17892143428421040g2sg3203c5a7d3qig5po3f867c5pq3vlg3p0.jpg",
        "Camera_XHS_17925265874261040g2sg326fbk81nl82g5p4dgaik6l9o9uh68uo.jpg",
        "Camera_XHS_1792745970825notes_pre_post_1040g3k8326kt14iikq605oeqcvl41tcap55gq4g.jpg",
        "e02ffe19-87fc-49cb-be7a-c158cfd7f865.png",
        "IMG_1794932000560.jpg",
        "IMG_1794932008856.png.jpg",
        "屏幕截图 2026-12-04 221601.png",
    ]
    assert len(names) == 23
    for name in names:
        assert f"`{name}`" in doc, f"反推文档漏掉了 {name}"


def test_preview_image(tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    img = preview_image(lib.sorted(include_estimated=False), width=500, bar_h=40)
    assert img.width == 500
    assert img.height >= 40 * len(CARD_PALETTES)


def test_library_json_is_editable(tmp_path: Path) -> None:
    lib = _lib(tmp_path)
    raw = json.loads(lib.path.read_text(encoding="utf-8"))
    for item in raw["palettes"]:
        if item["slug"] == "blue":
            item["colors"]["silk"] = "#F0F0F0"
    lib.path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert PaletteLibrary.load(lib.path).get("blue").silk == "#F0F0F0"
    assert set(raw["fields"]) == set(FIELDS)


def test_migrates_legacy_dict_library(tmp_path: Path) -> None:
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps({
        "schema": 1,
        "palettes": {
            "blue": {
                "label": "蓝阻焊", "source": "card", "hint": "旧格式",
                "colors": {
                    "substrate": "#AEAE67", "copper": "#E6BC4E",
                    "copper_mask": "#0061BE", "mask": "#002B6B", "silk": "#FFFFFF",
                },
            }
        },
    }, ensure_ascii=False), encoding="utf-8")
    lib = PaletteLibrary.load(path)
    assert lib.get("blue").label == "蓝阻焊"
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert isinstance(raw["palettes"], list) and raw["palettes"][0]["slug"] == "blue"
    assert raw["revision"] >= 1


def test_revision_optimistic_lock(tmp_path: Path) -> None:
    from pcb_paint.palette import PaletteConflict

    lib = _lib(tmp_path)
    stale = lib.revision
    lib.set_color("blue", "silk", "#F0F0F0")
    try:
        lib.set_color("blue", "silk", "#E0E0E0", expected_revision=stale)
    except PaletteConflict:
        pass
    else:  # pragma: no cover
        raise AssertionError("过期 revision 应当被拒绝")
    lib.set_color("blue", "silk", "#E0E0E0", expected_revision=lib.revision)
    assert PaletteLibrary.load(lib.path).get("blue").silk == "#E0E0E0"


def _rgb(hexv: str) -> tuple[int, int, int]:
    v = hexv.lstrip("#")
    return (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16))


def test_event_sink_emits_protocol(capsys) -> None:
    from pcb_paint.worker import EventSink

    sink = EventSink(job_id="job_test", enabled=True)
    sink.emit("item_done", item={"index": 1, "status": "success"})
    sink.emit("job_done", total=1, succeeded=1, failed=0)
    lines = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert [line["event"] for line in lines] == ["item_done", "job_done"]
    assert lines[0]["version"] == 1 and lines[0]["job_id"] == "job_test"
    assert [line["sequence"] for line in lines] == [1, 2]
    assert lines[0]["item"]["status"] == "success"


def test_event_sink_disabled_is_silent(capsys) -> None:
    from pcb_paint.worker import EventSink

    EventSink(job_id="x", enabled=False).emit("job_started", total=1)
    assert capsys.readouterr().out == ""
