"""状态机、审批闸门与项目生命周期的测试。

这些测试保护的是项目最核心的安全性质：
**没有有效审批就不能往下走，产物一变审批立刻失效。**
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from pcb_art.config import Config, load_config
from pcb_art.errors import ApprovalError, ProjectError, StateError
from pcb_art.hashing import sha256_file
from pcb_art.project import Project, next_project_id, resolve_project
from pcb_art.state import LAYERS, PREVIEW, STAGE_ORDER, ProjectState, Stage


# --------------------------------------------------------------------------


@pytest.fixture()
def config(tmp_path: Path) -> Config:
    cfg = load_config(Path(__file__).resolve().parent.parent / "config.yaml")
    cfg.workspace_root = tmp_path / "projects"
    cfg.logs_root = tmp_path / "logs"
    cfg.workspace_root.mkdir(parents=True, exist_ok=True)
    return cfg


def _png(path: Path, color=(255, 0, 0), size=(32, 48)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


# -------------------------------------------------------------------------- 状态机


def test_stage_order_is_monotonic() -> None:
    assert STAGE_ORDER[0] is Stage.INIT
    assert STAGE_ORDER[-1] is Stage.DELIVERED
    assert len(set(STAGE_ORDER)) == len(STAGE_ORDER)


def test_advance_forward_only() -> None:
    st = ProjectState.new("project_001")
    st.advance(Stage.ANALYZED)
    assert st.stage is Stage.ANALYZED
    with pytest.raises(StateError):
        st.advance(Stage.INIT)


def test_advance_cannot_advance_to_self() -> None:
    st = ProjectState.new("project_001")
    with pytest.raises(StateError):
        st.advance(Stage.INIT)


def test_rewind_drops_later_approvals() -> None:
    st = ProjectState.new("project_001")
    st.advance(Stage.PREVIEW_READY)
    st.advance(Stage.PREVIEW_APPROVED)
    st.record_approval(PREVIEW, "final/approved.png", "a" * 64)
    st.advance(Stage.LAYERS_READY)
    st.advance(Stage.LAYERS_APPROVED)
    st.record_approval(LAYERS, "layers/layer_manifest.json", "b" * 64)

    st.rewind(Stage.PREVIEW_READY, reason="用户要改图")
    assert st.stage is Stage.PREVIEW_READY
    # 两个审批都发生在 PREVIEW_READY 之后，应该全部作废
    assert st.approvals == {}


def test_rewind_rejects_forward_target() -> None:
    st = ProjectState.new("project_001")
    st.advance(Stage.ANALYZED)
    with pytest.raises(StateError):
        st.rewind(Stage.PREVIEW_READY)


def test_history_records_transitions() -> None:
    st = ProjectState.new("project_001")
    st.advance(Stage.ANALYZED, reason="测试")
    events = [h["event"] for h in st.history]
    assert events[0] == "created"
    assert "advance" in events
    assert st.history[-1]["reason"] == "测试"


# -------------------------------------------------------------------------- 审批哈希绑定


def test_approval_requires_valid_sha() -> None:
    st = ProjectState.new("project_001")
    with pytest.raises(ApprovalError):
        st.record_approval(PREVIEW, "final/approved.png", "not-a-sha")
    with pytest.raises(StateError):
        st.record_approval("bogus", "x", "a" * 64)


def test_approval_is_current_tracks_hash() -> None:
    st = ProjectState.new("project_001")
    st.record_approval(PREVIEW, "final/approved.png", "a" * 64)
    assert st.approval_is_current(PREVIEW, "final/approved.png", "a" * 64)
    assert not st.approval_is_current(PREVIEW, "final/approved.png", "c" * 64)
    assert not st.approval_is_current(PREVIEW, "other.png", "a" * 64)
    assert not st.approval_is_current(LAYERS, "final/approved.png", "a" * 64)


def test_require_approval_messages_are_actionable() -> None:
    st = ProjectState.new("project_001")
    with pytest.raises(ApprovalError) as exc:
        st.require_approval(PREVIEW, "final/approved.png", "a" * 64)
    assert "final/approved.png" in str(exc.value) or "审批" in str(exc.value)
    st.record_approval(PREVIEW, "final/approved.png", "a" * 64)
    with pytest.raises(ApprovalError) as exc2:
        st.require_approval(PREVIEW, "final/approved.png", "b" * 64)
    assert "SHA256" in str(exc2.value)


def test_state_roundtrip(tmp_path: Path) -> None:
    st = ProjectState.new("project_007")
    st.advance(Stage.PREVIEW_READY)
    st.record_approval(PREVIEW, "final/approved.png", "d" * 64, note="ok")
    path = tmp_path / "state.json"
    st.save(path)

    loaded = ProjectState.load(path)
    assert loaded.project_id == "project_007"
    assert loaded.stage is Stage.PREVIEW_READY
    assert loaded.approval(PREVIEW).sha256 == "d" * 64
    assert loaded.approval(PREVIEW).note == "ok"


def test_saved_state_is_utf8_json(tmp_path: Path) -> None:
    st = ProjectState.new("project_001")
    st.note = "中文备注"
    p = st.save(tmp_path / "s.json")
    raw = p.read_text(encoding="utf-8")
    assert "中文备注" in raw
    assert json.loads(raw)["project_id"] == "project_001"


# -------------------------------------------------------------------------- 项目生命周期


def test_create_project_builds_layout(config: Config) -> None:
    root = config.workspace_root / "project_001"
    proj = Project.create(root, config, project_id="project_001")
    assert proj.stage is Stage.INIT
    for d in (proj.paths.source, proj.paths.prompts, proj.paths.previews,
              proj.paths.final, proj.paths.layers, proj.paths.eda):
        assert d.is_dir(), d
    assert proj.paths.state_file.exists()


def test_create_refuses_non_empty_dir(config: Config) -> None:
    root = config.workspace_root / "project_001"
    root.mkdir(parents=True)
    (root / "junk.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ProjectError):
        Project.create(root, config, project_id="project_001")


def test_create_rejects_bad_id(config: Config) -> None:
    with pytest.raises(ProjectError):
        Project.create(config.workspace_root / "abc", config, project_id="abc")


def test_import_source_never_overwrites(config: Config, tmp_path: Path) -> None:
    proj = Project.create(config.workspace_root / "project_001", config, project_id="project_001")
    a = _png(tmp_path / "a.png", (255, 0, 0))
    b = _png(tmp_path / "b.png", (0, 255, 0))

    first = proj.import_source(a)
    assert sha256_file(first) == sha256_file(a)

    # 同一张图重复导入 → 复用，不产生新文件
    again = proj.import_source(a)
    assert again == first

    # 不同的图 → 另存，绝不覆盖
    second = proj.import_source(b)
    assert second != first
    assert sha256_file(first) == sha256_file(a)
    assert sha256_file(second) == sha256_file(b)
    assert len(list(proj.paths.source.glob("*.png"))) == 2


def test_stage_progression_through_preview(config: Config, tmp_path: Path) -> None:
    proj = Project.create(config.workspace_root / "project_001", config, project_id="project_001")
    assert proj.stage is Stage.INIT

    proj.import_source(_png(tmp_path / "src.png"))
    proj.write_analysis({"subject": ["test"]})
    assert proj.stage is Stage.ANALYZED

    proj.write_prompt("PCB artwork")
    assert proj.stage is Stage.PROMPT_READY

    proj.register_preview(_png(tmp_path / "p1.png"))
    assert proj.stage is Stage.PREVIEW_READY

    appr = proj.approve_preview()
    assert proj.stage is Stage.PREVIEW_APPROVED
    assert appr.artifact == "final/approved.png"
    assert sha256_file(proj.paths.approved_image) == appr.sha256


def test_layers_command_requires_preview_approval(config: Config, tmp_path: Path) -> None:
    proj = Project.create(config.workspace_root / "project_001", config, project_id="project_001")
    proj.import_source(_png(tmp_path / "src.png"))
    proj.write_analysis({})
    proj.write_prompt("x")
    proj.register_preview(_png(tmp_path / "p.png"))
    with pytest.raises(ApprovalError):
        proj.require_preview_approved()


def test_preview_approval_invalid_after_image_change(config: Config, tmp_path: Path) -> None:
    proj = Project.create(config.workspace_root / "project_001", config, project_id="project_001")
    proj.import_source(_png(tmp_path / "src.png"))
    proj.write_analysis({})
    proj.write_prompt("x")
    proj.register_preview(_png(tmp_path / "p1.png", (255, 0, 0)))
    proj.approve_preview()
    proj.require_preview_approved()  # 通过

    # 用户偷偷改了 approved.png
    _png(proj.paths.approved_image, (0, 0, 255))
    with pytest.raises(ApprovalError):
        proj.require_preview_approved()


def test_approve_layers_gate(config: Config, tmp_path: Path) -> None:
    proj = Project.create(config.workspace_root / "project_001", config, project_id="project_001")
    proj.import_source(_png(tmp_path / "src.png"))
    proj.write_analysis({})
    proj.write_prompt("x")
    proj.register_preview(_png(tmp_path / "p1.png"))
    proj.approve_preview()

    # 还没有 manifest
    with pytest.raises(ApprovalError):
        proj.approve_layers()

    # 造一份假的图层产物
    (proj.paths.layers / "layer_manifest.json").write_text('{"version":"1.0"}', encoding="utf-8")
    _png(proj.paths.layers / "white_silkscreen.png")
    proj.mark_stage(Stage.LAYERS_READY, reason="测试")
    appr = proj.approve_layers()
    assert proj.stage is Stage.LAYERS_APPROVED
    assert appr.artifact == "layers/layer_manifest.json"
    proj.require_layers_approved()

    # 改一个层文件 → 审批立即失效
    _png(proj.paths.layers / "white_silkscreen.png", (1, 2, 3))
    with pytest.raises(ApprovalError):
        proj.require_layers_approved()


def test_reapproving_new_preview_invalidates_layers(config: Config, tmp_path: Path) -> None:
    proj = Project.create(config.workspace_root / "project_001", config, project_id="project_001")
    proj.import_source(_png(tmp_path / "src.png"))
    proj.write_analysis({})
    proj.write_prompt("x")
    proj.register_preview(_png(tmp_path / "p1.png", (255, 0, 0)))
    proj.approve_preview()
    (proj.paths.layers / "layer_manifest.json").write_text("{}", encoding="utf-8")
    _png(proj.paths.layers / "white_silkscreen.png")
    proj.mark_stage(Stage.LAYERS_READY, reason="测试")
    proj.approve_layers()

    # 用户又出了一版新预览并确认 → 分层审批必须失效
    proj.register_preview(_png(tmp_path / "p2.png", (0, 255, 0)))
    proj.approve_preview()
    assert proj.state.approval(LAYERS) is None
    assert proj.stage is Stage.PREVIEW_APPROVED
    with pytest.raises(ApprovalError):
        proj.require_layers_approved()


def test_project_ids_increment(config: Config) -> None:
    assert next_project_id(config) == "project_001"
    Project.create(config.workspace_root / "project_001", config, project_id="project_001")
    assert next_project_id(config) == "project_002"


def test_resolve_project(config: Config) -> None:
    with pytest.raises(ProjectError):
        resolve_project(config, None)
    proj = Project.create(config.workspace_root / "project_001", config, project_id="project_001")
    assert resolve_project(config, "project_001") == proj.paths.root.resolve()
    assert resolve_project(config, None) == proj.paths.root.resolve()
    with pytest.raises(ProjectError):
        resolve_project(config, "nope")


def test_open_or_create_is_idempotent(config: Config) -> None:
    root = config.workspace_root / "project_001"
    first = Project.open_or_create(root, config, project_id="project_001")
    second = Project.open_or_create(root, config)
    assert first.state.project_id == second.state.project_id == "project_001"


def test_logger_writes_jsonl(config: Config, tmp_path: Path) -> None:
    from pcb_art.log import Logger

    log = Logger(tmp_path / "logs", echo=False, name="test")
    log.event("eda", "import_svg", layer="white", ok=True)
    files = list((tmp_path / "logs").glob("*.jsonl"))
    assert len(files) == 1
    rec = json.loads(files[0].read_text(encoding="utf-8").strip())
    assert rec["stage"] == "eda"
    assert rec["detail"]["layer"] == "white"
