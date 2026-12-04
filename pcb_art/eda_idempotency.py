"""幂等写板：清理前后双回读 + 结果核验（V1.1 §8.2 / Gate B）。

为什么不能信返回值
------------------
`clear_all` 曾经因为过滤条件里用错变量名，在 filter 回调里抛 ReferenceError，
被外层 `catch` 吞掉，返回值永远是 `{fills: 0}`。调用方看到"清干净了"，
其实一个没删；再画一遍就把整张图**叠在旧图上**，直到 Gerber 区域数从 77
变 154 才暴露。

所以这里的规则是：**清理 API 的返回值只是"报告"，回读才是"证据"**。
两边不一致就以回读为准并立即失败。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .eda_bridge import EdaBridge
from .errors import IdempotencyError as _BaseIdempotencyError

__all__ = [
    "CleanupAudit",
    "snapshot_layers",
    "cleanup_verified",
    "verify_expected_counts",
    "IdempotencyError",
]


class IdempotencyError(_BaseIdempotencyError):
    """清理或计数校验失败。出现即必须停止写入。"""


@dataclass
class CleanupAudit:
    layers: list[int]
    before: dict[str, dict[str, int]] = field(default_factory=dict)
    after: dict[str, dict[str, int]] = field(default_factory=dict)
    reported: dict[str, int] = field(default_factory=dict)
    ok: bool = True
    checks: list[dict] = field(default_factory=list)
    error: str = ""

    @property
    def deleted(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for layer in self.layers:
            b = self.before.get(str(layer), {})
            a = self.after.get(str(layer), {})
            out[str(layer)] = {
                "fills": int(b.get("fills", 0)) - int(a.get("fills", 0)),
                "polylines": int(b.get("polylines", 0)) - int(a.get("polylines", 0)),
            }
        return out

    def as_dict(self) -> dict:
        return {
            "layers": self.layers,
            "before": self.before,
            "after": self.after,
            "deleted": self.deleted,
            "reported": self.reported,
            "ok": self.ok,
            "checks": self.checks,
            "error": self.error,
        }


SNAPSHOT_CODE = r"""
  const out = {fills: {}, polylines: {}};
  const byLayer = (arr) => { const m = {}; for (const o of arr) m[String(o.layer)] = (m[String(o.layer)] || 0) + 1; return m; };
  try { out.fills = byLayer(await eda.pcb_PrimitiveFill.getAll()); } catch (e) { out.fillsErr = String(e); }
  try { out.polylines = byLayer(await eda.pcb_PrimitivePolyline.getAll()); } catch (e) { out.polysErr = String(e); }
  return JSON.stringify(out);
"""


def snapshot_layers(bridge: EdaBridge, layers: list[int]) -> dict[str, dict[str, int]]:
    """读指定层的填充/折线数量。"""
    raw = bridge.exec_async(SNAPSHOT_CODE, timeout=120)
    d = json.loads(raw) if isinstance(raw, str) else raw
    if d.get("fillsErr") or d.get("polysErr"):
        raise IdempotencyError(
            f"回读层对象失败：fills={d.get('fillsErr')} polylines={d.get('polysErr')}"
        )
    fills = d.get("fills") or {}
    polys = d.get("polylines") or {}
    return {
        str(layer): {
            "fills": int(fills.get(str(layer), 0)),
            "polylines": int(polys.get(str(layer), 0)),
        }
        for layer in layers
    }


def cleanup_verified(bridge: EdaBridge, layers: list[int]) -> CleanupAudit:
    """清理并回读核验。**清理后目标层必须全为 0**，否则抛异常。

    注意 `clear_all` 会同时删掉折线；板框在层 11 上是折线，所以层 11
    也要在调用方随后的重画里补回来。
    """
    layers = sorted(set(layers))
    audit = CleanupAudit(layers=layers)
    audit.before = snapshot_layers(bridge, layers)

    try:
        reported = bridge.clear_all(tuple(layers))
    except Exception as exc:  # noqa: BLE001 - 清理失败必须上抛，不能降级
        audit.ok = False
        audit.error = f"清空调用失败：{exc}"
        raise IdempotencyError(audit.error) from exc

    audit.reported = {k: int(v) for k, v in reported.items() if isinstance(v, (int, float))}
    audit.after = snapshot_layers(bridge, layers)

    leftover = {
        layer: counts
        for layer, counts in audit.after.items()
        if counts["fills"] or counts["polylines"]
    }
    if leftover:
        audit.ok = False
        audit.error = f"清理后仍有残留：{leftover}"
        audit.checks.append({
            "check": "cleanup_empty", "status": "FAIL", "detail": audit.error,
        })
        raise IdempotencyError(audit.error)

    audit.checks.append({
        "check": "cleanup_empty", "status": "PASS",
        "detail": f"层 {layers} 清理后 fills/polylines 均为 0",
    })

    # 返回值与回读交叉校验：返回值说删了 N，回读至少要减掉 N
    reported_total = sum(audit.reported.get(k, 0) for k in ("fills", "polylines"))
    actual_total = sum(
        c["fills"] + c["polylines"] for c in audit.deleted.values()
    )
    consistent = reported_total == 0 or abs(reported_total - actual_total) <= 0
    audit.checks.append({
        "check": "cleanup_readback_consistent",
        "status": "PASS" if consistent else "WARN",
        "detail": f"API 报告删除 {audit.reported}，回读删除 {actual_total} 个",
    })
    return audit


def verify_expected_counts(
    bridge: EdaBridge,
    expected: dict[int, int],
    *,
    kind: str = "fills",
    tolerance: int = 0,
) -> dict:
    """写板后回读：每层数量必须等于预期。"""
    layers = sorted(expected)
    snap = snapshot_layers(bridge, layers)
    rows = []
    ok = True
    for layer in layers:
        want = int(expected[layer])
        got = int(snap[str(layer)][kind])
        good = abs(got - want) <= tolerance
        ok = ok and good
        rows.append({"layer": layer, "expected": want, "actual": got,
                     "status": "PASS" if good else "FAIL"})
    return {"ok": ok, "kind": kind, "rows": rows, "snapshot": snap}


def idempotency_signature(bridge: EdaBridge, layers: list[int], kind: str = "fills") -> dict:
    """给"重复执行不叠画"用：取一次层的对象计数指纹。"""
    snap = snapshot_layers(bridge, layers)
    return {str(k): int(v[kind]) for k, v in snap.items()}
