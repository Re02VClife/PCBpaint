"""数值化验收闸门 A–D（V1.1 §10）。

状态语义（不可混用）
------------------
* ``PASS``    —— 实测值达到阈值
* ``FAIL``    —— 实测值不达标
* ``UNKNOWN`` —— 测不出来 / 证据不足。**不得自动当成 PASS**
* ``WAIVED``  —— 有责任人、理由和书面豁免

任何一道闸门 FAIL 或 UNKNOWN，都不允许自动进入下一阶段。

关于"画面糊没糊"
----------------
闸门**不判断语义**。曾经想用"单一颜色不超过 90%"来抓"白衣服糊在浅背景里"，
但这个判据是错的：线稿白底天然就是 90% 白，会被误杀。

真正的判断属于**分析阶段**（看图的模型），结论落成提示词里的具体约束
（见 `prompts/analysis.json` 与提示词正文）。闸门只验收可数值化的东西：
覆盖率偏差、碎片数、几何、Gerber 坐标、可制造性。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

import numpy as np

__all__ = [
    "GateResult",
    "GateReport",
    "evaluate_gate_a",
    "evaluate_gate_b",
    "evaluate_gate_c",
    "evaluate_gate_d",
    "reference_coverage",
    "write_gate_report",
]

#: 视觉层名 → 调色板键（Gate A 用来对齐基准与实测）
VISUAL_TO_PALETTE = {
    "white_silkscreen": "white",
    "purple_top_art": "red_purple",
    "gold_exposed_copper": "gold",
    "dark_purple_negative": "black_purple",
}


@dataclass
class GateResult:
    name: str
    status: str = "UNKNOWN"
    rows: list[dict] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def add(self, item: str, status: str, detail: str, **extra) -> None:
        row = {"item": item, "status": status, "detail": detail}
        row.update(extra)
        self.rows.append(row)

    def finalize(self) -> str:
        statuses = [r["status"] for r in self.rows]
        if any(s == "FAIL" for s in statuses):
            self.status = "FAIL"
        elif not statuses or any(s == "UNKNOWN" for s in statuses):
            self.status = "UNKNOWN"
        elif any(s == "WAIVED" for s in statuses):
            self.status = "WAIVED"
        else:
            self.status = "PASS"
        return self.status

    def as_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.finalize()
        return d


@dataclass
class GateReport:
    project_id: str = ""
    gates: dict[str, GateResult] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        statuses = [g.finalize() for g in self.gates.values()]
        if not statuses:
            return "UNKNOWN"
        if "FAIL" in statuses:
            return "FAIL"
        if "UNKNOWN" in statuses:
            return "UNKNOWN"
        if "WAIVED" in statuses:
            return "WAIVED"
        return "PASS"

    def as_dict(self) -> dict:
        return {
            "project_id": self.project_id,
            "status": self.status,
            "gates": {k: v.as_dict() for k, v in self.gates.items()},
            "notes": self.notes,
        }


def _hex_rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def reference_coverage(project: Any, config: Any) -> dict[str, float]:
    """把最终批准图片量化成四色，得到**基准覆盖率**（百分比）。

    这就是"理想四色"：只做 Lab 量化，不做任何形态学处理。
    它只用来算"分层前后覆盖率偏差"，**不用来判断画面好坏**。
    """
    from .color_quantize import quantize_lab
    from .pipeline import fit_to_board, load_source_image

    src = load_source_image(project.paths.approved_image)
    fitted = fit_to_board(src, config.board.width_px, config.board.height_px, mode="cover")
    rgb = np.asarray(fitted, dtype=np.uint8)
    palette = {k: _hex_rgb(v) for k, v in config.palette.as_dict().items()}
    q = quantize_lab(
        rgb, palette,
        max_distance=config.quantize.max_distance,
        boundary_majority=config.quantize.boundary_majority,
        boundary_window=config.quantize.boundary_window,
    )
    total = float(rgb.shape[0] * rgb.shape[1])
    return {
        name: round(float((q.labels == i).sum()) / total * 100, 3)
        for i, name in enumerate(q.index_to_name)
    }


def evaluate_gate_a(project: Any, config: Any) -> GateResult:
    """Gate A：分层产出（覆盖率偏差 / 碎片 / 纹理策略）。"""
    gate = GateResult(name="Gate A · 分层产出")
    manifest = project.read_manifest()
    reference = reference_coverage(project, config)
    gate.metrics["reference_coverage_pct"] = reference
    threshold = float(config.gates.max_coverage_deviation_pp)

    actual: dict[str, float] = {}
    for layer in manifest.get("layers", []):
        name = layer.get("name")
        stats = layer.get("stats") or {}
        if name and "coverage" in stats:
            actual[name] = round(float(stats["coverage"]) * 100, 3)

    for layer_name, palette_key in VISUAL_TO_PALETTE.items():
        if layer_name not in actual:
            continue
        ref = reference.get(palette_key)
        act = actual[layer_name]
        if ref is None:
            gate.add(f"coverage:{layer_name}", "UNKNOWN", "基准里没有这个颜色")
            continue
        dev = abs(act - ref)
        gate.add(
            f"coverage:{layer_name}",
            "PASS" if dev <= threshold else "FAIL",
            f"实测 {act:.2f}% vs 基准 {ref:.2f}%，偏差 {dev:.2f}pp（阈值 {threshold}pp）",
            deviation_pp=round(dev, 3),
        )

    # 碎片只统计、不判定：exact 刻意保留原图每一个细节，碎片多是设计代价而非缺陷。
    # 超过提示线时状态仍是 PASS，只在说明里提示 —— 绝不能把"细节多"判成"不可做"。
    max_frag = int(config.validation.max_fragments)
    for layer in manifest.get("layers", []):
        stats = layer.get("stats") or {}
        frag = stats.get("fragments")
        if frag is None:
            continue
        over = int(frag) > max_frag
        gate.add(
            f"fragments:{layer['name']}",
            "PASS",
            f"{frag} 个连通块"
            + (
                f"，超过提示线 {max_frag}：仅提示，不影响闸门"
                if over
                else f"（提示线 {max_frag}）"
            ),
        )

    gate.add(
        "texture_policy",
        "PASS" if not getattr(config, "pipeline_tonal_screen", False) else "UNKNOWN",
        "tonal_screen 关闭（V1.1 §5.4：纹理只允许作用于大面积浅色块）"
        if not getattr(config, "pipeline_tonal_screen", False)
        else "tonal_screen 开启：需要提供实心保留比例与关键区保护报告，当前未实现区域限制",
    )
    gate.finalize()
    return gate


def evaluate_gate_b(write_report: dict, *, identity_checks: list[dict] | None = None) -> GateResult:
    """Gate B：EDA 写板（身份 / 空板 / 清理 / 数量 / BBox / 幂等）。"""
    gate = GateResult(name="Gate B · EDA 写板")

    for chk in identity_checks or []:
        gate.add(chk["check"], chk["status"], chk["detail"])

    cleanup = write_report.get("cleanup") or {}
    if cleanup:
        gate.add(
            "cleanup", "PASS" if cleanup.get("ok") else "FAIL",
            f"清理层 {cleanup.get('layers')}；删除 {cleanup.get('deleted')}",
        )
    else:
        gate.add("cleanup", "UNKNOWN", "没有清理审计记录")

    for entry in write_report.get("layers", []):
        want = int(entry.get("subpaths", 0))
        got = int(entry.get("drawn", 0))
        failed = int(entry.get("failed", 0))
        ok = failed == 0 and got == want
        gate.add(
            f"count:{entry.get('source')}→L{entry.get('layer_id')}",
            "PASS" if ok else "FAIL",
            f"期望 {want}，画上 {got}，失败 {failed}",
        )

    bbox = write_report.get("bbox")
    board = write_report.get("board_mm") or [0, 0]
    if bbox and board[0]:
        ok = (
            bbox["minX"] >= -0.01 and bbox["minY"] >= -0.01
            and bbox["maxX"] <= board[0] + 0.01 and bbox["maxY"] <= board[1] + 0.01
        )
        gate.add(
            "bbox_in_outline", "PASS" if ok else "FAIL",
            f"板框读回 {bbox['width']:.3f}×{bbox['height']:.3f}mm"
            f" @ ({bbox['minX']:.3f},{bbox['minY']:.3f})",
        )
    else:
        gate.add("bbox_in_outline", "UNKNOWN", "没有 bbox 回读")

    idem = write_report.get("idempotency")
    if idem:
        gate.add(
            "idempotency", "PASS" if idem.get("ok") else "FAIL",
            f"第一次 {idem.get('first')}；第二次 {idem.get('second')}"
            + ("（一致，不叠画）" if idem.get("ok") else "（不一致，疑似叠画）"),
        )
    else:
        gate.add("idempotency", "UNKNOWN", "没有幂等记录（同任务重复执行两次才能证明）")

    gate.finalize()
    return gate


def evaluate_gate_c(audit: dict) -> GateResult:
    """Gate C：Gerber 逐层数值审计。"""
    gate = GateResult(name="Gate C · Gerber")
    if not audit:
        gate.add("audit", "UNKNOWN", "没有 Gerber 审计结果")
        gate.finalize()
        return gate
    for chk in audit.get("checks", []):
        gate.add(chk["check"], chk["status"], chk["detail"])
    gate.metrics["units_per_mm"] = audit.get("units_per_mm")
    gate.metrics["outline"] = audit.get("outline")
    gate.finalize()
    return gate


def evaluate_gate_d(
    measurements: list[dict],
    *,
    edge_clearance_mm: float | None,
    config: Any,
) -> GateResult:
    """Gate D：可制造性（窄面积占比 / 板边间距 / 最小线宽间隙）。"""
    gate = GateResult(name="Gate D · 可制造性")
    mfg = config.manufacturing
    min_w = mfg.min_feature_mm

    gate.metrics["min_feature_mm"] = round(min_w, 4)
    gate.metrics["max_narrow_area_ratio"] = mfg.max_narrow_area_ratio

    if not measurements:
        gate.add("measurements", "UNKNOWN", "没有几何测量结果")
        gate.finalize()
        return gate

    for m in measurements:
        ratio = m.get("narrow_area_ratio")
        if ratio is None or not m.get("total_area_px"):
            gate.add(f"narrow_area:{m['layer']}", "UNKNOWN", "没有面积数据")
            continue
        gate.add(
            f"narrow_area:{m['layer']}",
            "PASS" if ratio <= mfg.max_narrow_area_ratio else "FAIL",
            f"窄于 {mfg.min_feature_mil:g}mil 的面积 {m['narrow_area_px']}px"
            f" / {m['total_area_px']}px = {ratio * 100:.3f}%"
            f"（阈值 {mfg.max_narrow_area_ratio * 100:g}%）",
            ratio=ratio,
            min_width_mm=m.get("min_width_mm"),
            min_gap_mm=m.get("min_gap_mm"),
        )

    if edge_clearance_mm is None:
        gate.add("copper_edge_clearance", "UNKNOWN", "算不出板边到铜的距离")
    elif edge_clearance_mm >= mfg.copper_edge_clearance_mm:
        gate.add(
            "copper_edge_clearance", "PASS",
            f"最近铜距板边 {edge_clearance_mm:.3f}mm（要求 ≥{mfg.copper_edge_clearance_mm}mm）",
        )
    else:
        strategy = mfg.edge_strategy
        waived = strategy == "manufacturing_waiver" and bool(mfg.waiver_note)
        gate.add(
            "copper_edge_clearance",
            "WAIVED" if waived else "FAIL",
            f"最近铜距板边 {edge_clearance_mm:.3f}mm"
            f"（要求 ≥{mfg.copper_edge_clearance_mm}mm）；"
            + (f"已书面豁免：{mfg.waiver_note}" if waived
               else f"边界策略 = {strategy}，尚未选择留边或豁免"),
        )

    gate.finalize()
    return gate


def write_gate_report(report: GateReport, project: Any) -> dict[str, Path]:
    """落盘：`eda/gates.json` + `reports/final_acceptance.md`。"""
    eda_dir = project.paths.eda
    reports_dir = Path(project.paths.root) / "reports"
    eda_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    json_path = eda_dir / "gates.json"
    json_path.write_text(
        json.dumps(report.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        f"# 验收报告 — {report.project_id}",
        "",
        f"**总状态：`{report.status}`**",
        "",
    ]
    for name, gate in report.gates.items():
        status = gate.finalize()
        lines.append(f"## {name} — `{status}`")
        lines.append("")
        lines.append("| 项目 | 状态 | 说明 |")
        lines.append("|---|---|---|")
        for row in gate.rows:
            detail = str(row["detail"]).replace("|", "\\|")
            lines.append(f"| {row['item']} | `{row['status']}` | {detail} |")
        lines.append("")
        if gate.metrics:
            lines.append("```json")
            lines.append(json.dumps(gate.metrics, ensure_ascii=False, indent=2))
            lines.append("```")
            lines.append("")
    if report.notes:
        lines.append("## 备注")
        for note in report.notes:
            lines.append(f"- {note}")

    md_path = reports_dir / "final_acceptance.md"
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return {"json": json_path, "markdown": md_path}
