"""项目生命周期与闸门。

``Project`` 是唯一持有"磁盘 + 状态 + 日志"的地方。任何需要"确认过才能做"
的地方都必须走这里的 ``require_*``，不要自己翻 ``state.stage``——
阶段字符串看不出审批绑定的哈希是否还成立。
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .config import Config
from .errors import ApprovalError, ProjectError, StateError
from .hashing import sha256_file, sha256_of_paths
from .log import Logger
from .paths import ProjectPaths
from .state import LAYERS, PREVIEW, STAGE_INDEX, Approval, ProjectState, Stage

_ID_RE = re.compile(r"^project_\d{3,}$")


class Project:
    # ------------------------------------------------------------------ 构造

    def __init__(self, root: Path, config: Config, *, logger: Logger | None = None) -> None:
        self.paths = ProjectPaths(root)
        self.config = config
        self.logger = logger or Logger(self.paths.logs, name=f"project:{root.name}")
        self._state: ProjectState | None = None

    # ------------------------------------------------------------------ 打开 / 创建

    @classmethod
    def create(
        cls,
        root: str | Path,
        config: Config,
        *,
        project_id: str | None = None,
        note: str = "",
    ) -> "Project":
        root = Path(root)
        if root.exists() and any(root.iterdir()):
            raise ProjectError(f"项目目录已存在且非空：{root}（拒绝覆盖）")
        root.mkdir(parents=True, exist_ok=True)
        proj = cls(root, config)
        proj.paths.ensure()
        pid = project_id or root.name
        if not _ID_RE.match(pid):
            raise ProjectError(f"项目 id 必须是 project_NNN 形式，收到 {pid!r}")
        proj._state = ProjectState.new(pid)
        proj._state.note = note
        proj.save_state()
        proj.logger.event("project", "create", project_id=pid, root=str(root))
        return proj

    @classmethod
    def load(cls, root: str | Path, config: Config, *, logger: Logger | None = None) -> "Project":
        root = Path(root)
        proj = cls(root, config, logger=logger)
        if not proj.paths.state_file.exists():
            raise ProjectError(f"不是有效的项目目录（缺少 {proj.paths.state_file.name}）：{root}")
        proj._state = ProjectState.load(proj.paths.state_file)
        return proj

    @classmethod
    def open_or_create(cls, root: str | Path, config: Config, **kwargs: Any) -> "Project":
        root = Path(root)
        if (root / "project_state.json").exists():
            return cls.load(root, config)
        return cls.create(root, config, **kwargs)

    # ------------------------------------------------------------------ 状态

    @property
    def state(self) -> ProjectState:
        if self._state is None:
            raise ProjectError("项目状态未加载")
        return self._state

    @property
    def stage(self) -> Stage:
        return self.state.stage

    def save_state(self) -> Path:
        return self.state.save(self.paths.state_file)

    def snapshot(self) -> dict[str, Any]:
        return {
            **self.state.snapshot(),
            "root": str(self.paths.root),
            "has_source": self.paths.source.exists() and any(self.paths.source.iterdir()),
            "has_analysis": self.paths.analysis_file.exists(),
            "prompt_versions": [p.name for p in self.paths.prompt_versions()],
            "preview_versions": [p.name for p in self.paths.preview_versions()],
            "has_approved_image": self.paths.approved_image.exists(),
            "has_manifest": self.paths.manifest_file.exists(),
        }

    # ------------------------------------------------------------------ 源图

    def import_source(self, source: str | Path, *, keep_name: bool = False) -> Path:
        """把用户原图复制进 source/。**永不覆盖已有原图**（方案 §1.2）。"""
        src = Path(source)
        if not src.exists():
            raise ProjectError(f"源图不存在：{src}")
        self.paths.source.mkdir(parents=True, exist_ok=True)
        target = self.paths.source / (src.name if keep_name else "original.png")
        if target.exists():
            if sha256_file(target) == sha256_file(src):
                self.logger.debug("source", "import", path=str(target), note="已存在且内容相同")
                return target
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            target = self.paths.source / f"original_{stamp}{src.suffix}"
            self.logger.warn("source", "import", path=str(target), note="原图已存在，另存新版本")
        shutil.copy2(src, target)
        self.logger.event("source", "import", path=str(target), sha256=sha256_file(target))
        return target

    # ------------------------------------------------------------------ 分析与提示词

    def write_analysis(self, analysis: dict[str, Any]) -> Path:
        self.paths.prompts.mkdir(parents=True, exist_ok=True)
        self.paths.analysis_file.write_text(
            json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self.logger.event("director", "analysis", path=str(self.paths.analysis_file))
        if STAGE_INDEX[self.stage] < STAGE_INDEX[Stage.ANALYZED]:
            self.state.advance(Stage.ANALYZED, reason="分析结果已写入")
            self.save_state()
        return self.paths.analysis_file

    def read_analysis(self) -> dict[str, Any]:
        if not self.paths.analysis_file.exists():
            raise ProjectError("还没有 analysis.json，先执行 analyze")
        return json.loads(self.paths.analysis_file.read_text(encoding="utf-8"))

    def write_prompt(self, text: str) -> Path:
        if not text.strip():
            raise ProjectError("提示词为空")
        self.paths.prompts.mkdir(parents=True, exist_ok=True)
        version = len(self.paths.prompt_versions()) + 1
        path = self.paths.prompt_file(version)
        if path.exists():  # 防御：版本号冲突
            version += 1
            path = self.paths.prompt_file(version)
        path.write_text(text, encoding="utf-8")
        self.logger.event("director", "prompt", version=version, path=str(path))
        if STAGE_INDEX[self.stage] < STAGE_INDEX[Stage.PROMPT_READY]:
            self.state.advance(Stage.PROMPT_READY, reason=f"提示词 v{version}")
        self.save_state()
        return path

    def latest_prompt(self) -> Path:
        versions = self.paths.prompt_versions()
        if not versions:
            raise ProjectError("还没有任何提示词，先执行 prompt")
        return versions[-1]

    # ------------------------------------------------------------------ 预览

    def next_preview_version(self) -> int:
        return len(self.paths.preview_versions()) + 1

    def register_preview(self, image: str | Path, *, move: bool = False) -> Path:
        self.paths.previews.mkdir(parents=True, exist_ok=True)
        src = Path(image)
        if not src.exists():
            raise ProjectError(f"预览图不存在：{src}")
        version = self.next_preview_version()
        target = self.paths.preview_file(version)
        while target.exists():
            version += 1
            target = self.paths.preview_file(version)
        if move:
            shutil.move(str(src), target)
        else:
            shutil.copy2(src, target)
        self.logger.event("preview", "register", version=version, path=str(target), sha256=sha256_file(target))
        if STAGE_INDEX[self.stage] < STAGE_INDEX[Stage.PREVIEW_READY]:
            self.state.advance(Stage.PREVIEW_READY, reason=f"预览 v{version}")
        self.save_state()
        return target

    def latest_preview(self) -> Path:
        versions = self.paths.preview_versions()
        if not versions:
            raise ProjectError("还没有预览图，先执行 preview")
        return versions[-1]

    # ------------------------------------------------------------------ 审批：预览

    def approve_preview(self, image: str | Path | None = None, *, note: str = "") -> Approval:
        """把某张预览提升为 final/approved.png 并记录审批。

        如果项目已经越过 PREVIEW_APPROVED（例如已经开始分层），重新审批会把
        状态回退到 PREVIEW_APPROVED，并按规则作废 layers 审批。
        """
        source = Path(image) if image else self.latest_preview()
        if not source.exists():
            raise ProjectError(f"待批准的预览图不存在：{source}")
        self.paths.final.mkdir(parents=True, exist_ok=True)
        # 已经是同一张就跳过复制，保持哈希稳定
        same = self.paths.approved_image.exists() and sha256_file(self.paths.approved_image) == sha256_file(source)
        if not same:
            shutil.copy2(source, self.paths.approved_image)
        digest = sha256_file(self.paths.approved_image)

        if STAGE_INDEX[self.stage] > STAGE_INDEX[Stage.PREVIEW_APPROVED]:
            if self.state.approval_is_current(PREVIEW, "final/approved.png", digest):
                self.logger.debug("approval", "preview", note="同一张图重复确认，状态不变")
                return self.state.approval(PREVIEW)  # type: ignore[return-value]
            self.state.rewind(Stage.PREVIEW_APPROVED, reason="重新确认预览，旧分层审批作废")
        elif self.stage is Stage.INIT:
            raise StateError("项目还没进入预览阶段，不能确认预览")

        appr = self.state.record_approval(PREVIEW, "final/approved.png", digest, note=note)
        if self.stage is not Stage.PREVIEW_APPROVED:
            self.state.advance(Stage.PREVIEW_APPROVED, reason="用户确认预览")
        self.save_state()
        self.logger.event("approval", "preview", artifact=appr.artifact, sha256=digest, note=note)
        return appr

    def require_preview_approved(self) -> Approval:
        """闸门 1：没有有效的预览审批，禁止生成最终图层。"""
        path = self.paths.approved_image
        if not path.exists():
            raise ApprovalError("还没有 final/approved.png：先确认预览（approve-preview）")
        digest = sha256_file(path)
        appr = self.state.require_approval(PREVIEW, "final/approved.png", digest)
        self.logger.debug("gate", "preview_approved", sha256=digest)
        return appr

    # ------------------------------------------------------------------ 审批：分层

    def layers_digest(self) -> str:
        """图层审批绑定的组合哈希：manifest + 全部层文件。"""
        manifest = self.paths.manifest_file
        if not manifest.exists():
            raise ApprovalError(f"缺少 {manifest.name}，先执行 layers 生成")
        files = [manifest, *sorted(self.paths.layers.glob("*.png")), *sorted(self.paths.layers.glob("*.svg"))]
        if len(files) <= 1:
            raise ApprovalError("layers 目录里没有图层文件")
        return sha256_of_paths(files)

    def approve_layers(self, *, note: str = "") -> Approval:
        self.require_preview_approved()
        digest = self.layers_digest()
        if STAGE_INDEX[self.stage] > STAGE_INDEX[Stage.LAYERS_APPROVED]:
            if self.state.approval_is_current(LAYERS, "layers/layer_manifest.json", digest):
                self.logger.debug("approval", "layers", note="同一份分层重复确认，状态不变")
                return self.state.approval(LAYERS)  # type: ignore[return-value]
            self.state.rewind(Stage.LAYERS_APPROVED, reason="重新确认分层，旧 EDA 状态作废")
        if STAGE_INDEX[self.stage] < STAGE_INDEX[Stage.LAYERS_READY]:
            raise StateError(f"当前阶段 {self.stage.value} 还没生成图层，不能确认分层")
        appr = self.state.record_approval(LAYERS, "layers/layer_manifest.json", digest, note=note)
        if self.stage is not Stage.LAYERS_APPROVED:
            self.state.advance(Stage.LAYERS_APPROVED, reason="用户确认分层")
        self.save_state()
        self.logger.event("approval", "layers", artifact=appr.artifact, sha256=digest, note=note)
        return appr

    def require_layers_approved(self) -> Approval:
        """闸门 2：没有有效的分层审批（或层文件已变），禁止写入 EDA。"""
        digest = self.layers_digest()
        appr = self.state.require_approval(LAYERS, "layers/layer_manifest.json", digest)
        self.logger.debug("gate", "layers_approved", sha256=digest)
        return appr

    # ------------------------------------------------------------------ 阶段辅助

    def mark_stage(self, target: Stage, *, reason: str = "") -> None:
        if STAGE_INDEX[target] > STAGE_INDEX[self.stage]:
            self.state.advance(target, reason=reason)
            self.save_state()

    def require_stage_at_least(self, target: Stage) -> None:
        if STAGE_INDEX[self.stage] < STAGE_INDEX[target]:
            raise StateError(
                f"当前阶段 {self.stage.value}，至少需要 {target.value}（{reason_text(target)}）"
            )

    def read_manifest(self) -> dict[str, Any]:
        if not self.paths.manifest_file.exists():
            raise ProjectError("还没有 layer_manifest.json，先执行 layers 生成")
        return json.loads(self.paths.manifest_file.read_text(encoding="utf-8"))


def reason_text(stage: Stage) -> str:
    from .state import STAGE_DESCRIPTIONS

    return STAGE_DESCRIPTIONS[stage]


# ---------------------------------------------------------------------- 仓库级工具


def list_projects(config: Config) -> list[Path]:
    root = config.workspace_root
    if not root.exists():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "project_state.json").exists())


def next_project_id(config: Config) -> str:
    existing = [p.name for p in list_projects(config)]
    nums = [int(re.sub(r"\D", "", n) or 0) for n in existing]
    return f"project_{(max(nums) + 1 if nums else 1):03d}"


def resolve_project(config: Config, name: str | None = None) -> Path:
    """把 ``--project`` 解析成目录。``-`` / 省略 = 仓库里最新的项目。"""
    projects = list_projects(config)
    if name in (None, "", "-", "latest"):
        if not projects:
            raise ProjectError(f"{config.workspace_root} 下还没有任何项目，先跑 `pcb-art init`")
        return projects[-1]
    raw = Path(name)
    candidates = [raw] if raw.is_absolute() else [config.workspace_root / name, Path.cwd() / name]
    for c in candidates:
        if (c / "project_state.json").exists():
            return c.resolve()
    raise ProjectError(f"找不到项目 {name!r}（已查：{[str(c) for c in candidates]}）")


def iter_project_files(project: Project) -> Iterable[Path]:
    for p in sorted(project.paths.root.rglob("*")):
        if p.is_file() and p.name != "project_state.json":
            yield p
