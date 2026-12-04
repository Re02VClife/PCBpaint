"""项目状态机与审批记录。

两条不可绕过的闸门（方案 §9.3 / §19）：

1. 没有有效的 preview 审批 → 不能生成最终图层。
2. 没有有效的 layers 审批（且哈希与当前 manifest 一致）→ 不能写入 EDA。

审批记录绑定 ``artifact`` 的 SHA256。产物一变，旧审批立即失效——
这不是"建议"，``ProjectState.approval_is_current`` 就按哈希判定。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Iterable

from .errors import ApprovalError, StateError


class Stage(str, Enum):
    INIT = "INIT"
    ANALYZED = "ANALYZED"
    PROMPT_READY = "PROMPT_READY"
    PREVIEW_READY = "PREVIEW_READY"
    PREVIEW_APPROVED = "PREVIEW_APPROVED"
    LAYERS_READY = "LAYERS_READY"
    LAYERS_APPROVED = "LAYERS_APPROVED"
    #: V1.1：目标工程 / PCB 文档身份已核验并登记（专用艺术板）
    EDA_TARGET_VERIFIED = "EDA_TARGET_VERIFIED"
    EDA_PREFLIGHT = "EDA_PREFLIGHT"
    EDA_BUILDING = "EDA_BUILDING"
    EDA_VALIDATED = "EDA_VALIDATED"
    #: V1.1：逐层 Gerber 数值审计通过（Gate C）
    GERBER_PASS = "GERBER_PASS"
    #: V1.1：可制造性闸门通过或已书面豁免（Gate D）
    MANUFACTURING_PASS = "MANUFACTURING_PASS"
    DELIVERED = "DELIVERED"


#: 严格向前推进的顺序。``advance`` 只允许沿这条链走一步或多步，
#: 但跨过审批点会被 ``Project`` 层的证据校验拦下。
STAGE_ORDER: tuple[Stage, ...] = (
    Stage.INIT,
    Stage.ANALYZED,
    Stage.PROMPT_READY,
    Stage.PREVIEW_READY,
    Stage.PREVIEW_APPROVED,
    Stage.LAYERS_READY,
    Stage.LAYERS_APPROVED,
    Stage.EDA_TARGET_VERIFIED,
    Stage.EDA_PREFLIGHT,
    Stage.EDA_BUILDING,
    Stage.EDA_VALIDATED,
    Stage.GERBER_PASS,
    Stage.MANUFACTURING_PASS,
    Stage.DELIVERED,
)

STAGE_INDEX: dict[Stage, int] = {s: i for i, s in enumerate(STAGE_ORDER)}

#: 这两个阶段必须由人工确认才能进入。
HUMAN_GATE_STAGES: frozenset[Stage] = frozenset({Stage.PREVIEW_APPROVED, Stage.LAYERS_APPROVED})

STAGE_DESCRIPTIONS: dict[Stage, str] = {
    Stage.INIT: "项目已创建",
    Stage.ANALYZED: "图片分析完成",
    Stage.PROMPT_READY: "提示词已生成",
    Stage.PREVIEW_READY: "预览生成完成",
    Stage.PREVIEW_APPROVED: "用户确认预览",
    Stage.LAYERS_READY: "图层生成完成",
    Stage.LAYERS_APPROVED: "用户确认分层",
    Stage.EDA_PREFLIGHT: "EDA 前置检查",
    Stage.EDA_TARGET_VERIFIED: "目标工程/PCB 已核验并登记",
    Stage.EDA_BUILDING: "执行绘制",
    Stage.EDA_VALIDATED: "回读验证通过",
    Stage.GERBER_PASS: "Gerber 数值审计通过",
    Stage.MANUFACTURING_PASS: "可制造性闸门通过或已豁免",
    Stage.DELIVERED: "交付完成",
}

#: 审批类型名。与 ProjectPaths 里的产物对应。
PREVIEW = "preview"
LAYERS = "layers"


@dataclass
class Approval:
    kind: str
    artifact: str          # 相对项目根的路径
    sha256: str
    approved_at: str
    stage: str = ""        # 审批发生时所处阶段
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "approved": True,
            "artifact": self.artifact,
            "sha256": self.sha256,
            "approved_at": self.approved_at,
            "stage": self.stage,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Approval":
        if not data.get("approved", False):
            raise ApprovalError("审批记录 approved 必须为 true")
        return cls(
            kind=data["kind"],
            artifact=data["artifact"],
            sha256=data["sha256"],
            approved_at=data["approved_at"],
            stage=data.get("stage", ""),
            note=data.get("note", ""),
        )


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class ProjectState:
    project_id: str
    stage: Stage = Stage.INIT
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    approvals: dict[str, Approval] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    #: 项目级 EDA 目标（config 留空时以此为准）
    eda_target: dict[str, str] = field(default_factory=dict)
    note: str = ""

    # ---- 构造 / 序列化 ----

    @classmethod
    def new(cls, project_id: str) -> "ProjectState":
        st = cls(project_id=project_id)
        st._log("created", None, Stage.INIT, "项目初始化")
        return st

    @classmethod
    def load(cls, path: str | Path) -> "ProjectState":
        p = Path(path)
        if not p.exists():
            raise StateError(f"状态文件不存在：{p}")
        data = json.loads(p.read_text(encoding="utf-8"))
        approvals = {
            k: Approval.from_dict(v) for k, v in (data.get("approvals") or {}).items()
        }
        return cls(
            project_id=data["project_id"],
            stage=Stage(data.get("stage", "INIT")),
            created_at=data.get("created_at", _now()),
            updated_at=data.get("updated_at", _now()),
            approvals=approvals,
            history=list(data.get("history") or []),
            eda_target=dict(data.get("eda_target") or {}),
            note=data.get("note", ""),
        )

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.updated_at = _now()
        p.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return p

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "stage": self.stage.value,
            "stage_description": STAGE_DESCRIPTIONS[self.stage],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "approvals": {k: v.to_dict() for k, v in self.approvals.items()},
            "eda_target": self.eda_target,
            "history": self.history,
            "note": self.note,
        }

    # ---- 状态推进 ----

    @property
    def stage_index(self) -> int:
        return STAGE_INDEX[self.stage]

    def advance(self, target: Stage, *, reason: str = "") -> Stage:
        """向前推进。不允许跳回或原地打转；回退请用 ``rewind``。"""
        if target is self.stage:
            raise StateError(f"当前已是 {self.stage.value}，无需推进")
        if STAGE_INDEX[target] < self.stage_index:
            raise StateError(
                f"不能从 {self.stage.value} 前进到 {target.value}（这是回退，请用 rewind）"
            )
        previous = self.stage
        self.stage = target
        self._log("advance", previous, target, reason)
        return target

    def rewind(self, target: Stage, *, reason: str = "") -> Stage:
        """回退到更早阶段，并作废该阶段之后的全部审批。

        回退用于"用户要改图"这类场景：旧审批必须随之失效。
        """
        if STAGE_INDEX[target] >= self.stage_index:
            raise StateError(f"rewind 目标 {target.value} 必须早于当前 {self.stage.value}")
        previous = self.stage
        self.stage = target
        dropped: list[str] = []
        for kind, appr in list(self.approvals.items()):
            idx = STAGE_INDEX.get(Stage(appr.stage), 0) if appr.stage else 0
            if idx > STAGE_INDEX[target]:
                dropped.append(kind)
                del self.approvals[kind]
        self._log("rewind", previous, target, reason, extra={"dropped_approvals": dropped})
        return target

    def _log(
        self,
        event: str,
        previous: Stage | None,
        current: Stage,
        reason: str = "",
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        rec = {
            "ts": _now(),
            "event": event,
            "from": previous.value if previous else None,
            "to": current.value,
            "reason": reason,
        }
        if extra:
            rec.update(extra)
        self.history.append(rec)
        self.updated_at = rec["ts"]

    # ---- 审批 ----

    def record_approval(
        self,
        kind: str,
        artifact: str,
        sha256: str,
        *,
        note: str = "",
    ) -> Approval:
        if kind not in {PREVIEW, LAYERS}:
            raise StateError(f"未知审批类型 {kind!r}，只支持 {PREVIEW} / {LAYERS}")
        if not sha256 or len(sha256) != 64:
            raise ApprovalError(f"审批必须绑定合法 SHA256，收到 {sha256!r}")
        appr = Approval(
            kind=kind,
            artifact=artifact,
            sha256=sha256,
            approved_at=_now(),
            stage=self.stage.value,
            note=note,
        )
        self.approvals[kind] = appr
        self._log("approve", None, self.stage, note, extra={"kind": kind, "artifact": artifact, "sha256": sha256})
        return appr

    def invalidate_approval(self, kind: str, *, reason: str = "") -> bool:
        removed = self.approvals.pop(kind, None) is not None
        if removed:
            self._log("invalidate", None, self.stage, reason, extra={"kind": kind})
        return removed

    def approval_is_current(self, kind: str, artifact: str, sha256: str) -> bool:
        """审批存在、且绑定的产物与当前产物完全一致。"""
        appr = self.approvals.get(kind)
        if appr is None:
            return False
        return appr.artifact == artifact and appr.sha256 == sha256

    def approval(self, kind: str) -> Approval | None:
        return self.approvals.get(kind)

    def require_approval(self, kind: str, artifact: str, sha256: str) -> Approval:
        appr = self.approvals.get(kind)
        if appr is None:
            raise ApprovalError(
                f"缺少 {kind} 审批：请先生成并确认 {artifact} 后再继续"
            )
        if appr.artifact != artifact:
            raise ApprovalError(
                f"{kind} 审批绑定的是 {appr.artifact}，当前产物是 {artifact}；需要重新确认"
            )
        if appr.sha256 != sha256:
            raise ApprovalError(
                f"{kind} 审批绑定的 SHA256 与当前 {artifact} 不一致（产物已被修改）；需要重新确认"
            )
        return appr

    # ---- 查询 ----

    def snapshot(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "stage": self.stage.value,
            "stage_description": STAGE_DESCRIPTIONS[self.stage],
            "approvals": {
                k: {
                    "artifact": v.artifact,
                    "sha256": v.sha256,
                    "approved_at": v.approved_at,
                }
                for k, v in self.approvals.items()
            },
            "updated_at": self.updated_at,
        }

    def missing_approvals(self, *, for_eda: bool = False) -> list[str]:
        need = [PREVIEW]
        if for_eda:
            need.append(LAYERS)
        return [k for k in need if k not in self.approvals]


def stages_at_or_after(stage: Stage) -> Iterable[Stage]:
    return STAGE_ORDER[STAGE_INDEX[stage]:]
