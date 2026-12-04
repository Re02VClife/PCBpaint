"""`pcb_art.eda_adapter` 的单元测试。

覆盖范围（全部离线，不启 daemon、不开 EasyEDA、不写工程结构）：

1. CLI 参数拼装：全局 flag、路由 flag、silk 的 ``--width`` 到底是不是 mil；
2. JSON 提取的容错：脏输出、前置日志、尾部人读摘要、错误信封；
3. mm→mil 换算与 **y 轴翻转**；
4. ``execute`` 在某个 task 失败时**不继续**后续 task（假 CLI 桩）；
5. ``unsupported`` 层的如实标注（负空间 / 阻焊开窗）；
6. ``health`` 的三种状态解析（daemon 挂 / connector 未连 / 正常）；
7. SVG 解析（矩形 / 路径 / 圆弧 / 孔洞）与 even-odd 分类。

真实 CLI 调用一律通过继承 ``EDAAdapter`` 覆盖 ``_execute`` 来屏蔽。
``easyeda health`` 的样本来自本机 v1.20.0 的**真实输出**（见 docs/EDA-FINDINGS.md）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pcb_art.config import Config
from pcb_art.eda_adapter import (
    DEFAULT_EASYEDA_BIN,
    JLCPCB_SILK_MIN_MIL,
    MIL_PER_MM,
    CliResult,
    EDAAdapter,
    EdaError,
    EdaUnavailable,
    FORBIDDEN_ACTIONS,
    Ring,
    _split_fields,
    extract_json,
    fmt_mil,
    mil_to_mm,
    mm_to_mil,
    parse_svg,
    placement_for_bbox,
    point_in_polygon,
    polygon_area,
    ring_contains,
    ring_to_mil_points,
)
from pcb_art.log import NullLogger

BIN = "easyeda"


# --------------------------------------------------------------------------
# 测试用的假 CLI
# --------------------------------------------------------------------------

class StubAdapter(EDAAdapter):
    prefer_bridge = False  # 固定走 CLI 分支，测试 mock 才有意义
    """把 ``_execute`` 换成查表，其余逻辑全部走真代码。"""

    def __init__(self, *args, responses: dict[str, tuple[int, str, str]] | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.responses = responses or {}
        self.invoked: list[list[str]] = []

    def _execute(self, argv: list[str], timeout: float) -> CliResult:
        self.invoked.append(list(argv))
        # 用"去掉可执行文件与全局 flag"的尾段去匹配响应键
        key = " ".join(a for a in argv[1:] if not a.startswith("--") and a not in (self.project, self.document, self.window))
        for needle, (code, stdout, stderr) in self.responses.items():
            if needle in key:
                return CliResult(
                    ok=code == 0,
                    code=code,
                    stdout=stdout,
                    stderr=stderr,
                    json=extract_json(stdout) or extract_json(stderr),
                    argv=argv,
                    elapsed_s=0.01,
                )
        return CliResult(ok=True, code=0, stdout="{}", stderr="", json={}, argv=argv, elapsed_s=0.01)


def make_adapter(tmp_path: Path | None = None, responses=None, **kwargs) -> StubAdapter:
    cfg = Config()
    cfg.eda.dry_run_required = False  # 默认放宽，测试里按需打开
    return StubAdapter(
        cfg,
        NullLogger(),
        bin_path=BIN,
        out_dir=tmp_path,
        responses=responses or {},
        **kwargs,
    )


def cli_json(payload: dict | list, code: int = 0) -> tuple[int, str, str]:
    return code, json.dumps(payload, ensure_ascii=False), ""


def write_svg(path: Path, body: str, *, viewbox: str = "0 0 54 86") -> Path:
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="54mm" height="86mm" viewBox="{viewbox}">\n'
        f"  {body}\n</svg>\n",
        encoding="utf-8",
    )
    return path


def make_manifest(base: Path, *, name: str = "white_silkscreen", svg: str = "silk.svg") -> dict:
    return {
        "_base_dir": str(base),
        "board": {"width_mm": 54, "height_mm": 86},
        "palette": {},
        "layers": [
            {"name": "white_silkscreen", "type": "silkscreen", "svg": svg if name == "white_silkscreen" else "silk.svg"},
            {"name": "gold_exposed_copper", "type": "copper", "svg": "copper.svg"},
            {"name": "purple_top_art", "type": "copper", "svg": "copper2.svg"},
            {"name": "dark_purple_negative", "type": "negative_space"},
        ],
    }


# --------------------------------------------------------------------------
# 1. 单位换算与 y 轴翻转
# --------------------------------------------------------------------------

def test_mil_per_mm_is_exact_not_39_37():
    assert MIL_PER_MM == pytest.approx(39.37007874015748, rel=0, abs=1e-15)
    assert mm_to_mil(1.0) == pytest.approx(39.37007874015748)
    assert mm_to_mil(54.0) == pytest.approx(2125.984251968504, abs=1e-9)
    assert mm_to_mil(86.0) == pytest.approx(3385.8267716535435, abs=1e-9)
    assert mil_to_mm(mm_to_mil(54.0)) == pytest.approx(54.0, abs=1e-12)


def test_fmt_mil_keeps_precision_without_trailing_zeros():
    assert fmt_mil(2125.984251968504) == "2125.984251969"
    assert fmt_mil(0.0) == "0"
    assert fmt_mil(-1000.0) == "-1000"
    assert fmt_mil(7.874015748031496) == "7.874015748"


def test_placement_flips_y_for_full_board():
    """54x86mm 满版 SVG，落点应是板框左上角，往 y 负方向生长。"""
    place = placement_for_bbox((0.0, 0.0, 54.0, 86.0), board_origin_mil=(0.0, mm_to_mil(86.0)))
    assert place["width_mil"] == pytest.approx(2125.984251968504, abs=1e-9)
    assert place["height_mil"] == pytest.approx(3385.8267716535435, abs=1e-9)
    assert place["x_mil"] == pytest.approx(0.0, abs=1e-9)
    assert place["y_mil"] == pytest.approx(3385.8267716535435, abs=1e-9)
    # bbox = [minX, minY, maxX, maxY]，且 minY = y - height
    assert place["bbox_mil"] == pytest.approx([0.0, 0.0, 2125.984251968504, 3385.8267716535435], abs=1e-9)


def test_placement_compensates_content_offset():
    """内容 bbox 不从 (0,0) 开始时，--x/--y 必须补偿偏移（否则图层互相错位）。"""
    bbox_mm = (10.0, 10.0, 30.0, 70.0)
    place = placement_for_bbox(bbox_mm, board_origin_mil=(0.0, mm_to_mil(86.0)))
    assert place["width_mil"] == pytest.approx(20 * MIL_PER_MM, abs=1e-9)
    assert place["x_mil"] == pytest.approx(10 * MIL_PER_MM, abs=1e-9)
    # y 翻转：SVG 的 v0=10mm 对应板顶往下 10mm
    assert place["y_mil"] == pytest.approx(mm_to_mil(86.0) - 10 * MIL_PER_MM, abs=1e-9)
    assert place["bbox_mil"][1] == pytest.approx(place["y_mil"] - place["height_mil"], abs=1e-9)


def test_placement_rejects_degenerate_bbox():
    with pytest.raises(EdaError, match="退化"):
        placement_for_bbox((0.0, 0.0, 0.0, 10.0))
    with pytest.raises(EdaError, match="必须是 4 个数"):
        placement_for_bbox((0.0, 0.0, 10.0))


def test_ring_to_mil_points_flips_y():
    ring = Ring(points=[(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)])
    points = ring_to_mil_points(ring, board_origin_mil=(0.0, mm_to_mil(86.0)))
    ys = [p[1] for p in points]
    assert min(ys) == pytest.approx(mm_to_mil(86.0) - 10 * MIL_PER_MM, abs=1e-3)
    assert max(ys) == pytest.approx(mm_to_mil(86.0), abs=1e-3)


# --------------------------------------------------------------------------
# 2. JSON 提取的容错
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text,expected",
    [
        ('{"a": 1}', {"a": 1}),
        ('  \n{"a": 2}\n', {"a": 2}),
        ('loading...\n{"ok": true, "result": {"x": 1}}\n✓ done\n', {"ok": True, "result": {"x": 1}}),
        ('[{"name": "system.health"}]', [{"name": "system.health"}]),
        ('garbage {not json} then {"ok": true}', {"ok": True}),
        ('no json at all', None),
        ('', None),
        (None, None),  # type: ignore[arg-type]
        ('{"broken": ', None),
        ('前缀中文\n{"状态": "ok"}\n尾随中文摘要，没有花括号', {"状态": "ok"}),
    ],
)
def test_extract_json_tolerates_dirty_output(text, expected):
    assert extract_json(text) == expected


def test_extract_json_takes_first_object_when_two_present():
    text = '{"first": 1}\n{"second": 2}'
    assert extract_json(text) == {"first": 1}


def test_cli_result_parses_error_envelope():
    """NO_CONNECTOR 信封是真实输出（无窗口时 pcb docs 的返回）。"""
    payload = {
        "id": "req_1",
        "type": "response",
        "version": "v1",
        "ok": False,
        "error": {
            "code": "NO_CONNECTOR",
            "message": "no EasyEDA connector is available",
            "detail": "start EasyEDA with the connector extension, then retry",
        },
    }
    result = CliResult(
        ok=False, code=1, stdout=json.dumps(payload), stderr="",
        json=payload, argv=["easyeda", "pcb", "docs"], elapsed_s=0.1,
    )
    assert result.error_code == "NO_CONNECTOR"
    assert "no EasyEDA connector is available" in result.error_message
    assert "connector extension" in result.error_message


def test_cli_result_payload_wraps_list():
    result = CliResult(ok=True, code=0, stdout="[]", stderr="", json=[],
                       argv=["easyeda", "actions"], elapsed_s=0.0)
    assert result.payload == {"items": []}


# --------------------------------------------------------------------------
# 3. CLI 参数拼装
# --------------------------------------------------------------------------

def test_build_argv_puts_global_flags_before_subcommand():
    adapter = make_adapter(project="DEMO", document="PCB-1", window="win-1")
    argv = adapter.build_argv(["pcb", "docs"])
    assert argv == [BIN, "--project", "DEMO", "--window", "win-1", "--doc", "PCB-1", "pcb", "docs"]


def test_build_argv_without_routing_flags():
    adapter = make_adapter()
    assert adapter.build_argv(["health"]) == [BIN, "health"]


def test_build_argv_rejects_empty():
    adapter = make_adapter()
    with pytest.raises(EdaError, match="不能为空"):
        adapter.build_argv([])


def test_cli_passes_list_args_never_shell_string(tmp_path: Path):
    """必须用 list[str]，含空格/引号的路径也不能被拼成 shell 字符串。"""
    adapter = make_adapter()
    weird = tmp_path / "有 空格 的 logo.svg"
    adapter.cli(["pcb", "silk-import-svg", "--file", str(weird)])
    argv = adapter.invoked[-1]
    assert isinstance(argv, list)
    assert str(weird) in argv
    assert argv[-1] == str(weird)  # 单元素，没被拆分
    assert adapter.calls[-1]["argv"] == argv


def test_silk_task_argv_has_layer_width_in_mil_and_nfth_threshold(tmp_path: Path):
    svg = write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="54" height="86" fill="#000"/>')
    adapter = make_adapter(tmp_path)
    plan = adapter.build_plan(
        {"_base_dir": str(tmp_path), "board": {"width_mm": 54, "height_mm": 86},
         "layers": [{"name": "white_silkscreen", "svg": svg.name}]}
    )
    tasks = [t for t in plan["tasks"] if t["action"] == "pcb.silk.import_svg"]
    assert len(tasks) == 1
    argv = tasks[0]["argv"]
    assert argv[:2] == ["pcb", "silk-import-svg"]
    assert "--layer" in argv and argv[argv.index("--layer") + 1] == "3"
    # --width 必须是 mil，且等于 54mm 的 mil 值
    width = float(argv[argv.index("--width") + 1])
    assert width == pytest.approx(2125.984251968504, abs=1e-6)
    # --min-line-width 用项目自己的 min_feature_mm（0.25mm ≥ 嘉立创 6mil）
    min_line = float(argv[argv.index("--min-line-width") + 1])
    assert min_line == pytest.approx(9.842519685, abs=1e-6)
    assert min_line >= JLCPCB_SILK_MIN_MIL
    # 落点：板框左上角
    assert float(argv[argv.index("--x") + 1]) == pytest.approx(0.0, abs=1e-6)
    assert float(argv[argv.index("--y") + 1]) == pytest.approx(3385.8267716535435, abs=1e-6)


def test_copper_task_argv_uses_points_and_layer_id(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="54" height="86" fill="#000"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="5" y="5" width="10" height="10" fill="#000"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="10" height="10" fill="#000"/>')
    adapter = make_adapter(tmp_path)
    plan = adapter.build_plan(make_manifest(tmp_path))
    copper = [t for t in plan["tasks"] if t["action"] == "pcb.fill.create"]
    # gold 与 purple 合并成 top_copper，且每个连通块一个 task
    assert len(copper) == 2
    for task in copper:
        argv = task["argv"]
        assert argv[:3] == ["pcb", "fill", "create"]
        assert argv[argv.index("--layer") + 1] == "1"
        points = json.loads(argv[argv.index("--points") + 1])
        assert len(points) >= 3
        assert all(isinstance(p, list) and len(p) == 2 for p in points)
        assert task["layer"] == "top_copper"
        assert task["visual_layers"] == ["gold", "red_purple"]


# --------------------------------------------------------------------------
# 4. SVG 解析与 even-odd
# --------------------------------------------------------------------------

def test_parse_rect_gives_ring_and_bbox():
    parsed = parse_svg(
        '<svg viewBox="0 0 54 86"><rect x="10" y="20" width="30" height="40"/></svg>'
    )
    assert len(parsed.rings) == 1
    assert parsed.ink_bbox() == pytest.approx((10.0, 20.0, 40.0, 60.0))


def test_parse_path_with_hole_classifies_as_outer_plus_hole():
    svg = (
        '<svg viewBox="0 0 54 86"><path fill-rule="evenodd" '
        'd="M 10 10 H 40 V 40 H 10 Z M 20 20 H 30 V 30 H 20 Z"/></svg>'
    )
    parsed = parse_svg(svg)
    outers, holes = parsed.classify()
    assert len(outers) == 1 and len(holes) == 1
    assert outers[0].area > holes[0].area


def test_concentric_circles_are_not_both_holes():
    """同心圆环：外环的中点也落在内环里，用中点判定会把外环误判成洞（实测踩过）。"""
    svg = (
        '<svg viewBox="0 0 54 86"><path fill-rule="evenodd" '
        'd="M 27 20 A 15 15 0 1 0 27 50 A 15 15 0 1 0 27 20 Z '
        'M 27 27 A 8 8 0 1 1 27 43 A 8 8 0 1 1 27 27 Z"/></svg>'
    )
    parsed = parse_svg(svg)
    outers, holes = parsed.classify()
    assert len(outers) == 1
    assert len(holes) == 1
    box = parsed.ink_bbox()
    assert box[2] - box[0] == pytest.approx(30.0, abs=0.2)
    assert box[3] - box[1] == pytest.approx(30.0, abs=0.2)


def test_parse_transform_translate_and_scale():
    svg = (
        '<svg viewBox="0 0 54 86"><g transform="translate(10,20) scale(2)">'
        '<rect x="0" y="0" width="5" height="5"/></g></svg>'
    )
    parsed = parse_svg(svg)
    assert parsed.ink_bbox() == pytest.approx((10.0, 20.0, 20.0, 30.0))


def test_parse_circle_samples_into_ring():
    parsed = parse_svg('<svg viewBox="0 0 54 86"><circle cx="27" cy="43" r="10"/></svg>')
    assert len(parsed.rings) == 1
    box = parsed.ink_bbox()
    assert box[2] - box[0] == pytest.approx(20.0, abs=0.05)


def test_parse_rejects_non_svg_and_unsupported_transform():
    with pytest.raises(EdaError, match="SVG"):
        parse_svg("not an svg at all")
    with pytest.raises(EdaError, match="transform"):
        parse_svg('<svg viewBox="0 0 10 10"><g transform="rotate(30)"><rect width="1" height="1"/></g></svg>')


def test_parse_warns_on_unknown_element():
    parsed = parse_svg(
        '<svg viewBox="0 0 10 10"><rect width="1" height="1"/><foobar x="1"/></svg>'
    )
    assert any("foobar" in w for w in parsed.warnings)


def test_overlaps_detects_partial_overlap_but_not_nesting():
    svg = (
        '<svg viewBox="0 0 54 86">'
        '<rect x="0" y="0" width="20" height="20"/>'
        '<rect x="10" y="10" width="20" height="20"/>'
        "</svg>"
    )
    assert len(parse_svg(svg).overlaps()) == 1
    nested = (
        '<svg viewBox="0 0 54 86">'
        '<rect x="0" y="0" width="40" height="40"/>'
        '<rect x="10" y="10" width="5" height="5"/>'
        "</svg>"
    )
    assert parse_svg(nested).overlaps() == []


def test_ring_contains_and_point_in_polygon():
    square = Ring(points=[(0, 0), (10, 0), (10, 10), (0, 10)])
    inner = Ring(points=[(2, 2), (4, 2), (4, 4), (2, 4)])
    assert ring_contains(square, inner)
    assert not ring_contains(inner, square)
    assert point_in_polygon((5, 5), square.points)
    assert not point_in_polygon((15, 5), square.points)


def test_polygon_area():
    assert polygon_area([[0, 0], [10, 0], [10, 10], [0, 10]]) == pytest.approx(100.0)
    assert polygon_area([[0, 0], [1, 0]]) == 0.0


# --------------------------------------------------------------------------
# 5. health 的三种状态
# --------------------------------------------------------------------------

# 本机 v1.20.0 的真实输出（daemon ok / connector fail），尾部还有人读摘要
HEALTH_CONNECTOR_MISSING = """
{
  "status": "found",
  "host": "127.0.0.1",
  "ports": "60832-60841",
  "found": {"port": 60832, "service": "easyeda-agent",
            "raw": {"pid": 26408, "service": "easyeda-agent", "version": "v1.20.0",
                    "status": "ok", "port": 60832, "windows": []}},
  "versionGate": {"cli": "v1.20.0", "daemon": "v1.20.0", "verdict": "ok"},
  "checks": [
    {"name": "daemon", "status": "ok", "detail": "v1.20.0 运行在端口 60832"},
    {"name": "connector", "status": "fail", "detail": "没有 EasyEDA 窗口连上 daemon"}
  ],
  "checked": [{"port": 60832, "status": "ok"}]
}
✓ daemon    v1.20.0 运行在端口 60832
✗ connector 没有 EasyEDA 窗口连上 daemon
未就绪：按 → 的步骤处理后重跑 `easyeda health`。
"""

HEALTH_OK = json.dumps(
    {
        "status": "found",
        "found": {"port": 60832, "raw": {"version": "v1.20.0", "windows": [{"windowId": "win-1"}]}},
        "versionGate": {"cli": "v1.20.0", "daemon": "v1.20.0", "verdict": "ok"},
        "checks": [
            {"name": "daemon", "status": "ok"},
            {"name": "connector", "status": "ok"},
        ],
    },
    ensure_ascii=False,
)

HEALTH_DAEMON_DOWN = 'no easyeda-agent daemon found on ports 60832-60841; start it with `easyeda daemon start --background`\n'


def test_health_connector_missing_is_distinct_from_daemon_down():
    adapter = make_adapter(responses={"health": (0, HEALTH_CONNECTOR_MISSING, "")})
    report = adapter.health()
    assert report["state"] == "connector_missing"
    assert report["daemon"] == "ok"
    assert report["connector"] == "fail"
    assert report["ready"] is False
    assert report["windows"] == []
    assert "窗口" in report["blocked_reason"]
    # 版本信息要能带出来
    assert report["version"]["cli"] == "v1.20.0"


def test_health_ok_when_connector_and_window_present():
    adapter = make_adapter(responses={"health": (0, HEALTH_OK, "")})
    report = adapter.health()
    assert report["state"] == "ok"
    assert report["ready"] is True
    assert report["windows"] and report["windows"][0]["windowId"] == "win-1"
    assert report["blocked_reason"] == ""


def test_health_daemon_down():
    adapter = make_adapter(responses={"health": (1, HEALTH_DAEMON_DOWN, "")})
    report = adapter.health()
    assert report["state"] == "daemon_down"
    assert report["ready"] is False
    assert "daemon" in report["blocked_reason"]


def test_health_unknown_when_no_signal():
    adapter = make_adapter(responses={"health": (0, "whatever", "")})
    report = adapter.health()
    assert report["state"] == "unknown"
    assert report["ready"] is False


def test_require_ready_raises_with_actionable_message():
    adapter = make_adapter(responses={"health": (0, HEALTH_CONNECTOR_MISSING, "")})
    with pytest.raises(EdaUnavailable, match="窗口"):
        adapter.require_ready()


def test_health_does_not_use_exit_code_as_readiness():
    """`easyeda health` 在 connector 失败时仍返回 0，不能拿退出码当就绪信号。"""
    adapter = make_adapter(responses={"health": (0, HEALTH_CONNECTOR_MISSING, "")})
    assert adapter.health()["ready"] is False


# --------------------------------------------------------------------------
# 6. action 目录与白名单
# --------------------------------------------------------------------------

def test_inspect_action_reads_real_catalog():
    adapter = make_adapter()
    info = adapter.inspect_action("pcb.silk.import_svg")
    assert info["is_mutating"] is True
    assert info["supports_dry_run"] is True
    assert info["returns_object_ids"] is True
    assert "polygons" in info["required_fields"]
    assert "layer" in info["optional_fields"]
    assert info["access"]["verification"] == "save-reload"
    assert "primitiveId" in " ".join(json.dumps(info).split())


def test_inspect_action_rejects_unknown_name():
    adapter = make_adapter()
    with pytest.raises(EdaError, match="不在本机目录"):
        adapter.inspect_action("pcb.artwork.import_svg")


def test_inspect_action_flags_fill_create_has_no_dry_run():
    adapter = make_adapter()
    info = adapter.inspect_action("pcb.fill.create")
    assert info["supports_dry_run"] is False
    assert "net" in info["optional_fields"]  # 无网铜填充是允许的


def test_forbidden_actions_are_rejected():
    adapter = make_adapter()
    for action in ("board.new", "board.new_pcb", "pcb.page.clear", "pcb.document.delete"):
        assert action in FORBIDDEN_ACTIONS
        with pytest.raises(EdaError, match="禁止"):
            adapter._assert_action_allowed(action)


def test_unknown_action_is_rejected_by_whitelist():
    adapter = make_adapter()
    with pytest.raises(EdaError, match="白名单"):
        adapter._assert_action_allowed("schematic.drc.check")


def test_split_fields_parses_required_and_optional():
    required, optional = _split_fields(
        [
            "polygons (required: complex polygon)",
            "x (mil, required — artwork top-left)",
            "layer optional (3|4, default 3)",
            "net optional",
        ]
    )
    assert required == ["polygons", "x"]
    assert optional == ["layer", "net"]


# --------------------------------------------------------------------------
# 7. unsupported 层的如实标注
# --------------------------------------------------------------------------

def test_negative_space_layer_is_reported_unsupported(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="10" height="10"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="5" y="5" width="10" height="10"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="10" height="10"/>')
    adapter = make_adapter(tmp_path)
    plan = adapter.build_plan(make_manifest(tmp_path))
    unsupported = {item["layer"]: item for item in plan["unsupported"]}
    assert "dark_purple_negative" in unsupported
    entry = unsupported["dark_purple_negative"]
    assert entry["action"] is None
    assert entry["manufacturing_target"] is None
    assert "负空间" in entry["reason"]


def test_manual_actions_always_mention_solder_mask():
    adapter = make_adapter()
    items = {item["item"]: item for item in adapter._manual_actions()}
    assert "solder_mask_aperture" in items
    assert "阻焊" in items["solder_mask_aperture"]["reason"]
    assert "人工" in items["solder_mask_aperture"]["reason"]
    assert "negative_space" in items


def test_layer_support_table_has_only_two_manufacturing_targets():
    adapter = make_adapter()
    table = {row["visual_key"]: row for row in adapter._layer_support_table()}
    assert table["white"]["manufacturing_target"] == "TOP_SILKSCREEN"
    assert table["gold"]["manufacturing_target"] == "TOP_COPPER"
    assert table["red_purple"]["manufacturing_target"] == "TOP_COPPER"
    assert table["black_purple"]["supported"] is False
    targets = {row["manufacturing_target"] for row in table.values() if row["manufacturing_target"]}
    assert targets == {"TOP_SILKSCREEN", "TOP_COPPER"}


def test_hole_ring_is_not_emitted_as_copper_task(tmp_path: Path):
    """带孔的铜层：孔洞不能被当成实心铜（否则会短路），且必须出现在 warnings 里。"""
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="10" height="10"/>')
    write_svg(tmp_path / "copper.svg", '<path fill-rule="evenodd" d="M 10 10 H 40 V 40 H 10 Z M 20 20 H 30 V 30 H 20 Z"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="45" y="45" width="5" height="5"/>')
    adapter = make_adapter(tmp_path)
    plan = adapter.build_plan(make_manifest(tmp_path))
    copper = [t for t in plan["tasks"] if t["action"] == "pcb.fill.create"]
    assert len(copper) == 2  # 外环 + 另一块小方，孔洞不算
    assert any("孔洞" in w for w in plan["warnings"])


# --------------------------------------------------------------------------
# 8. dry_run
# --------------------------------------------------------------------------

def _dry_run_payload(bbox: list[float], *, contours: int = 2, min_feature: float = 9.8) -> str:
    minx, miny, maxx, maxy = bbox
    return json.dumps(
        {
            "bbox": {"minX": minx, "minY": miny, "maxX": maxx, "maxY": maxy},
            "contours": contours,
            "dryRun": True,
            "height": maxy - miny,
            "layer": 3,
            "minFeature": min_feature,
            "mirror": False,
            "rotation": 0,
            "vertices": 10,
            "width": maxx - minx,
            "x": minx,
            "y": maxy,
        }
    )


def test_dry_run_silk_calls_cli_with_dry_run_flag_and_compares_bbox(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="54" height="86"/>')
    expected_bbox = [0.0, 0.0, 2125.984, 3385.827]
    adapter = make_adapter(
        tmp_path,
        responses={"silk-import-svg": (0, _dry_run_payload(expected_bbox), "")},
    )
    plan = adapter.build_plan(
        {"_base_dir": str(tmp_path), "board": {"width_mm": 54, "height_mm": 86},
         "layers": [{"name": "white_silkscreen", "svg": "silk.svg"}]}
    )
    report = adapter.dry_run(plan)
    assert report["ok"] is True
    assert "--dry-run" in adapter.invoked[-1]
    item = report["tasks"][0]
    assert item["ok"] is True
    assert item["dry_run_available"] is True
    assert item["observed_bbox_mil"] == pytest.approx(expected_bbox, abs=1e-3)
    assert item["contours"] == 2


def test_dry_run_silk_flags_bbox_mismatch(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="54" height="86"/>')
    adapter = make_adapter(
        tmp_path,
        responses={"silk-import-svg": (0, _dry_run_payload([0, 0, 1, 1]), "")},
    )
    plan = adapter.build_plan(
        {"_base_dir": str(tmp_path), "board": {"width_mm": 54, "height_mm": 86},
         "layers": [{"name": "white_silkscreen", "svg": "silk.svg"}]}
    )
    report = adapter.dry_run(plan)
    assert report["ok"] is False
    assert report["tasks"][0]["ok"] is False
    assert report["tasks"][0]["bbox_diff_mil"] is not None


def test_dry_run_silk_surfaces_dfm_warning(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="54" height="86"/>')
    payload = json.loads(_dry_run_payload([0, 0, 2125.984, 3385.827], min_feature=3.94))
    payload["dfmWarning"] = "min-feature 3.94 mil < 9.84 mil (JLCPCB silk minimum) — thin features may be clipped in fab"
    adapter = make_adapter(tmp_path, responses={"silk-import-svg": (0, json.dumps(payload), "")})
    plan = adapter.build_plan(
        {"_base_dir": str(tmp_path), "board": {"width_mm": 54, "height_mm": 86},
         "layers": [{"name": "white_silkscreen", "svg": "silk.svg"}]}
    )
    report = adapter.dry_run(plan)
    assert any("min-feature" in w for w in report["warnings"])


def test_dry_run_copper_is_local_only_and_marked_unavailable(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="10" height="10"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="5" y="5" width="10" height="10"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="10" height="10"/>')
    adapter = make_adapter(tmp_path)
    plan = adapter.build_plan(make_manifest(tmp_path))
    before = len(adapter.invoked)
    report = adapter.dry_run(plan)
    copper = [t for t in report["tasks"] if t["action"] == "pcb.fill.create"]
    assert copper and all(t["dry_run_available"] is False for t in copper)
    assert all("没有 dry-run" in t["reason"] for t in copper)
    # 铜层 dry-run 不应产生任何 CLI 调用（丝印那条才算）
    called = adapter.invoked[before:]
    assert all("fill" not in " ".join(c) for c in called)


def test_dry_run_copper_adds_force_large_for_big_polygon(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="10" height="10"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="0" y="0" width="54" height="86"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="1" height="1"/>')
    adapter = make_adapter(tmp_path)
    plan = adapter.build_plan(make_manifest(tmp_path))
    report = adapter.dry_run(plan)
    big = [t for t in report["tasks"] if t["action"] == "pcb.fill.create" and t.get("force_large")]
    assert big
    assert any("--force-large" in t["argv"] for t in plan["tasks"] if t["action"] == "pcb.fill.create")


def test_dry_run_copper_flags_argv_too_long():
    """--points 全写在命令行里，Windows 上限 32767 字符；超了必须先拦住。"""
    n = 4000
    points = [[float(i), float(i % 7)] for i in range(n)]
    task = {
        "task_id": "T99",
        "action": "pcb.fill.create",
        "argv": ["pcb", "fill", "create", "--points", json.dumps(points, separators=(",", ":")), "--layer", "1"],
        "points_mil": points,
        "needs": [],
    }
    adapter = make_adapter()
    plan = {"board": {"width_mil": 100000.0, "height_mil": 100000.0, "frame_mil": [-1e6, -1e6, 1e6, 1e6]}}
    report = adapter._dry_run_copper(task, plan, [])
    assert report["ok"] is False
    assert any("命令行长度" in p for p in report["problems"])


def test_execute_refuses_over_long_argv_without_calling_cli(tmp_path: Path):
    adapter = make_adapter(tmp_path)
    plan = _plan_with_three_tasks()
    plan["tasks"][0]["argv"] = ["pcb", "silk-import-svg", "--file", "x" * 40_000]
    report = adapter.execute(plan)
    assert report["stopped_at"] == "T01"
    assert plan["tasks"][0]["error"]["code"] == "ARGV_TOO_LONG"
    assert adapter.invoked == []
    assert report["plan_tasks"][1]["status"] == "skipped_after_failure"


def test_dry_run_reports_unsupported_passthrough(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="10" height="10"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="5" y="5" width="10" height="10"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="10" height="10"/>')
    adapter = make_adapter(tmp_path)
    plan = adapter.build_plan(make_manifest(tmp_path))
    report = adapter.dry_run(plan)
    assert [u["layer"] for u in report["unsupported"]] == ["dark_purple_negative"]


def test_build_plan_writes_batch_plan_file(tmp_path: Path):
    """契约要求产出 batch_plan.json；dry-run 后还要把证据回写进去。"""
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="54" height="86"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="5" y="5" width="10" height="10"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="10" height="10"/>')
    adapter = make_adapter(
        tmp_path,
        responses={"silk-import-svg": (0, _dry_run_payload([0.0, 0.0, 2125.984, 3385.827]), "")},
    )
    plan = adapter.build_plan(make_manifest(tmp_path))
    path = tmp_path / "batch_plan.json"
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["plan_version"] == "1.0"
    adapter.dry_run(plan)
    saved = json.loads(path.read_text(encoding="utf-8"))
    silk = [t for t in saved["tasks"] if t["action"] == "pcb.silk.import_svg"][0]
    assert silk["dry_run"]["ok"] is True
    assert silk["dry_run"]["contours"] == 2


def test_build_plan_records_origin_source(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="10" height="10"/>')
    adapter = make_adapter(tmp_path)
    plan = adapter.build_plan(
        {"_base_dir": str(tmp_path), "board": {"width_mm": 54, "height_mm": 86},
         "layers": [{"name": "white_silkscreen", "svg": "silk.svg"}]}
    )
    assert plan["board"]["origin_confirmed"] is False
    assert plan["board"]["origin_source"] == "assumed_board_origin_bottom_left"
    confirmed = adapter.build_plan(
        {"_base_dir": str(tmp_path), "board": {"width_mm": 54, "height_mm": 86},
         "layers": [{"name": "white_silkscreen", "svg": "silk.svg"}]},
        frame={"ok": True, "frame_mil": [100.0, -4000.0, 2225.984, -614.173]},
    )
    assert confirmed["board"]["origin_confirmed"] is True
    assert confirmed["board"]["origin_mil"] == pytest.approx([100.0, -614.173])



def _plan_with_three_tasks() -> dict:
    return {
        "target": {"project": "P", "document": "D"},
        "board": {"width_mm": 54, "height_mm": 86, "width_mil": 2125.98, "height_mil": 3385.83},
        "tasks": [
            {
                "task_id": "T01", "layer": "white_silkscreen",
                "manufacturing_target": "TOP_SILKSCREEN",
                "action": "pcb.silk.import_svg",
                "argv": ["pcb", "silk-import-svg", "--file", "a.svg", "--layer", "3"],
                "expected": {"bbox_mil": [0, 0, 2125.984, 3385.827]},
                "dry_run": {"ok": True}, "status": "planned",
            },
            {
                "task_id": "T02", "layer": "top_copper",
                "manufacturing_target": "TOP_COPPER",
                "action": "pcb.fill.create",
                "argv": ["pcb", "fill", "create", "--points", "[[0,0],[10,0],[10,10]]", "--layer", "1"],
                "points_mil": [[0, 0], [10, 0], [10, 10]],
                "expected": {"bbox_mil": [0, 0, 10, 10]},
                "dry_run": {"ok": True}, "status": "planned",
            },
            {
                "task_id": "T03", "layer": "top_copper",
                "manufacturing_target": "TOP_COPPER",
                "action": "pcb.fill.create",
                "argv": ["pcb", "fill", "create", "--points", "[[20,20],[30,20],[30,30]]", "--layer", "1"],
                "points_mil": [[20, 20], [30, 20], [30, 30]],
                "expected": {"bbox_mil": [20, 20, 30, 30]},
                "dry_run": {"ok": True}, "status": "planned",
            },
        ],
        "unsupported": [{"layer": "dark_purple_negative", "reason": "负空间不落层", "action": None}],
    }


def test_execute_stops_after_first_failure(tmp_path: Path):
    adapter = make_adapter(
        tmp_path,
        responses={
            "silk-import-svg": (0, json.dumps({"primitiveId": "img-1", "bbox": [0, 0, 2125.984, 3385.827]}), ""),
            "fill create": (1, "", '{"ok": false, "error": {"code": "IFACE", "message": "boom"}}'),
        },
    )
    plan = _plan_with_three_tasks()
    report = adapter.execute(plan)
    assert report["ok"] is False
    assert report["stopped_at"] == "T02"
    statuses = {t["task_id"]: t["status"] for t in report["plan_tasks"]}
    assert statuses["T01"] == "done"
    assert statuses["T02"] == "failed"
    # 关键：第三个别再执行（方案 §18.3）
    assert statuses["T03"] == "skipped_after_failure"
    assert report["tasks"][0]["result"]["primitive_id"] == "img-1"
    # 只有两次真实调用，没有重试
    writes = [c for c in adapter.invoked if "fill create" in " ".join(c) or "silk-import-svg" in " ".join(c)]
    assert len(writes) == 2


def test_execute_does_not_retry_on_timeout(tmp_path: Path):
    def boom(self, argv, timeout):  # noqa: ANN001
        self.invoked.append(list(argv))
        return CliResult(ok=False, code=-1, stdout="", stderr="调用超时（120s）",
                         json=None, argv=argv, elapsed_s=120.0)

    adapter = make_adapter(tmp_path)
    adapter._execute = boom.__get__(adapter, type(adapter))  # type: ignore[method-assign]
    plan = _plan_with_three_tasks()
    report = adapter.execute(plan)
    assert report["stopped_at"] == "T01"
    assert len(adapter.invoked) == 1


def test_execute_requires_passing_dry_run_when_configured(tmp_path: Path):
    adapter = make_adapter(tmp_path)
    adapter.config.eda.dry_run_required = True
    plan = _plan_with_three_tasks()
    plan["tasks"][1]["dry_run"] = {"ok": None}
    with pytest.raises(EdaError, match="dry_run_required"):
        adapter.execute(plan)


def test_execute_refuses_forbidden_action_before_any_write(tmp_path: Path):
    adapter = make_adapter(tmp_path)
    plan = _plan_with_three_tasks()
    plan["tasks"][0]["action"] = "board.new"
    plan["tasks"][0]["argv"] = ["board", "new", "--project", "x"]
    with pytest.raises(EdaError, match="拒绝执行"):
        adapter.execute(plan)
    assert adapter.invoked == []


def test_execute_writes_execution_log(tmp_path: Path):
    adapter = make_adapter(
        tmp_path,
        responses={
            "silk-import-svg": (0, json.dumps({"primitiveId": "img-1", "bbox": [0, 0, 2125.984, 3385.827]}), ""),
            "fill create": (0, json.dumps({"primitiveId": "fill-1", "bbox": [0, 0, 10, 10]}), ""),
        },
    )
    report = adapter.execute(_plan_with_three_tasks())
    assert report["ok"] is True
    log = json.loads((tmp_path / "execution_log.json").read_text(encoding="utf-8"))
    assert log["ok"] is True
    assert len(log["plan_tasks"]) == 3
    assert log["cli_calls"], "execution_log 必须能从 CLI 调用记录重建"
    assert all("argv" in call for call in log["cli_calls"])
    # 每个调用都要有 argv / returncode / elapsed_s
    assert all({"argv", "code", "elapsed_s"} <= set(call) for call in log["cli_calls"])


def test_execute_records_unsupported_and_manual_actions(tmp_path: Path):
    adapter = make_adapter(
        tmp_path,
        responses={
            "silk-import-svg": (0, json.dumps({"primitiveId": "img-1", "bbox": [0, 0, 1, 1]}), ""),
            "fill create": (0, json.dumps({"primitiveId": "fill-1", "bbox": [0, 0, 10, 10]}), ""),
        },
    )
    report = adapter.execute(_plan_with_three_tasks())
    assert [u["layer"] for u in report["unsupported"]] == ["dark_purple_negative"]
    assert any(item["item"] == "solder_mask_aperture" for item in report["manual_actions"])


# --------------------------------------------------------------------------
# 10. preflight
# --------------------------------------------------------------------------

def test_preflight_blocks_without_connector(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="54" height="86"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="5" y="5" width="10" height="10"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="10" height="10"/>')
    adapter = make_adapter(
        tmp_path,
        responses={
            "health": (0, HEALTH_CONNECTOR_MISSING, ""),
            "outline-get": (1, json.dumps({"ok": False, "error": {
                "code": "NO_CONNECTOR", "message": "no EasyEDA connector is available"}}), ""),
        },
    )
    report = adapter.preflight(make_manifest(tmp_path))
    assert report["ok"] is False
    assert "窗口" in report["blocked_reason"]
    assert report["origin_confirmed"] is False
    assert (tmp_path / "preflight.json").exists()
    payload = json.loads((tmp_path / "preflight.json").read_text(encoding="utf-8"))
    assert payload["units"]["mil_per_mm"] == pytest.approx(MIL_PER_MM)
    assert payload["origin_confirmed"] is False
    assert any(c["name"] == "connector" and c["ok"] is False for c in payload["checks"])


def test_preflight_detects_board_size_mismatch(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="54" height="86"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="5" y="5" width="10" height="10"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="10" height="10"/>')
    adapter = make_adapter(tmp_path, responses={"health": (0, HEALTH_OK, "")})
    manifest = make_manifest(tmp_path)
    manifest["board"] = {"width_mm": 60, "height_mm": 90}
    report = adapter.preflight(manifest)
    assert any("board_size" in error for error in report["errors"])


def test_preflight_flags_shape_outside_board(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="50" y="80" width="10" height="10"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="5" y="5" width="10" height="10"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="10" height="10"/>')
    adapter = make_adapter(tmp_path, responses={"health": (0, HEALTH_OK, "")})
    report = adapter.preflight(make_manifest(tmp_path))
    assert any("svg_inside_board" in error for error in report["errors"])
    assert any("超出板框" in w for w in report["warnings"])


def test_preflight_uses_real_frame_when_available(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="54" height="86"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="5" y="5" width="10" height="10"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="10" height="10"/>')
    adapter = make_adapter(
        tmp_path,
        responses={
            "health": (0, HEALTH_OK, ""),
            "outline-get": (
                0,
                json.dumps(
                    {
                        "bbox": {"minX": 1000.0, "minY": -4000.0, "maxX": 3125.984, "maxY": -614.173},
                        "ok": True,
                    }
                ),
                "",
            ),
        },
    )
    report = adapter.preflight(make_manifest(tmp_path))
    assert report["origin_confirmed"] is True
    assert report["board_frame"]["frame_mil"] == pytest.approx([1000.0, -4000.0, 3125.984, -614.173])
    # 落点应被平移 +1000（x）
    silk = [t for t in report["tasks"] if t["action"] == "pcb.silk.import_svg"][0]
    assert silk["placement"]["x_mil"] == pytest.approx(1000.0, abs=1e-6)
    assert silk["placement"]["y_mil"] == pytest.approx(-614.173, abs=1e-6)


def test_preflight_marks_manual_solder_mask_action(tmp_path: Path):
    write_svg(tmp_path / "silk.svg", '<rect x="0" y="0" width="54" height="86"/>')
    write_svg(tmp_path / "copper.svg", '<rect x="5" y="5" width="10" height="10"/>')
    write_svg(tmp_path / "copper2.svg", '<rect x="40" y="40" width="10" height="10"/>')
    adapter = make_adapter(tmp_path, responses={"health": (0, HEALTH_CONNECTOR_MISSING, "")})
    report = adapter.preflight(make_manifest(tmp_path))
    items = {item["item"]: item for item in report["manual_actions"]}
    assert "solder_mask_aperture" in items
    assert "gold_exposed_copper" in items["solder_mask_aperture"]["layers"]


# --------------------------------------------------------------------------
# 11. readback / verify 的诚实性
# --------------------------------------------------------------------------

def test_readback_marks_silk_artwork_unreadable(tmp_path: Path):
    adapter = make_adapter(
        tmp_path,
        responses={
            "pcb.silk.list": (0, json.dumps({"texts": [], "count": 0}), ""),
            "pcb.image.list": (0, json.dumps({"images": [], "count": 0}), ""),
            "pcb.fill.list": (0, json.dumps({"fills": [], "count": 0}), ""),
        },
    )
    report = adapter.readback()
    assert report["silk_artwork_readable"] is False
    assert any("pcb.silk.list 只返回文字" in note for note in report["notes"])
    assert "silk_list" in report["readable"]


def test_verify_reports_silk_as_unverified_not_verified(tmp_path: Path):
    adapter = make_adapter(
        tmp_path,
        responses={
            "pcb.silk.list": (0, json.dumps({"texts": []}), ""),
            "pcb.fill.list": (0, json.dumps({"fills": [
                {"primitiveId": "f1", "layer": 1, "bbox": {"minX": 0, "minY": 0, "maxX": 10, "maxY": 10}}
            ]}), ""),
        },
    )
    plan = _plan_with_three_tasks()
    plan["tasks"][0]["result"] = {"primitive_id": "img-1", "bbox": [0, 0, 2125.984, 3385.827]}
    readback = adapter.readback()
    report = adapter.verify(plan, readback)
    silk_unverified = [u for u in report["unverified"] if u["task_id"] == "T01"]
    assert silk_unverified, "丝印图形必须出现在 unverified 里，不能宣称已回读"
    assert any("pcb.silk.list 只列文字" in u["reason"] for u in silk_unverified)
    assert report["readback_summary"]["silk_artwork_readable"] is False
    assert (tmp_path / "verification.json").exists()


def test_verify_marks_missing_fill_as_failed(tmp_path: Path):
    adapter = make_adapter(tmp_path, responses={"pcb.fill.list": (0, json.dumps({"fills": []}), "")})
    plan = _plan_with_three_tasks()
    plan["tasks"][0]["result"] = {"primitive_id": "img-1", "bbox": [0, 0, 1, 1]}
    report = adapter.verify(plan, adapter.readback())
    assert any(item["task_id"] == "T02" for item in report["failed"])
    assert report["ok"] is False


# --------------------------------------------------------------------------
# 12. save / reload 的调用形态
# --------------------------------------------------------------------------

def test_save_and_reload_call_expected_subcommands(tmp_path: Path):
    adapter = make_adapter(tmp_path, responses={"pcb save": (0, '{"saved": true}', ""),
                                                "doc reload": (0, '{"ok": true}', "")})
    assert adapter.save()["ok"] is True
    assert adapter.reload()["ok"] is True
    assert adapter.invoked[0][-2:] == ["pcb", "save"]
    assert adapter.invoked[1][-2:] == ["doc", "reload"]


def test_reload_targets_pinned_document(tmp_path: Path):
    adapter = make_adapter(tmp_path, responses={"doc reload": (0, "{}", "")}, document="PCB-ART")
    adapter.reload()
    argv = adapter.invoked[-1]
    assert argv[:2] == [BIN, "--doc"]
    assert "PCB-ART" in argv
    assert argv[-1] == "PCB-ART"


def test_accessor_layer_defaults_to_config_project(tmp_path: Path):
    cfg = Config()
    cfg.eda.project = "FROM-CONFIG"
    adapter = StubAdapter(cfg, NullLogger(), bin_path=BIN)
    assert adapter.build_argv(["pcb", "docs"])[1:3] == ["--project", "FROM-CONFIG"]


def test_default_bin_path_is_resolved():
    adapter = EDAAdapter(Config(), NullLogger())
    assert adapter.bin_path
    assert adapter.bin_path == DEFAULT_EASYEDA_BIN or "easyeda" in adapter.bin_path
