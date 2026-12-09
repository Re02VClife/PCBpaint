"""配置加载。

单一来源：仓库根目录的 ``config.yaml``。所有模块通过
``Config.load()`` 取得配置，不要各自读环境变量或硬编码路径。
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError

REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_CONFIG_PATH = REPO_ROOT / "config.yaml"


@dataclass
class ComfyConfig:
    base_url: str = "http://127.0.0.1:8188"
    timeout: float = 900.0
    poll_interval: float = 2.0
    edit_workflow: Path = field(default=Path("workflows/qwen_image_edit_api.json"))
    finalize_workflow: Path = field(default=Path("workflows/qwen_image_finalize_api.json"))
    node_mapping: Path = field(default=Path("workflows/node_mapping.json"))


@dataclass
class ImageConfig:
    preview_max_pixels: int = 1_000_000
    final_max_pixels: int = 2_000_000
    preserve_original: bool = True


@dataclass
class BoardConfig:
    width_mm: float = 54.0
    height_mm: float = 86.0
    dpi: int = 300
    units: str = "mil"
    origin: str = "top_left"

    @property
    def width_px(self) -> int:
        return round(self.width_mm / 25.4 * self.dpi)

    @property
    def height_px(self) -> int:
        return round(self.height_mm / 25.4 * self.dpi)

    @property
    def aspect(self) -> float:
        return self.width_mm / self.height_mm


@dataclass
class PaletteConfig:
    """四个视觉语义色。键名会被 layer_mapper 映射到制造层。"""

    white: str = "#F5F3ED"
    red_purple: str = "#A34A82"
    black_purple: str = "#292333"
    gold: str = "#D9A43B"

    def as_dict(self) -> dict[str, str]:
        return {
            "white": self.white,
            "red_purple": self.red_purple,
            "black_purple": self.black_purple,
            "gold": self.gold,
        }


@dataclass
class QuantizeConfig:
    """Lab 量化参数。"""

    # 到最近调色板颜色的 Lab 距离超过该值，视为抗锯齿/杂色像素，
    # 交给边界归属规则处理而不是直接归类。
    max_distance: float = 45.0
    # 边缘归属：True 时用最近邻多数投票替换不确定像素。
    boundary_majority: bool = True
    boundary_window: int = 3


@dataclass
class TextureConfig:
    """网点/排线纹理。"""

    enabled: bool = True
    # 网点间隙（mm）。低于制造能力会导致丝印糊死。
    halftone_pitch_mm: float = 1.2
    halftone_dot_mm: float = 0.5
    # 施加纹理的目标层（视觉键名）。
    layers: tuple[str, ...] = ("black_purple", "red_purple")


@dataclass
class ValidationConfig:
    """制造规则。数值单位 mm，全部可在 config 覆盖。"""

    min_feature_mm: float = 0.25    # 最小线宽/特征
    min_gap_mm: float = 0.20        # 最小间隙
    min_island_mm2: float = 0.50    # 最小孤立铜/丝印面积
    max_fragments: int = 30000      # 连通块**提示线**（只提示不阻断，见 Gate A）


@dataclass
class ManufacturingConfig:
    """V1.1 Gate D：可制造性闸门的数值判据。

    这些不是"建议值"，是闸门阈值——不达标就必须 FAIL 或 WAIVED，
    不允许靠"看着还行"通过。数值来源见 docs/PCB-Art-Automation-V1.1。
    """

    #: 板边到铜的最小距离（mm）。JLCPCB 两层板能力值。
    copper_edge_clearance_mm: float = 0.30
    #: 最小特征（mil）。5 mil = 0.127 mm。
    min_feature_mil: float = 5.0
    #: 窄于最小特征的部分，按面积算不得超出的比例（0.01 = 1%）。
    max_narrow_area_ratio: float = 0.01
    #: 边界策略：留安全边 / 非铜出血 / 制造豁免 / 未选择。
    #: 未选择时 Gate D 结果为 UNKNOWN，不允许通过。
    edge_strategy: str = "require_explicit_choice"
    #: 书面豁免说明（edge_strategy = manufacturing_waiver 时必填）
    waiver_note: str = ""

    @property
    def min_feature_mm(self) -> float:
        return self.min_feature_mil * 25.4 / 1000.0


@dataclass
class GateConfig:
    """V1.1 Gate A-D 的通用阈值。"""

    #: Gate A：每层覆盖率相对"理想四色"基准的偏差上限（百分点）
    max_coverage_deviation_pp: float = 3.0
    #: Gate A：纹理适用区域的实心保留比例下限
    min_texture_solid_retention: float = 0.60
    #: Gate C：Gerber 坐标落在板框内的容差（mm）
    gerber_bbox_tolerance_mm: float = 0.01


@dataclass
class EdaConfig:
    provider: str = "easyeda-agent"
    document_strategy: str = "new"
    drawing_mode: str = "batch"
    dry_run_required: bool = True
    readback_required: bool = True
    save_required: bool = True
    reload_required: bool = True
    allow_debug_js: bool = False
    # 目标工程/文档。默认空 = 由项目级 project.json 指定，CLI 必须显式给出。
    project: str = ""
    document: str = ""
    window: str = ""
    #: V1.1 安全闸门
    transport: str = "easyeda_run_api_gateway"
    require_target_document_id: bool = True
    require_dedicated_art_board: bool = True
    reject_nonempty_board: bool = True
    allow_force_into_nonempty: bool = False
    cleanup_readback_required: bool = True
    idempotency_required: bool = True
    gerber_audit_required: bool = True
    allow_unwrapped_gateway_write: bool = False


@dataclass
class ApprovalConfig:
    require_preview_approval: bool = True
    require_layer_approval: bool = True
    require_eda_preflight: bool = True


@dataclass
class Config:
    app_name: str = "pcb-art-automation"
    app_version: str = "1.0.0"
    language: str = "zh-CN"
    workspace_root: Path = field(default=Path("projects"))
    logs_root: Path = field(default=Path("logs"))
    comfy: ComfyConfig = field(default_factory=ComfyConfig)
    image: ImageConfig = field(default_factory=ImageConfig)
    board: BoardConfig = field(default_factory=BoardConfig)
    palette: PaletteConfig = field(default_factory=PaletteConfig)
    quantize: QuantizeConfig = field(default_factory=QuantizeConfig)
    texture: TextureConfig = field(default_factory=TextureConfig)
    validation: ValidationConfig = field(default_factory=ValidationConfig)
    manufacturing: ManufacturingConfig = field(default_factory=ManufacturingConfig)
    gates: GateConfig = field(default_factory=GateConfig)
    eda: EdaConfig = field(default_factory=EdaConfig)
    approval: ApprovalConfig = field(default_factory=ApprovalConfig)
    #: 图像流水线档位（来自 config.yaml 的 pipeline 段）
    pipeline_style: str = "flat"
    pipeline_tonal_screen: bool = True
    #: 白色丝印层网点分级的实心占比（1~98）。22 = 旧行为（纸感），92 ≈ 平涂。
    pipeline_silk_solid_pct: float = 22.0
    pipeline_copper_min_island_mm2: float = 0.1
    pipeline_min_line_mm: float = 0.35
    pipeline_outline_inset_mm: float = 0.16
    source_path: Path | None = None

    # ---- 加载 ----

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Config":
        p = Path(path) if path else DEFAULT_CONFIG_PATH
        if not p.is_absolute():
            p = (Path.cwd() / p).resolve()
        if not p.exists():
            raise ConfigError(f"配置文件不存在：{p}")
        try:
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:  # pragma: no cover - 由测试覆盖
            raise ConfigError(f"配置文件不是合法 YAML：{p}（{exc}）") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"配置文件顶层必须是映射：{p}")
        cfg = cls._from_mapping(raw)
        cfg.source_path = p
        cfg._resolve_paths(p.parent)
        cfg._validate()
        return cfg

    @classmethod
    def _from_mapping(cls, raw: dict[str, Any]) -> "Config":
        app = raw.get("app") or {}
        workspace = raw.get("workspace") or {}
        comfy = raw.get("comfyui") or {}
        image = raw.get("image") or {}
        board = raw.get("board") or {}
        eda = raw.get("eda") or {}
        approval = raw.get("approval") or {}
        texture = raw.get("texture") or {}
        quantize = raw.get("quantize") or {}
        validation = raw.get("validation") or {}
        palette = raw.get("palette") or {}

        workflows = comfy.get("workflows") or {}

        return cls(
            app_name=app.get("name", "pcb-art-automation"),
            app_version=app.get("version", "1.0.0"),
            language=app.get("language", "zh-CN"),
            workspace_root=Path(workspace.get("root", "./projects")),
            logs_root=Path(workspace.get("logs", "./logs")),
            comfy=ComfyConfig(
                base_url=comfy.get("base_url", "http://127.0.0.1:8188"),
                timeout=float(comfy.get("timeout", 900)),
                poll_interval=float(comfy.get("poll_interval", 2)),
                edit_workflow=Path(workflows.get("edit", "workflows/qwen_image_edit_api.json")),
                finalize_workflow=Path(workflows.get("finalize", "workflows/qwen_image_finalize_api.json")),
                node_mapping=Path(comfy.get("node_mapping", "workflows/node_mapping.json")),
            ),
            image=ImageConfig(
                preview_max_pixels=int(image.get("preview_max_pixels", 1_000_000)),
                final_max_pixels=int(image.get("final_max_pixels", 2_000_000)),
                preserve_original=bool(image.get("preserve_original", True)),
            ),
            board=BoardConfig(
                width_mm=float(board.get("width_mm", 54)),
                height_mm=float(board.get("height_mm", 86)),
                dpi=int(board.get("dpi", 300)),
                units=board.get("units", "mil"),
                origin=board.get("origin", "top_left"),
            ),
            palette=PaletteConfig(
                white=palette.get("white", "#F5F3ED"),
                red_purple=palette.get("red_purple", "#A34A82"),
                black_purple=palette.get("black_purple", "#292333"),
                gold=palette.get("gold", "#D9A43B"),
            ),
            quantize=QuantizeConfig(
                max_distance=float(quantize.get("max_distance", 45)),
                boundary_majority=bool(quantize.get("boundary_majority", True)),
                boundary_window=int(quantize.get("boundary_window", 3)),
            ),
            texture=TextureConfig(
                enabled=bool(texture.get("enabled", True)),
                halftone_pitch_mm=float(texture.get("halftone_pitch_mm", 1.2)),
                halftone_dot_mm=float(texture.get("halftone_dot_mm", 0.5)),
                layers=tuple(texture.get("layers", ("black_purple", "red_purple"))),
            ),
            validation=ValidationConfig(
                min_feature_mm=float(validation.get("min_feature_mm", 0.25)),
                min_gap_mm=float(validation.get("min_gap_mm", 0.20)),
                min_island_mm2=float(validation.get("min_island_mm2", 0.50)),
                max_fragments=int(validation.get("max_fragments", 30000)),
            ),
            eda=EdaConfig(
                provider=eda.get("provider", "easyeda-agent"),
                document_strategy=eda.get("document_strategy", "new"),
                drawing_mode=eda.get("drawing_mode", "batch"),
                dry_run_required=bool(eda.get("dry_run_required", True)),
                readback_required=bool(eda.get("readback_required", True)),
                save_required=bool(eda.get("save_required", True)),
                reload_required=bool(eda.get("reload_required", True)),
                allow_debug_js=bool(eda.get("allow_debug_js", False)),
                project=eda.get("project", "") or "",
                document=eda.get("document", "") or "",
                window=eda.get("window", "") or "",
                transport=eda.get("transport", "easyeda_run_api_gateway"),
                require_target_document_id=bool(eda.get("require_target_document_id", True)),
                require_dedicated_art_board=bool(eda.get("require_dedicated_art_board", True)),
                reject_nonempty_board=bool(eda.get("reject_nonempty_board", True)),
                allow_force_into_nonempty=bool(eda.get("allow_force_into_nonempty", False)),
                cleanup_readback_required=bool(eda.get("cleanup_readback_required", True)),
                idempotency_required=bool(eda.get("idempotency_required", True)),
                gerber_audit_required=bool(eda.get("gerber_audit_required", True)),
                allow_unwrapped_gateway_write=bool(eda.get("allow_unwrapped_gateway_write", False)),
            ),
            manufacturing=ManufacturingConfig(
                copper_edge_clearance_mm=float(board.get("copper_edge_clearance_mm", 0.30)),
                min_feature_mil=float(board.get("min_feature_mil", 5.0)),
                max_narrow_area_ratio=float(board.get("max_narrow_area_ratio", 0.01)),
                edge_strategy=board.get("edge_strategy", "require_explicit_choice"),
                waiver_note=board.get("waiver_note", "") or "",
            ),
            gates=GateConfig(
                max_coverage_deviation_pp=float(image.get("max_coverage_deviation_pp", 3.0)),
                min_texture_solid_retention=float(
                    image.get("min_texture_solid_retention", 0.60)
                ),
                gerber_bbox_tolerance_mm=float(
                    (raw.get("gates") or {}).get("gerber_bbox_tolerance_mm", 0.01)
                ),
            ),
            pipeline_style=(raw.get("pipeline") or {}).get("style", "flat"),
            pipeline_tonal_screen=bool((raw.get("pipeline") or {}).get("tonal_screen", True)),
            pipeline_silk_solid_pct=float(
                (raw.get("pipeline") or {}).get("silk_solid_pct", 22.0)
            ),
            pipeline_copper_min_island_mm2=float(
                (raw.get("pipeline") or {}).get("copper_min_island_mm2", 0.1)
            ),
            pipeline_min_line_mm=float((raw.get("pipeline") or {}).get("min_line_mm", 0.35)),
            pipeline_outline_inset_mm=float(
                (raw.get("pipeline") or {}).get("outline_inset_mm", 0.16)
            ),
            approval=ApprovalConfig(
                require_preview_approval=bool(approval.get("require_preview_approval", True)),
                require_layer_approval=bool(approval.get("require_layer_approval", True)),
                require_eda_preflight=bool(approval.get("require_eda_preflight", True)),
            ),
        )

    def _resolve_paths(self, base: Path) -> None:
        self.workspace_root = _resolve(base, self.workspace_root)
        self.logs_root = _resolve(base, self.logs_root)
        self.comfy.edit_workflow = _resolve(base, self.comfy.edit_workflow)
        self.comfy.finalize_workflow = _resolve(base, self.comfy.finalize_workflow)
        self.comfy.node_mapping = _resolve(base, self.comfy.node_mapping)

    def _validate(self) -> None:
        if self.board.width_mm <= 0 or self.board.height_mm <= 0:
            raise ConfigError("board.width_mm / height_mm 必须为正数")
        if self.board.dpi <= 0:
            raise ConfigError("board.dpi 必须为正数")
        if self.board.units not in {"mil", "mm"}:
            raise ConfigError(f"board.units 只支持 mil / mm，收到 {self.board.units!r}")
        if self.board.origin != "top_left":
            raise ConfigError("目前只支持 board.origin = top_left")
        if self.eda.allow_debug_js:
            raise ConfigError("eda.allow_debug_js 必须为 false：本项目禁止任意 JS 执行")
        for key, value in self.palette.as_dict().items():
            if not (isinstance(value, str) and value.startswith("#") and len(value) == 7):
                raise ConfigError(f"palette.{key} 必须是 #RRGGBB，收到 {value!r}")
        if self.texture.halftone_dot_mm > self.texture.halftone_pitch_mm:
            raise ConfigError("texture.halftone_dot_mm 不能大于 halftone_pitch_mm")

    # ---- 便捷 ----

    def mm_to_px(self, mm: float) -> float:
        return mm / 25.4 * self.board.dpi

    def px_to_mm(self, px: float) -> float:
        return px / self.board.dpi * 25.4

    def px_to_mil(self, px: float) -> float:
        return px / self.board.dpi * 1000.0

    def mil_to_px(self, mil: float) -> float:
        return mil / 1000.0 * self.board.dpi

    def to_dict(self) -> dict[str, Any]:
        out = dataclasses.asdict(self)
        out["source_path"] = str(self.source_path) if self.source_path else None
        return out


def _resolve(base: Path, p: Path) -> Path:
    return p if p.is_absolute() else (base / p).resolve()


def load_config(path: str | Path | None = None) -> Config:
    return Config.load(path)
