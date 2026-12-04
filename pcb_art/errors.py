"""统一异常类型。

设计原则：每种异常都带 ``code``，便于日志与 CLI 做出稳定判断；
错误信息必须是给人读的完整句子，不要只抛 ``ValueError("bad")``。
"""

from __future__ import annotations


class PcbArtError(Exception):
    """所有本工程异常的基类。"""

    code = "pcb_art_error"

    def __init__(self, message: str, *, detail: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail or {}

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": self.detail}


class ConfigError(PcbArtError):
    code = "config_error"


class ProjectError(PcbArtError):
    code = "project_error"


class StateError(PcbArtError):
    """状态机拒绝某次转换。"""

    code = "state_error"


class ApprovalError(PcbArtError):
    """审批缺失、失效或与当前产物哈希不一致。"""

    code = "approval_error"


class ComfyError(PcbArtError):
    code = "comfy_error"


class ComfyUnavailable(ComfyError):
    """ComfyUI 服务未启动或不可达。"""

    code = "comfy_unavailable"


class WorkflowError(PcbArtError):
    """工作流 JSON 结构不符合预期，或节点映射不正确。"""

    code = "workflow_error"


class PipelineError(PcbArtError):
    code = "pipeline_error"


class EmptyMaskError(PipelineError):
    """某个颜色层量化后为空——通常意味着调色板或输入图有问题。"""

    code = "empty_mask"


class VectorizeError(PipelineError):
    code = "vectorize_error"


class ManifestError(PcbArtError):
    code = "manifest_error"


class ValidationError(PcbArtError):
    """几何或制造规则校验不通过。"""

    code = "validation_error"


class EdaError(PcbArtError):
    code = "eda_error"


class EdaUnavailable(EdaError):
    """easyeda-agent daemon 未运行，或没有 EasyEDA 窗口连上。"""

    code = "eda_unavailable"


class EdaUnsupported(EdaError):
    """目标制造层没有真实的 typed action 支持。必须如实报告，不许伪装成功。"""

    code = "eda_unsupported"


class EdaTargetError(EdaError):
    """目标 PCB 不满足写入条件：身份不符、未登记、非空板。

    V1.1 §3 的 P0 安全闸门。``--yes`` 不能绕过它。
    """

    code = "eda_target_error"


class IdempotencyError(EdaError):
    """清理/计数校验失败。出现即必须停止写入，不得继续画。"""

    code = "eda_idempotency_error"
