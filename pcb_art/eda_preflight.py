"""EDA 目标核验：身份锁定 + 空板检查 + 专用艺术板登记（V1.1 §3 / Gate B）。

为什么这是 P0
-------------
实测缺口：工程里只有一个 PCB（PCB1），`to-eda` 直接往里画，而且
`clear_all` 会删掉层 1/3/5 上的全部填充、层 1/3/5/11 上的全部折线。
如果当时开着的是真实业务板，一次 `to-eda --yes` 就能清掉它的铜填充和板框。

所以写板前必须先回答三个问题：

1. **这是哪块板？** —— 工程 UUID + PCB 文档 UUID + 名称，与项目登记一致。
2. **它是空的吗？** —— 器件/走线/焊盘/过孔/字符串全为 0。
3. **它被登记为本项目的艺术板了吗？** —— 登记记录落在 project_state 里。

任何一条答不上来就拒绝写入。`--yes` 不能绕过这里的检查。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any

from .eda_bridge import BridgeError, EdaBridge
from .errors import EdaTargetError

__all__ = [
    "BoardInspection",
    "TargetError",
    "create_dedicated_pcb",
    "inspect_board",
    "register_target",
    "verify_target",
]

#: 业务对象类型 → 中文名（用于报错信息）
BUSINESS_OBJECTS = {
    "components": "器件",
    "lines": "走线",
    "pads": "焊盘",
    "vias": "过孔",
    "strings": "字符串",
}


class TargetError(EdaTargetError):
    """目标 PCB 不满足写入条件（身份不符 / 未登记 / 非空板）。"""


@dataclass
class BoardInspection:
    project_uuid: str = ""
    project_name: str = ""
    doc_uuid: str = ""
    doc_name: str = ""
    components: int = 0
    lines: int = 0
    pads: int = 0
    vias: int = 0
    strings: int = 0
    fills_by_layer: dict[str, int] = field(default_factory=dict)
    polylines_by_layer: dict[str, int] = field(default_factory=dict)
    outline: dict | None = None
    error: str = ""

    @property
    def business_total(self) -> int:
        return self.components + self.lines + self.pads + self.vias + self.strings

    @property
    def is_empty(self) -> bool:
        return self.business_total == 0

    def business_breakdown(self) -> dict[str, int]:
        return {BUSINESS_OBJECTS[k]: getattr(self, k) for k in BUSINESS_OBJECTS}

    def as_dict(self) -> dict:
        d = asdict(self)
        d["business_total"] = self.business_total
        d["is_empty"] = self.is_empty
        d["business_breakdown"] = self.business_breakdown()
        return d


INSPECT_CODE = r"""
  const out = {};
  try {
    const info = await eda.dmt_Project.getCurrentProjectInfo();
    out.project_uuid = info.uuid; out.project_name = info.friendlyName;
  } catch (e) { out.projectErr = String(e); }
  try {
    const pcb = await eda.dmt_Pcb.getCurrentPcbInfo();
    if (pcb) { out.doc_uuid = pcb.uuid; out.doc_name = pcb.name; }
  } catch (e) { out.docErr = String(e); }
  const count = async (fn) => { try { const r = await fn(); return r.length; } catch (e) { return -1; } };
  out.components = await count(() => eda.pcb_PrimitiveComponent.getAll());
  out.lines      = await count(() => eda.pcb_PrimitiveLine.getAll());
  out.pads       = await count(() => eda.pcb_PrimitivePad.getAll());
  out.vias       = await count(() => eda.pcb_PrimitiveVia.getAll());
  out.strings    = await count(() => eda.pcb_PrimitiveString.getAll());
  const fills = await count(() => eda.pcb_PrimitiveFill.getAll());
  const polys = await count(() => eda.pcb_PrimitivePolyline.getAll());
  out.fills_total = fills; out.polylines_total = polys;
  const byLayer = (arr) => { const m = {}; for (const o of arr) m[String(o.layer)] = (m[String(o.layer)] || 0) + 1; return m; };
  try { out.fills_by_layer = byLayer(await eda.pcb_PrimitiveFill.getAll()); } catch (e) { out.fills_by_layer = {}; }
  try { out.polylines_by_layer = byLayer(await eda.pcb_PrimitivePolyline.getAll()); } catch (e) { out.polylines_by_layer = {}; }
  try {
    const ps = await eda.pcb_PrimitivePolyline.getAll();
    const outline = ps.filter(p => p.layer === 11);
    if (outline.length) {
      let minX=1e9,minY=1e9,maxX=-1e9,maxY=-1e9;
      for (const o of outline) {
        const src = (o.complexPolygon && o.complexPolygon.getSource) ? o.complexPolygon.getSource() : null;
        if (!src) continue;
        for (let i = 0; i < src.length - 1; i++) {
          if (typeof src[i] === 'number' && typeof src[i+1] === 'number') {
            const x = src[i], y = src[i+1];
            if (x<minX) minX=x; if (x>maxX) maxX=x;
            if (y<minY) minY=y; if (y>maxY) maxY=y;
            i++;
          }
        }
      }
      if (minX < 1e9) out.outline = {minX, minY, maxX, maxY};
    }
  } catch (e) { out.outlineErr = String(e); }
  return JSON.stringify(out);
"""


def inspect_board(bridge: EdaBridge) -> BoardInspection:
    """读目标板身份与全部对象数量。只读，不写。"""
    raw = bridge.exec_async(INSPECT_CODE, timeout=120)
    d = json.loads(raw) if isinstance(raw, str) else raw
    MIL = 39.37007874015748
    outline = None
    if d.get("outline"):
        o = d["outline"]
        outline = {
            "x_mm": round(o["minX"] / MIL, 3),
            "y_mm": round(o["minY"] / MIL, 3),
            "width_mm": round((o["maxX"] - o["minX"]) / MIL, 3),
            "height_mm": round((o["maxY"] - o["minY"]) / MIL, 3),
        }
    return BoardInspection(
        project_uuid=d.get("project_uuid", ""),
        project_name=d.get("project_name", ""),
        doc_uuid=d.get("doc_uuid", ""),
        doc_name=d.get("doc_name", ""),
        components=int(d.get("components", 0)),
        lines=int(d.get("lines", 0)),
        pads=int(d.get("pads", 0)),
        vias=int(d.get("vias", 0)),
        strings=int(d.get("strings", 0)),
        fills_by_layer={str(k): int(v) for k, v in (d.get("fills_by_layer") or {}).items()},
        polylines_by_layer={str(k): int(v) for k, v in (d.get("polylines_by_layer") or {}).items()},
        outline=outline,
        error=str(d.get("projectErr") or d.get("docErr") or ""),
    )


CREATE_PCB_CODE = r"""
  const before = await eda.dmt_Pcb.getAllPcbsInfo();
  const uuid = await eda.dmt_Pcb.createPcb();
  if (!uuid) return JSON.stringify({ok:false, why:'createPcb 返回 undefined'});
  await new Promise(r => setTimeout(r, 1500));
  const after = await eda.dmt_Pcb.getAllPcbsInfo();
  let info = null;
  try { info = await eda.dmt_Pcb.getPcbInfo(uuid); } catch (e) {}
  return JSON.stringify({ok:true, uuid, name: info && info.name,
    parentBoardName: info && info.parentBoardName,
    before: before.length, after: after.length});
"""


def create_dedicated_pcb(bridge: EdaBridge, *, name: str = "PCB_ART", rename: bool = True) -> dict:
    """在当前工程里新建一块独立 PCB，并把它打开，作为本项目的艺术板。

    V1.1 §3.3 要求"优先创建独立 PCB 文档"。实测 `dmt_Pcb.createPcb()` 可用：
    不传 `boardName` 会得到一块**游离 PCB**（同时自动建一块 Board），
    因此不会动到工程里原有的 Board/PCB 绑定关系。
    """
    raw = bridge.exec_async(CREATE_PCB_CODE, timeout=180)
    d = json.loads(raw) if isinstance(raw, str) else raw
    if not d.get("ok"):
        raise TargetError(f"新建 PCB 失败：{d.get('why') or d}")

    doc_uuid = d["uuid"]
    renamed = ""
    rename_ok = False
    if rename:
        try:
            resp = bridge.exec_async(
                f"const r = await eda.dmt_Pcb.modifyPcbName({json.dumps(doc_uuid)}, {json.dumps(name)});\n"
                "return JSON.stringify({ok: !!r});",
                timeout=60,
            )
            rename_ok = bool(json.loads(resp).get("ok"))
        except BridgeError:
            rename_ok = False

    # 切到新文档，后续所有读写都在它上面
    try:
        bridge.exec_async(
            f"const t = await eda.dmt_EditorControl.openDocument({json.dumps(doc_uuid)});\n"
            "return JSON.stringify({tabId: t});",
            timeout=60,
        )
    except BridgeError:
        pass

    # 回读**真实**名字：`modifyPcbName` 在 4.1.93 上返回 false（实测），
    # 不能因为"我们请求了改名"就对外报成假名字。
    actual = ""
    try:
        resp = bridge.exec_async(
            f"const p = await eda.dmt_Pcb.getPcbInfo({json.dumps(doc_uuid)});\n"
            "return JSON.stringify({name: p && p.name, board: p && p.parentBoardName});",
            timeout=60,
        )
        info = json.loads(resp)
        actual = info.get("name") or ""
    except BridgeError:
        actual = d.get("name") or ""

    return {
        "uuid": doc_uuid,
        "name": actual or d.get("name") or "",
        "requested_name": name if rename else "",
        "rename_applied": rename_ok,
        "parent_board": d.get("parentBoardName") or "",
        "pcb_count_before": d.get("before"),
        "pcb_count_after": d.get("after"),
    }


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def register_target(
    project: Any,
    inspection: BoardInspection,
    *,
    board_mm: tuple[float, float],
    note: str = "",
    require_empty: bool = True,
) -> dict:
    """把当前 PCB 登记为本项目的专用艺术板。

    登记内容会被 `verify_target` 逐项比对；换工程/换文档会让登记失效。
    """
    if not inspection.project_uuid or not inspection.doc_uuid:
        raise TargetError(
            "读不到工程 UUID 或 PCB 文档 UUID，无法登记。"
            "先在 EasyEDA 里打开目标 PCB 文档再重试。"
        )
    if require_empty and not inspection.is_empty:
        raise TargetError(
            f"目标板不是空板：{inspection.business_breakdown()}。"
            "拒绝登记为艺术板——请新建独立 PCB 文档，或显式确认后强制登记。"
        )
    record = {
        "project_uuid": inspection.project_uuid,
        "project_name": inspection.project_name,
        "doc_uuid": inspection.doc_uuid,
        "doc_name": inspection.doc_name,
        "board_mm": [round(float(board_mm[0]), 3), round(float(board_mm[1]), 3)],
        "registered_at": _now(),
        "note": note,
        "baseline": {
            "business_total": inspection.business_total,
            "fills_by_layer": inspection.fills_by_layer,
            "polylines_by_layer": inspection.polylines_by_layer,
        },
    }
    project.state.eda_target = record
    project.save_state()
    return record


def verify_target(
    project: Any,
    inspection: BoardInspection,
    *,
    require_empty: bool = True,
    force_nonempty: bool = False,
    allowed_nonempty: bool = False,
) -> list[dict]:
    """逐项核验，返回 check 列表。有任何 FAIL 就抛 ``TargetError``。

    ``force_nonempty`` 是给 `--force-into-nonempty` 用的，但它**不能**替代
    身份核验：工程/文档对不上时，即使强制也拒绝。
    """
    checks: list[dict] = []
    registered = dict(getattr(project.state, "eda_target", {}) or {})

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"check": name, "status": status, "detail": detail})

    if not registered or not registered.get("doc_uuid"):
        add("registered", "FAIL",
            "本项目还没有登记专用艺术板。先执行 `pcb-art eda register-target`。")
        raise TargetError("未登记目标 PCB：" + checks[-1]["detail"])

    add("registered", "PASS",
        f"{registered.get('project_name')} / {registered.get('doc_name')}"
        f" @ {registered.get('registered_at')}")

    same_project = registered.get("project_uuid") == inspection.project_uuid
    add("project_identity", "PASS" if same_project else "FAIL",
        f"登记 {registered.get('project_uuid')} vs 当前 {inspection.project_uuid}")

    same_doc = registered.get("doc_uuid") == inspection.doc_uuid
    add("document_identity", "PASS" if same_doc else "FAIL",
        f"登记 {registered.get('doc_uuid')} vs 当前 {inspection.doc_uuid}（{inspection.doc_name}）")

    if not (same_project and same_doc):
        # 身份不符一律拒绝：强制开关只放宽"空板"这一条，不放宽身份
        raise TargetError(
            "当前打开的 PCB 不是本项目登记的艺术板："
            f"登记 {registered.get('doc_name')}({registered.get('doc_uuid')})，"
            f"当前 {inspection.doc_name}({inspection.doc_uuid})。拒绝写入。"
        )

    if require_empty and not inspection.is_empty:
        if force_nonempty or allowed_nonempty:
            add("empty_board", "WAIVED",
                f"非空板（{inspection.business_breakdown()}），已显式强制")
        else:
            add("empty_board", "FAIL",
                f"非空板（{inspection.business_breakdown()}）；"
                "需要 --force-into-nonempty 且完成二次确认才能继续")
            raise TargetError(
                "目标板上有业务对象，拒绝写入：" + str(inspection.business_breakdown())
            )
    else:
        add("empty_board", "PASS", f"业务对象 {inspection.business_total} 个")

    return checks
