"""把项目的分层 SVG 一次画进 EasyEDA Pro（`pcb-art to-eda` 的实现）。

和 `scripts/svg_to_eda.py` 的关系
----------------------------------
那个脚本一次画一层，是这条通道最早的验证工具，留着当单层调试入口。
本模块把"整个项目一次画完"固化下来：三次（现在是四次）调用合成一条命令，
并且把**阻焊开窗**纳入流程——这是 `scripts/svg_to_eda.py` 从来没有做过的，
也正是金色能不能真的"露铜"的关键。

落层规则
--------
    white_silkscreen     → 层 3（顶层丝印）
    purple_top_art       → 层 1（顶层铜，阻焊盖住 → 显阻焊色）
    gold_exposed_copper  → 层 1（铜） + 层 5（阻焊开窗 → 露铜/沉金）
    板框 54×86mm          → 层 11

**层 5 是"开窗"不是"阻焊"**：EasyEDA 的阻焊层按 Gerber 的负片语义画，
画上去的形状 = 那里不要盖阻焊。所以金色区在层 1 和层 5 上要成对出现。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .eda_bridge import (
    LAYER_BOARD_OUTLINE,
    BridgeError,
    EdaBridge,
)
from .project import Project
from .svg_layers import LAYER_TARGETS, LayerGeometry, load_layer_svg, polygons_json

__all__ = ["ToEdaOptions", "ToEdaReport", "to_eda", "gerber_report"]

#: 一次 `/execute` 里塞多少个填充。太大单条 JS 字符串过长会超时。
BATCH = 8


@dataclass
class ToEdaOptions:
    #: 画之前先清空目标层（默认开：这是构建命令，要可重复执行）
    clear: bool = True
    #: 小于这个面积的子路径丢弃（mm²）
    min_area_mm2: float = 0.02
    #: 每层只画前 N 个（调试）
    limit: int = 0
    #: 阻焊开窗相对铜的**单边外扩**（mm）。0 = 完全贴合铜。
    mask_expand_mm: float = 0.0
    #: 铜层整体向内缩（mm），让铜离板框远一点。
    #:
    #: 为什么要这个：DRC 规则（JLCPCB 两层板能力）要求「板框到铜」>= 0.3mm，
    #: 而这张图是**满幅出血**设计，边框直接画到板边，于是 DRC 报 11 条
    #: ``Board Outline to Fill Region``（最小间距 0mm）。这不是 bug，是设计取舍：
    #: 内缩 0.3mm 会沿板边留一圈 0.3mm 的底色，换来 DRC 通过。
    #: 默认 0 = 保持原设计；要过 DRC 就传 0.3。
    copper_inset_mm: float = 0.0
    #: V1.1 §3.4：目标板非空时是否强制写入。**不能**替代身份核验。
    force_nonempty: bool = False
    #: 是否允许在已登记的非空板上写（登记时已确认过的例外）
    allow_nonempty: bool = False
    #: 跳过"非空板"检查（仅当项目登记时已授权）
    skip_empty_check: bool = False
    #: 画完导一次 Gerber 看体积变化
    verify_gerber: bool = True
    #: 把 Gerber zip 落盘到这个地方（None = 只报体积，不回传字节）
    gerber_out: Path | None = None
    #: 进度回调
    on_progress: Any = None


@dataclass
class ToEdaReport:
    ok: bool = False
    port: int = 0
    board_mm: tuple[float, float] = (0.0, 0.0)
    cleared: dict = field(default_factory=dict)
    layers: list[dict] = field(default_factory=list)
    fills_after: dict = field(default_factory=dict)
    bbox: dict | None = None
    gerber: dict | None = None
    warnings: list[str] = field(default_factory=list)
    elapsed_s: float = 0.0
    #: V1.1：目标身份与空板检查（Gate B 用）
    identity_checks: list[dict] = field(default_factory=list)
    target: dict = field(default_factory=dict)
    #: V1.1：清理审计（前后回读）
    cleanup: dict = field(default_factory=dict)
    #: V1.1：写后逐层计数回读
    readback: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "port": self.port,
            "board_mm": list(self.board_mm),
            "target": self.target,
            "identity_checks": self.identity_checks,
            "cleanup": self.cleanup,
            "cleared": self.cleared,
            "layers": self.layers,
            "fills_after": self.fills_after,
            "readback": self.readback,
            "bbox": self.bbox,
            "gerber": self.gerber,
            "warnings": self.warnings,
            "elapsed_s": round(self.elapsed_s, 1),
        }


def _draw_batch(bridge: EdaBridge, layer_id: int, arrays: list[list]) -> tuple[int, int]:
    """把一批多边形画到某层，返回 (成功, 失败)。"""
    code = (
        f"const polys = {polygons_json(arrays)};\n"
        "let made = 0, failed = 0, firstErr = null;\n"
        "for (const src of polys) {\n"
        "  try {\n"
        "    const p = eda.pcb_MathPolygon.createPolygon(src);\n"
        "    if (!p) { failed++; if(!firstErr) firstErr = 'createPolygon null'; continue; }\n"
        f"    const f = await eda.pcb_PrimitiveFill.create({layer_id}, p, '');\n"
        "    if (f) made++; else { failed++; if(!firstErr) firstErr = 'fill null'; }\n"
        "  } catch (e) { failed++; if (!firstErr) firstErr = String(e); }\n"
        "}\n"
        "return JSON.stringify({made, failed, firstErr});"
    )
    d = json.loads(bridge.exec_async(code, timeout=180))
    if d.get("failed") and d.get("made") == 0:
        raise BridgeError(f"层 {layer_id} 整批失败：{d.get('firstErr')}")
    return int(d.get("made", 0)), int(d.get("failed", 0))


def _draw_layer(
    bridge: EdaBridge,
    geom: LayerGeometry,
    layer_id: int,
    opts: ToEdaOptions,
    report: ToEdaReport,
    arrays: list[list] | None = None,
) -> dict:
    if arrays is None:
        arrays = geom.source_arrays(
            grow_mm=opts.mask_expand_mm if layer_id in (5, 6) else 0.0
        )
    ok = fail = 0
    t0 = time.time()
    for start in range(0, len(arrays), BATCH):
        chunk = arrays[start:start + BATCH]
        made, failed = _draw_batch(bridge, layer_id, chunk)
        ok += made
        fail += failed
        if opts.on_progress:
            opts.on_progress(geom.name, min(start + BATCH, len(arrays)), len(arrays), made, failed)
    dt = time.time() - t0
    entry = {
        "source": geom.name,
        "layer_id": layer_id,
        "subpaths": len(arrays),
        "dropped": geom.dropped,
        "drawn": ok,
        "failed": fail,
        "elapsed_s": round(dt, 1),
        "expand_mm": opts.mask_expand_mm if layer_id in (5, 6) else 0.0,
        "inset_mm": opts.copper_inset_mm if layer_id in (1, 2) else 0.0,
    }
    if fail:
        report.warnings.append(f"{geom.name} → 层 {layer_id}: {fail} 个填充失败")
    return entry


def _clear_layers(bridge: EdaBridge, layers: list[int]) -> dict:
    return bridge.clear_all(tuple(layers))


def _export_gerber(bridge: EdaBridge, opts: ToEdaOptions) -> dict:
    """导一份 Gerber。默认只回 name/size（不回传字节，避免几百 KB 的 base64）。"""
    want_bytes = opts.gerber_out is not None
    tail = (
        "const buf = new Uint8Array(await f.arrayBuffer());\n"
        "let s = ''; const CH = 8192;\n"
        "for (let i = 0; i < buf.length; i += CH) s += String.fromCharCode.apply(null, buf.subarray(i, i + CH));\n"
        "return JSON.stringify({ok:true, name: f.name, size: f.size, type: f.type, b64: btoa(s)});"
        if want_bytes
        else "return JSON.stringify({ok:true, name: f.name, size: f.size, type: f.type});"
    )
    code = (
        "const f = await eda.pcb_ManufactureData.getGerberFile(\n"
        "  'pcb_art', true, 0, { integerNumber: 3, decimalNumber: 5 },\n"
        "  { metallicDrillingInformation: false, nonMetallicDrillingInformation: false,\n"
        "    drillTable: false, flyingProbeTestingFile: false },\n"
        "  undefined, undefined);\n"
        "if (!f) return JSON.stringify({ok:false, why:'getGerberFile 返回 undefined'});\n" + tail
    )
    raw = bridge.exec_async(code, timeout=300)
    d = json.loads(raw) if isinstance(raw, str) else raw
    if opts.gerber_out is not None and d.get("b64"):
        import base64

        opts.gerber_out.parent.mkdir(parents=True, exist_ok=True)
        opts.gerber_out.write_bytes(base64.b64decode(d["b64"]))
        d["saved_to"] = str(opts.gerber_out)
        d.pop("b64", None)
    return d


def to_eda(
    bridge: EdaBridge,
    project: Project,
    opts: ToEdaOptions | None = None,
) -> ToEdaReport:
    """把整个项目的层画到当前打开的 PCB 上。调用方负责闸门与审批检查。"""
    opts = opts or ToEdaOptions()
    report = ToEdaReport()
    t0 = time.time()

    config = project.config
    board_w = float(config.board.width_mm)
    board_h = float(config.board.height_mm)
    report.board_mm = (board_w, board_h)
    report.port = bridge.port

    info = bridge.check()
    if not info.eda_connected:
        raise BridgeError("EasyEDA 没连上：先在软件里点「API Gateway → 重新连接」")

    # 0) V1.1 安全闸门：目标身份 + 空板检查。**必须在任何写操作之前**。
    #    `--yes` 不能绕过这里；`--force-into-nonempty` 只能放宽"空板"这一条。
    from .eda_preflight import inspect_board, verify_target

    inspection = inspect_board(bridge)
    if not opts.skip_empty_check:
        report.identity_checks = verify_target(
            project, inspection,
            require_empty=not opts.skip_empty_check,
            force_nonempty=opts.force_nonempty,
            allowed_nonempty=opts.allow_nonempty,
        )
    report.target = inspection.as_dict()

    # 1) 读所有层
    geoms: list[LayerGeometry] = []
    for name in LAYER_TARGETS:
        svg = project.paths.layer_svg(name)
        if not svg.exists():
            report.warnings.append(f"缺 {svg.name}，跳过")
            continue
        geoms.append(load_layer_svg(
            svg, name=name, min_area_mm2=opts.min_area_mm2, limit=opts.limit
        ))

    target_layers = sorted({lid for g in geoms for lid in LAYER_TARGETS[g.name]})
    all_layers = sorted(set(target_layers) | {LAYER_BOARD_OUTLINE})

    # 2) 清空目标层（可重复执行的前提）
    #    V1.1 §8.2.1：不信 API 返回值，清理前后都回读；残留即失败，禁止继续画。
    if opts.clear:
        from .eda_idempotency import cleanup_verified

        audit = cleanup_verified(bridge, all_layers)
        report.cleanup = audit.as_dict()
        report.cleared = {"polylines": audit.reported.get("polylines", 0),
                          "fills": audit.reported.get("fills", 0)}

    # 3) 板框
    outline_id = bridge.board_outline(board_w, board_h)
    report.layers.append({
        "source": "board_outline",
        "layer_id": LAYER_BOARD_OUTLINE,
        "subpaths": 1,
        "dropped": 0,
        "drawn": 1 if outline_id else 0,
        "failed": 0 if outline_id else 1,
        "elapsed_s": 0.0,
        "expand_mm": 0.0,
    })

    # 4) 每层落到它的目标层
    #    铜层先按 copper_inset 内缩；同一份几何再拿去开阻焊窗，保证「铜∩开窗」
    #    仍然完全重合——铜缩了开窗不缩，就会出现开窗底下是基板的情况。
    for geom in geoms:
        is_copper = any(lid in (1, 2) for lid in LAYER_TARGETS[geom.name])
        inset = opts.copper_inset_mm if is_copper else 0.0
        copper_arrays = geom.source_arrays(shrink_mm=inset)
        for layer_id in LAYER_TARGETS[geom.name]:
            if layer_id in (5, 6):
                arrays = geom.source_arrays(shrink_mm=inset, grow_mm=opts.mask_expand_mm)
            else:
                arrays = copper_arrays
            report.layers.append(
                _draw_layer(bridge, geom, layer_id, opts, report, arrays=arrays)
            )

    # 5) 回读
    fills_after = {}
    for lid in all_layers:
        try:
            fills_after[str(lid)] = bridge.fill_count(lid) if lid != LAYER_BOARD_OUTLINE else bridge.polyline_count(lid)
        except BridgeError as exc:  # noqa: BLE001
            report.warnings.append(f"回读层 {lid} 失败：{exc}")
    report.fills_after = fills_after
    report.bbox = bridge.board_bbox()

    # 5.5) V1.1 §8.4：写后逐层计数回读，期望值 = 本批次实际画上的数量
    from .eda_idempotency import verify_expected_counts

    expected_fills: dict[int, int] = {}
    for entry in report.layers:
        lid = int(entry["layer_id"])
        if lid == LAYER_BOARD_OUTLINE:
            continue
        expected_fills[lid] = expected_fills.get(lid, 0) + int(entry["drawn"])
    if expected_fills:
        try:
            report.readback = verify_expected_counts(bridge, expected_fills, kind="fills")
        except BridgeError as exc:  # noqa: BLE001
            report.warnings.append(f"写后回读失败：{exc}")
            report.readback = {"ok": False, "error": str(exc)}
        if report.readback and not report.readback.get("ok"):
            report.warnings.append(f"写后回读数量不符：{report.readback.get('rows')}")

    # bbox 对不上就报警：板框单位搞错时这是唯一能看出来的地方
    if report.bbox:
        if abs(report.bbox["width"] - board_w) > 0.1 or abs(report.bbox["height"] - board_h) > 0.1:
            report.warnings.append(
                f"板框尺寸异常：读回 {report.bbox['width']:.3f}×{report.bbox['height']:.3f}mm，"
                f"期望 {board_w}×{board_h}mm（八成是 mm/mil 混了）"
            )
    else:
        report.warnings.append("读不到板框")

    # 6) 每个期望的目标层都要真的有东西
    for entry in report.layers:
        lid = entry["layer_id"]
        if entry["drawn"] == 0:
            report.warnings.append(f"层 {lid}（{entry['source']}）一个都没画上")

    # 7) Gerber
    if opts.verify_gerber:
        try:
            report.gerber = _export_gerber(bridge, opts)
            if not report.gerber.get("ok"):
                report.warnings.append(f"Gerber 导出失败：{report.gerber.get('why')}")
        except BridgeError as exc:  # noqa: BLE001
            report.warnings.append(f"Gerber 导出失败：{exc}")

    bad = any(
        ("失败" in w) or ("一个都没画上" in w) or ("不符" in w)
        for w in report.warnings
    )
    cleanup_ok = report.cleanup.get("ok", True) if report.cleanup else True
    readback_ok = report.readback.get("ok", True) if report.readback else True
    report.ok = (not bad) and cleanup_ok and readback_ok
    report.elapsed_s = time.time() - t0
    return report


def gerber_report(path: Path) -> dict:
    """看一眼已落盘的 Gerber zip：有什么层、各多大。"""
    import zipfile

    with zipfile.ZipFile(path) as zf:
        files = [{"name": i.filename, "size": i.file_size} for i in zf.infolist()]
    return {"path": str(path), "bytes": path.stat().st_size, "files": files}
