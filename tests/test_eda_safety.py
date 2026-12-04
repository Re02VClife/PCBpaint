"""V1.1 P0 安全闸门与数值闸门的测试。

覆盖：
* 目标身份核验（未登记 / 工程不符 / 文档不符 / 非空板 / 强制放行）
* 清理审计（返回值不可信，以回读为准）
* 写后计数校验
* 可制造性测量（窄面积占比、板边间距）
* Gate 状态聚合（UNKNOWN 不得变成 PASS）
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from pcb_art.eda_idempotency import (
    CleanupAudit,
    IdempotencyError,
    verify_expected_counts,
)
from pcb_art.eda_preflight import (
    BoardInspection,
    TargetError,
    register_target,
    verify_target,
)
from pcb_art.gates import GateResult
from pcb_art.manufacturing import (
    measure_mask,
    min_edge_clearance_mm,
    narrow_area,
)

# ---------------------------------------------------------------- 假项目 / 假板


def fake_project(target: dict | None = None):
    state = SimpleNamespace(eda_target=dict(target or {}))
    saved: list[int] = []

    def save_state():
        saved.append(1)

    return SimpleNamespace(state=state, save_state=save_state, _saved=saved)


def inspection(**over) -> BoardInspection:
    base = dict(
        project_uuid="proj-1",
        project_name="测试",
        doc_uuid="doc-1",
        doc_name="PCB1",
        components=0, lines=0, pads=0, vias=0, strings=0,
    )
    base.update(over)
    return BoardInspection(**base)


REGISTERED = {
    "project_uuid": "proj-1",
    "project_name": "测试",
    "doc_uuid": "doc-1",
    "doc_name": "PCB1",
    "board_mm": [54, 86],
    "registered_at": "2026-12-03T17:00:00+08:00",
}


# ---------------------------------------------------------------- 目标身份


def test_unregistered_project_is_refused() -> None:
    with pytest.raises(TargetError):
        verify_target(fake_project(), inspection())


def test_same_board_passes() -> None:
    checks = verify_target(fake_project(REGISTERED), inspection())
    assert all(c["status"] in {"PASS", "WAIVED"} for c in checks)


def test_different_project_is_refused() -> None:
    with pytest.raises(TargetError):
        verify_target(fake_project(REGISTERED), inspection(project_uuid="other"))


def test_different_document_is_refused() -> None:
    """最危险的场景：同一个工程里的另一块板，绝不能画进去。"""
    with pytest.raises(TargetError):
        verify_target(fake_project(REGISTERED), inspection(doc_uuid="doc-2"))


def test_nonempty_board_is_refused_by_default() -> None:
    with pytest.raises(TargetError):
        verify_target(fake_project(REGISTERED), inspection(components=3))


def test_force_allows_nonempty_but_records_waiver() -> None:
    checks = verify_target(
        fake_project(REGISTERED), inspection(components=3), force_nonempty=True
    )
    empties = [c for c in checks if c["check"] == "empty_board"]
    assert empties and empties[0]["status"] == "WAIVED"


def test_force_cannot_bypass_identity() -> None:
    """强制开关只放宽"空板"，**不能**放宽身份。"""
    with pytest.raises(TargetError):
        verify_target(
            fake_project(REGISTERED), inspection(doc_uuid="doc-2"), force_nonempty=True
        )


def test_register_refuses_nonempty() -> None:
    with pytest.raises(TargetError):
        register_target(fake_project(), inspection(pads=2), board_mm=(54, 86))


def test_register_writes_target() -> None:
    proj = fake_project()
    rec = register_target(proj, inspection(), board_mm=(54, 86), note="t")
    assert rec["doc_uuid"] == "doc-1"
    assert proj.state.eda_target["doc_uuid"] == "doc-1"
    assert proj._saved, "登记必须落盘"


# ---------------------------------------------------------------- 清理审计


def test_cleanup_audit_deleted_math() -> None:
    a = CleanupAudit(layers=[1, 3])
    a.before = {"1": {"fills": 10, "polylines": 0}, "3": {"fills": 4, "polylines": 1}}
    a.after = {"1": {"fills": 0, "polylines": 0}, "3": {"fills": 0, "polylines": 0}}
    assert a.deleted == {
        "1": {"fills": 10, "polylines": 0},
        "3": {"fills": 4, "polylines": 1},
    }


def test_cleanup_reports_when_leftover(monkeypatch) -> None:
    """回读发现残留 → 必须抛异常，不能只看 API 返回值。"""
    from pcb_art import eda_idempotency as mod

    seq = iter([
        {"1": {"fills": 5, "polylines": 0}},   # before
        {"1": {"fills": 5, "polylines": 0}},   # after：一个都没删
    ])
    monkeypatch.setattr(mod, "snapshot_layers", lambda bridge, layers: next(seq))

    bridge = SimpleNamespace(clear_all=lambda layers: {"fills": 5, "polylines": 0})
    with pytest.raises(IdempotencyError):
        mod.cleanup_verified(bridge, [1])


def test_verify_expected_counts(monkeypatch) -> None:
    from pcb_art import eda_idempotency as mod

    monkeypatch.setattr(
        mod, "snapshot_layers",
        lambda bridge, layers: {"1": {"fills": 412, "polylines": 0}},
    )
    ok = verify_expected_counts(None, {1: 412})
    assert ok["ok"] and ok["rows"][0]["status"] == "PASS"

    bad = verify_expected_counts(None, {1: 824})
    assert not bad["ok"] and bad["rows"][0]["status"] == "FAIL"


# ---------------------------------------------------------------- 测量


def _bar_mask(width_px: int, length_px: int = 200) -> np.ndarray:
    mask = np.zeros((300, 300), bool)
    y0 = 50
    mask[y0:y0 + width_px, 20:20 + length_px] = True
    return mask


def test_narrow_area_flags_hairline() -> None:
    px_per_mm = 40.0
    thin = _bar_mask(1)       # 1px = 0.025mm
    thick = _bar_mask(20)     # 20px = 0.5mm
    thin_ratio = narrow_area(thin, px_per_mm, 0.127)
    thick_ratio = narrow_area(thick, px_per_mm, 0.127)
    assert thin_ratio[0] / thin_ratio[1] > 0.9
    # 圆盘开运算会把矩形四角削圆，所以不是严格的 0，但应远小于 5%
    assert thick_ratio[0] / thick_ratio[1] < 0.05


def test_measure_mask_reports_numerator_and_denominator() -> None:
    m = measure_mask(_bar_mask(4), layer="t", px_per_mm=40.0, min_width_mm=0.127)
    assert m.total_area_px > 0
    assert 0 <= m.narrow_area_ratio <= 1
    d = m.as_dict()
    assert d["narrow_area_px"] == m.narrow_area_px
    assert d["total_area_px"] == m.total_area_px


def test_edge_clearance_zero_when_touching() -> None:
    touching = [[(0.0, 10.0), (10.0, 10.0), (10.0, 20.0), (0.0, 20.0)]]
    assert min_edge_clearance_mm(touching, 54.0, 86.0) == pytest.approx(0.0, abs=1e-6)


def test_edge_clearance_positive_when_inset() -> None:
    inset = [[(1.0, 10.0), (10.0, 10.0), (10.0, 20.0), (1.0, 20.0)]]
    assert min_edge_clearance_mm(inset, 54.0, 86.0) == pytest.approx(1.0, abs=1e-6)


# ---------------------------------------------------------------- Gate 聚合


def test_gate_unknown_never_becomes_pass() -> None:
    g = GateResult(name="t")
    g.add("x", "PASS", "ok")
    g.add("y", "UNKNOWN", "缺数据")
    assert g.finalize() == "UNKNOWN"


def test_gate_fail_wins() -> None:
    g = GateResult(name="t")
    g.add("x", "PASS", "ok")
    g.add("y", "FAIL", "bad")
    assert g.finalize() == "FAIL"


def test_gate_waived_is_distinct() -> None:
    g = GateResult(name="t")
    g.add("x", "PASS", "ok")
    g.add("y", "WAIVED", "有豁免")
    assert g.finalize() == "WAIVED"


def test_empty_gate_is_unknown() -> None:
    assert GateResult(name="t").finalize() == "UNKNOWN"
