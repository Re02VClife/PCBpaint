"""命令行入口。

设计原则：

* CLI 是**唯一**的人工操作面；DSH agent 通过调用这些命令驱动流程，而不是
  自己拼模块调用。这样每一道闸门都在一个地方被检查。
* 任何会写 EDA 的命令都必须经过 ``Project.require_layers_approved()``。
* 出错一律输出中文可读信息并以退出码 2 结束，方便脚本判断。
"""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any, Annotated, Callable

import typer
from rich.console import Console

from .config import Config, load_config
from .errors import ApprovalError, ConfigError, EdaError, PcbArtError, ProjectError
from .hashing import sha256_file
from .log import Logger
from .project import Project, list_projects, next_project_id, resolve_project
from .state import LAYERS, PREVIEW, STAGE_ORDER, Stage

app = typer.Typer(
    name="pcb-art",
    help="PCB Art Automation — 从 AI 视觉创作到 PCB 制造数据。",
    no_args_is_help=True,
    add_completion=False,
)
eda_app = typer.Typer(name="eda", help="嘉立创 EDA 操作（前置检查 / 计划 / dry-run / 执行 / 回读）")
app.add_typer(eda_app, name="eda")

console = Console(highlight=False)

CONFIG_OPT = Annotated[Path | None, typer.Option("--config", "-c", help="配置文件路径，默认仓库根 config.yaml")]
PROJECT_OPT = Annotated[str, typer.Option("--project", "-p", help="项目名或目录；'-' 表示最新项目")]
JSON_OPT = Annotated[bool, typer.Option("--json", help="以 JSON 输出（给 agent / 脚本用）")]


# --------------------------------------------------------------------------
# 基础设施
# --------------------------------------------------------------------------


def _guard(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ApprovalError as exc:
            console.print(f"[bold red]✗ 审批闸门拦下：[/bold red]{exc.message}")
            raise typer.Exit(2) from exc
        except PcbArtError as exc:
            console.print(f"[bold red]✗ {exc.message}[/bold red]")
            if exc.detail:
                console.print(f"[dim]{json.dumps(exc.detail, ensure_ascii=False)}[/dim]")
            raise typer.Exit(2) from exc
        except FileNotFoundError as exc:
            console.print(f"[bold red]✗ 文件不存在：[/bold red]{exc}")
            raise typer.Exit(2) from exc

    return wrapper


def _cfg(path: Path | None) -> Config:
    try:
        return load_config(path)
    except ConfigError as exc:
        console.print(f"[bold red]✗ 配置错误：[/bold red]{exc.message}")
        raise typer.Exit(2) from exc


def _open(config: Config, name: str) -> Project:
    root = resolve_project(config, name)
    return Project.load(root, config)


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        console.print_json(json.dumps(payload, ensure_ascii=False, default=str))
    else:
        for key, value in payload.items():
            console.print(f"  [cyan]{key}[/cyan]: {value}")


# --------------------------------------------------------------------------
# init / status / doctor
# --------------------------------------------------------------------------


@app.command("init")
@_guard
def cmd_init(
    config_path: CONFIG_OPT = None,
    project_id: Annotated[str | None, typer.Option("--id", help="项目 id，默认 project_NNN")] = None,
    note: Annotated[str, typer.Option("--note", help="备注")] = "",
) -> None:
    """在 workspace 下创建一个新项目。"""
    config = _cfg(config_path)
    pid = project_id or next_project_id(config)
    root = config.workspace_root / pid
    proj = Project.create(root, config, project_id=pid, note=note)
    console.print(f"[green]✓ 已创建[/green] {proj.paths.root}")
    console.print(f"  阶段：{proj.stage.value} · {proj.state.snapshot()['stage_description']}")


@app.command("status")
@_guard
def cmd_status(config_path: CONFIG_OPT = None, project: PROJECT_OPT = "-", as_json: JSON_OPT = False) -> None:
    """查看项目状态、审批与产物。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    payload = proj.snapshot()
    if as_json:
        console.print_json(json.dumps(payload, ensure_ascii=False, default=str))
        return
    console.print(f"[bold]{payload['project_id']}[/bold]  [dim]{payload['root']}[/dim]")
    idx = STAGE_ORDER.index(proj.stage)
    for i, stage in enumerate(STAGE_ORDER):
        mark = "▶" if i == idx else ("✓" if i < idx else "·")
        color = "green" if i < idx else ("bold yellow" if i == idx else "dim")
        gate = " 🔒" if stage in {Stage.PREVIEW_APPROVED, Stage.LAYERS_APPROVED} else ""
        console.print(f"  [{color}]{mark} {stage.value:<16}[/{color}] {STAGE_ORDER[i].value and ''}{gate}")
    approvals = payload.get("approvals") or {}
    if approvals:
        console.print("\n[bold]审批[/bold]")
        for kind, info in approvals.items():
            console.print(f"  {kind}: {info['artifact']}  sha256={info['sha256'][:12]}…  {info['approved_at']}")
    else:
        console.print("\n[dim]尚无审批记录[/dim]")
    console.print("\n[bold]产物[/bold]")
    for key in ("has_source", "has_analysis", "has_approved_image", "has_manifest"):
        console.print(f"  {key}: {'✓' if payload.get(key) else '—'}")
    console.print(f"  prompts: {payload.get('prompt_versions')}")
    console.print(f"  previews: {payload.get('preview_versions')}")


@app.command("doctor")
@_guard
def cmd_doctor(config_path: CONFIG_OPT = None, as_json: JSON_OPT = False) -> None:
    """环境自检：配置 / ComfyUI / easyeda daemon。"""
    config = _cfg(config_path)
    result: dict[str, Any] = {"config": {}, "comfy": {}, "eda": {}}

    result["config"] = {
        "source": str(config.source_path),
        "board_mm": [config.board.width_mm, config.board.height_mm],
        "canvas_px": [config.board.width_px, config.board.height_px],
        "dpi": config.board.dpi,
        "workspace": str(config.workspace_root),
        "palette": config.palette.as_dict(),
    }

    try:
        from .comfy_client import ComfyClient

        client = ComfyClient(config, Logger(config.logs_root, echo=False))
        stats = client.health()
        result["comfy"] = {
            "ok": True,
            "version": (stats.get("system") or {}).get("comfyui_version"),
            "device": ((stats.get("devices") or [{}])[0] or {}).get("name"),
        }
    except Exception as exc:  # noqa: BLE001 - doctor 要如实反映任何失败
        result["comfy"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    try:
        from .eda_adapter import EDAAdapter

        adapter = EDAAdapter(config, Logger(config.logs_root, echo=False),
                             project=config.eda.project, document=config.eda.document,
                             window=config.eda.window)
        result["eda"] = adapter.health()
    except Exception as exc:  # noqa: BLE001
        result["eda"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    if as_json:
        console.print_json(json.dumps(result, ensure_ascii=False, default=str))
        return
    console.print("[bold]配置[/bold]")
    _emit(result["config"], False)
    console.print("\n[bold]ComfyUI[/bold]")
    _emit(result["comfy"], False)
    console.print("\n[bold]easyeda[/bold]")
    _emit(result["eda"], False)


# --------------------------------------------------------------------------
# 素材 / 分析 / 提示词
# --------------------------------------------------------------------------


@app.command("source")
@_guard
def cmd_source(
    image: Annotated[Path, typer.Argument(help="用户原图")],
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
) -> None:
    """导入原图（永不覆盖已有原图）。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    dest = proj.import_source(image)
    console.print(f"[green]✓ 原图[/green] {dest}")


@app.command("analyze")
@_guard
def cmd_analyze(
    from_file: Annotated[Path, typer.Argument(help="分析结果 JSON（由 agent 生成）")],
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
) -> None:
    """写入图像分析结果。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    data = json.loads(Path(from_file).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ProjectError("分析结果必须是 JSON 对象")
    dest = proj.write_analysis(data)
    console.print(f"[green]✓ 分析[/green] {dest}")


@app.command("prompt")
@_guard
def cmd_prompt(
    text: Annotated[str | None, typer.Option("--text", help="提示词正文")] = None,
    from_file: Annotated[Path | None, typer.Option("--file", help="从文件读提示词")] = None,
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
) -> None:
    """写入一版提示词（自动编号）。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    if from_file:
        body = Path(from_file).read_text(encoding="utf-8")
    elif text:
        body = text
    else:
        raise ProjectError("必须给 --text 或 --file")
    dest = proj.write_prompt(body)
    console.print(f"[green]✓ 提示词[/green] {dest}")


@app.command("preview")
@_guard
def cmd_preview(
    prompt_file: Annotated[Path | None, typer.Option("--prompt-file", help="提示词文件，默认用最新版")] = None,
    prompt_text: Annotated[str | None, typer.Option("--prompt", help="直接给提示词")] = None,
    reference: Annotated[list[Path] | None, typer.Option("--ref", help="参考图（可多次）")] = None,
    seed: Annotated[int | None, typer.Option("--seed", help="固定 seed")] = None,
    mode: Annotated[str, typer.Option("--mode", help="edit | finalize")] = "edit",
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
) -> None:
    """调用 ComfyUI 生成一张预览并登记版本。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    if prompt_text:
        body = prompt_text
    elif prompt_file:
        body = Path(prompt_file).read_text(encoding="utf-8")
    else:
        body = proj.latest_prompt().read_text(encoding="utf-8")

    refs = list(reference or [])
    if not refs and proj.paths.source.exists():
        refs = sorted(p for p in proj.paths.source.iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"})[:1]

    from .comfy_client import ComfyClient

    client = ComfyClient(config, proj.logger)
    dest = proj.paths.previews / "raw.png"
    result = client.generate(
        prompt=body,
        seed=seed,
        reference_images=refs,
        dest=dest,
        mode=mode,
        max_pixels=config.image.final_max_pixels if mode == "finalize" else config.image.preview_max_pixels,
    )
    registered = proj.register_preview(result.image, move=True)
    console.print(f"[green]✓ 预览[/green] {registered}")
    console.print(f"  seed={result.seed} prompt_id={result.prompt_id} 耗时={result.elapsed_s:.1f}s")
    console.print("[dim]下一步：确认满意后执行 approve-preview[/dim]")


@app.command("approve-preview")
@_guard
def cmd_approve_preview(
    image: Annotated[Path | None, typer.Option("--image", help="指定预览图，默认用最新")] = None,
    note: Annotated[str, typer.Option("--note", help="确认备注")] = "",
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
) -> None:
    """【人工闸门 1】确认预览，提升为 final/approved.png。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    appr = proj.approve_preview(image, note=note)
    console.print(f"[green]✓ 预览已确认[/green] {appr.artifact}  sha256={appr.sha256[:16]}…")


# --------------------------------------------------------------------------
# 分层
# --------------------------------------------------------------------------


@app.command("layers")
@_guard
def cmd_layers(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="只统计不写文件")] = False,
    fit: Annotated[str, typer.Option("--fit", help="cover | contain")] = "cover",
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
    as_json: JSON_OPT = False,
) -> None:
    """【闸门 1 之后】从已确认的图生成 PCB 图层 + Manifest。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    proj.require_preview_approved()

    from .pipeline import PipelineOptions, generate_layers

    options = PipelineOptions.from_config(config, fit_mode=fit)
    manifest = generate_layers(
        proj.paths.approved_image, proj.paths.layers, options,
        logger=proj.logger, dry_run=dry_run,
    )
    if dry_run:
        console.print_json(json.dumps(manifest, ensure_ascii=False, default=str))
        return
    proj.mark_stage(Stage.LAYERS_READY, reason="图层生成完成")
    console.print(f"[green]✓ 图层已生成[/green] {proj.paths.layers}")
    for layer in manifest.get("layers", []):
        eda = layer.get("eda") or {}
        flag = "✓" if eda.get("supported") else "✗"
        console.print(f"  {flag} {layer['name']:<22} {layer['type']:<15} → {eda.get('target')}")
    if as_json:
        console.print_json(json.dumps(manifest, ensure_ascii=False, default=str))
    console.print("[dim]下一步：人工确认分层 → approve-layers[/dim]")


@app.command("approve-layers")
@_guard
def cmd_approve_layers(
    note: Annotated[str, typer.Option("--note", help="确认备注")] = "",
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
) -> None:
    """【人工闸门 2】确认分层结果，允许写入 EDA。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    appr = proj.approve_layers(note=note)
    console.print(f"[green]✓ 分层已确认[/green] {appr.artifact}  sha256={appr.sha256[:16]}…")


# --------------------------------------------------------------------------
# EDA
# --------------------------------------------------------------------------


def _adapter(config: Config, proj: Project):
    from .eda_adapter import EDAAdapter

    return EDAAdapter(
        config, proj.logger,
        project=config.eda.project or proj.state.eda_target.get("project", ""),
        document=config.eda.document or proj.state.eda_target.get("document", ""),
        window=config.eda.window or proj.state.eda_target.get("window", ""),
        # manifest 里只存相对文件名，adapter 需要有地方去解析它们
        out_dir=proj.paths.eda,
    )


@eda_app.command("preflight")
@_guard
def cmd_eda_preflight(config_path: CONFIG_OPT = None, project: PROJECT_OPT = "-") -> None:
    """EDA 前置检查（不写任何东西）。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    manifest = proj.read_manifest()
    result = _adapter(config, proj).preflight(manifest)
    console.print_json(json.dumps(result, ensure_ascii=False, default=str))
    console.print(f"[dim]前置检查结果已由 adapter 写入 {proj.paths.preflight_file}[/dim]")
    if not result.get("ok"):
        raise typer.Exit(2)


@eda_app.command("plan")
@_guard
def cmd_eda_plan(config_path: CONFIG_OPT = None, project: PROJECT_OPT = "-") -> None:
    """生成批量绘制计划（逐层逐块，带唯一 task id）。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    proj.require_layers_approved()
    manifest = proj.read_manifest()
    planner = _adapter(config, proj)
    preflight = planner.preflight(manifest)
    plan = planner.build_plan(manifest, base_dir=proj.paths.layers)
    dest = proj.paths.batch_plan_file
    dest.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    console.print(f"[green]✓ 计划[/green] {dest}  共 {len(plan.get('tasks', []))} 个任务")
    for task in plan.get("tasks", []):
        console.print(f"  {task['task_id']} {task['layer']:<24} → {task['manufacturing_target']}")
    for item in plan.get("unsupported", []):
        console.print(f"  [yellow]✗ 不支持[/yellow] {item['layer']}: {item['reason']}")


@eda_app.command("dry-run")
@_guard
def cmd_eda_dry_run(config_path: CONFIG_OPT = None, project: PROJECT_OPT = "-") -> None:
    """对每个任务做 dry-run（丝印走 silk-import-svg --dry-run）。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    proj.require_layers_approved()
    if not proj.paths.batch_plan_file.exists():
        raise ProjectError("还没有 batch_plan.json，先跑 `pcb-art eda plan`")
    plan = json.loads(proj.paths.batch_plan_file.read_text(encoding="utf-8"))
    adapter = _adapter(config, proj)
    result = adapter.dry_run(plan)
    console.print_json(json.dumps(result, ensure_ascii=False, default=str))
    if not result.get("ok"):
        raise typer.Exit(2)


@eda_app.command("build")
@_guard
def cmd_eda_build(
    yes: Annotated[bool, typer.Option("--yes", help="确认执行写操作")] = False,
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
) -> None:
    """【闸门 2 之后】执行批量绘制。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    proj.require_layers_approved()
    if not yes:
        raise ProjectError("执行写操作必须显式加 --yes（方案要求：EDA 写入需确认）")
    if not proj.paths.batch_plan_file.exists():
        raise ProjectError("还没有 batch_plan.json，先跑 `pcb-art eda plan`")
    plan = json.loads(proj.paths.batch_plan_file.read_text(encoding="utf-8"))
    adapter = _adapter(config, proj)
    result = adapter.execute(plan)
    proj.paths.execution_log_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    proj.mark_stage(Stage.EDA_BUILDING, reason="开始写入 EDA")
    console.print_json(json.dumps(result, ensure_ascii=False, default=str))
    if not result.get("ok"):
        raise typer.Exit(2)


@eda_app.command("verify")
@_guard
def cmd_eda_verify(config_path: CONFIG_OPT = None, project: PROJECT_OPT = "-") -> None:
    """保存 → Reload → 回读验证。"""
    config = _cfg(config_path)
    proj = _open(config, project)
    proj.require_layers_approved()
    if not proj.paths.batch_plan_file.exists():
        raise ProjectError("还没有 batch_plan.json，先跑 `pcb-art eda plan`")
    plan = json.loads(proj.paths.batch_plan_file.read_text(encoding="utf-8"))
    adapter = _adapter(config, proj)
    save = adapter.save()
    reload_result = adapter.reload()
    readback = adapter.readback()
    verification = adapter.verify(plan, readback)
    payload = {"save": save, "reload": reload_result, "verification": verification, "readback": readback}
    proj.paths.verification_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    console.print_json(json.dumps(payload, ensure_ascii=False, default=str))
    if verification.get("ok"):
        proj.mark_stage(Stage.EDA_VALIDATED, reason="回读验证通过")
        proj.mark_stage(Stage.DELIVERED, reason="交付")
    else:
        raise typer.Exit(2)


@app.command("projects")
@_guard
def cmd_projects(config_path: CONFIG_OPT = None) -> None:
    """列出所有项目。"""
    config = _cfg(config_path)
    projects = list_projects(config)
    if not projects:
        console.print("[dim]还没有项目[/dim]")
        return
    for path in projects:
        try:
            proj = Project.load(path, config)
            console.print(f"  {proj.state.project_id:<16} {proj.stage.value:<18} {path}")
        except PcbArtError as exc:
            console.print(f"  [red]{path.name}[/red] 读取失败：{exc.message}")


# --------------------------------------------------------------------------
# 写板：一条命令把整个项目画进 EasyEDA
# --------------------------------------------------------------------------


@app.command("to-eda")
@_guard
def cmd_to_eda(
    yes: Annotated[bool, typer.Option("--yes", help="确认写板（不写就只是演练）")] = False,
    clear: Annotated[bool, typer.Option("--clear/--append", help="画之前先清空目标层")] = True,
    mask_expand: Annotated[float, typer.Option("--mask-expand", help="阻焊开窗单边外扩（mm）")] = 0.0,
    copper_inset: Annotated[float, typer.Option("--copper-inset", help="铜层向内缩（mm），让铜离板框 ≥0.3mm 用")] = 0.0,
    min_area: Annotated[float, typer.Option("--min-area", help="丢弃小于这个面积的碎片（mm²）")] = 0.02,
    limit: Annotated[int, typer.Option("--limit", help="每层只画前 N 个（调试）")] = 0,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="只解析不写板")] = False,
    gerber_out: Annotated[Path | None, typer.Option("--gerber-out", help="把 Gerber zip 存到这个路径")] = None,
    force_nonempty: Annotated[bool, typer.Option("--force-into-nonempty", help="目标板非空时仍写入（危险，需二次确认）")] = False,
    verify_idempotency: Annotated[bool, typer.Option("--verify-idempotency", help="连写两次并比对计数，证明不叠画")] = False,
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
    as_json: JSON_OPT = False,
) -> None:
    """【闸门 2 之后】把分层 SVG 一次画进 EasyEDA（含阻焊开窗 + 板框）。

    落层：丝印→3、紫→1、金→1+5（层 5 是阻焊**开窗**，金色露铜靠它）、板框→11。
    """
    from .eda_write import ToEdaOptions, to_eda
    from .eda_bridge import BridgeError, EdaBridge, find_bridge
    from .svg_layers import LAYER_TARGETS, load_layer_svg

    config = _cfg(config_path)
    proj = _open(config, project)
    proj.require_layers_approved()

    # 演练模式不需要 bridge，先把几何读出来给人看
    if dry_run:
        rows = []
        for name, targets in LAYER_TARGETS.items():
            svg = proj.paths.layer_svg(name)
            if not svg.exists():
                rows.append({"layer": name, "exists": False})
                continue
            geom = load_layer_svg(svg, name=name, min_area_mm2=min_area, limit=limit)
            rows.append({
                "layer": name,
                "exists": True,
                "targets": list(targets),
                "subpaths": geom.count,
                "dropped": geom.dropped,
                "board_mm": [geom.board_w, geom.board_h],
            })
        if as_json:
            console.print_json(json.dumps(rows, ensure_ascii=False))
        else:
            for row in rows:
                if not row["exists"]:
                    console.print(f"  [yellow]—[/yellow] {row['layer']:<22} 没有 SVG")
                else:
                    tgt = "+".join(str(t) for t in row["targets"])
                    console.print(
                        f"  [green]✓[/green] {row['layer']:<22} → 层 {tgt:<5} "
                        f"{row['subpaths']:>4} 个子路径（丢弃 {row['dropped']}）"
                    )
            console.print("[dim]dry-run，未写板[/dim]")
        return

    if not yes:
        raise ProjectError("写板必须显式加 --yes（EDA 写入需确认）；只想看解析结果用 --dry-run")

    info = find_bridge()
    if info is None:
        raise EdaError(
            "找不到 easyeda-bridge（49620-49629）。先启动 bridge，"
            "并在 EasyEDA 里打开一个 PCB 文档"
        )
    bridge = EdaBridge(port=info.port)

    def _progress(name: str, done: int, total: int, made: int, failed: int) -> None:
        if not as_json:
            console.print(f"    [{done}/{total}] {name}  本次 +{made}（失败 {failed}）")

    opts = ToEdaOptions(
        clear=clear,
        min_area_mm2=min_area,
        limit=limit,
        mask_expand_mm=mask_expand,
        copper_inset_mm=copper_inset,
        force_nonempty=force_nonempty,
        verify_gerber=True,
        gerber_out=gerber_out,
        on_progress=_progress,
    )
    report = to_eda(bridge, proj, opts)
    payload = report.as_dict()

    # V1.1 §8.2：同任务连写两次，计数必须一致（证明不叠画）
    if verify_idempotency:
        from .eda_idempotency import idempotency_signature

        layers = sorted({e["layer_id"] for e in report.layers})
        first = idempotency_signature(bridge, layers)
        payload["cleanup_first"] = report.cleanup
        report2 = to_eda(bridge, proj, opts)
        second = idempotency_signature(bridge, layers)
        payload["idempotency"] = {
            "first": first,
            "second": second,
            "ok": first == second,
            # 第二次才是"有东西要清"的那一次，清理证据取它更有意义
            "second_cleanup": report2.cleanup,
            "second_readback": report2.readback,
        }
        # 闸门看的是"清理能清干净"的证据，用第二次的
        payload["cleanup"] = report2.cleanup
        payload["readback"] = report2.readback
        if first != second:
            payload["ok"] = False
            console.print(f"[red]✗ 幂等性失败[/red] 第一次 {first}，第二次 {second}")
        elif not report2.cleanup.get("ok", True):
            payload["ok"] = False
            console.print("[red]✗ 第二次清理审计未通过[/red]")


    proj.paths.execution_log_file.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    proj.mark_stage(Stage.EDA_BUILDING, reason="to-eda 写板")

    if as_json:
        console.print_json(json.dumps(payload, ensure_ascii=False, default=str))
    else:
        console.print(f"\n[bold]写板完成[/bold] bridge :{report.port}  {report.elapsed_s:.1f}s")
        if report.cleared:
            console.print(f"  清空：{report.cleared}")
        for entry in report.layers:
            console.print(
                f"  层 {entry['layer_id']:>2}  {entry['source']:<22} "
                f"画上 {entry['drawn']:>4} / {entry['subpaths']:>4}"
                + (f"  失败 {entry['failed']}" if entry["failed"] else "")
            )
        if report.bbox:
            console.print(
                f"  板框读回：{report.bbox['width']:.3f} × {report.bbox['height']:.3f} mm"
            )
        if report.gerber:
            console.print(f"  Gerber：{report.gerber.get('size')} 字节")
        for w in report.warnings:
            console.print(f"  [yellow]⚠ {w}[/yellow]")

    if not report.ok:
        raise typer.Exit(3)


# --------------------------------------------------------------------------
# V1.1 目标身份 / 空板安全 / 数值闸门
# --------------------------------------------------------------------------


@eda_app.command("target")
@_guard
def cmd_eda_target(
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
    as_json: JSON_OPT = False,
) -> None:
    """查看当前打开的 PCB 与本项目登记的艺术板是否一致（只读）。"""
    from .eda_bridge import EdaBridge, BridgeError, find_bridge
    from .eda_preflight import inspect_board

    config = _cfg(config_path)
    proj = _open(config, project)
    info = find_bridge()
    if info is None:
        raise EdaError("找不到 easyeda-bridge（49620-49629）")
    inspection = inspect_board(EdaBridge(port=info.port))
    registered = dict(proj.state.eda_target or {})

    payload = {
        "registered": registered,
        "current": inspection.as_dict(),
        "match": (
            bool(registered)
            and registered.get("project_uuid") == inspection.project_uuid
            and registered.get("doc_uuid") == inspection.doc_uuid
        ),
    }
    if as_json:
        console.print_json(json.dumps(payload, ensure_ascii=False, default=str))
        return
    console.print("[bold]当前打开的 PCB[/bold]")
    console.print(f"  工程  {inspection.project_name}  ({inspection.project_uuid})")
    console.print(f"  文档  {inspection.doc_name}  ({inspection.doc_uuid})")
    console.print(f"  业务对象  {inspection.business_breakdown()}  合计 {inspection.business_total}")
    console.print(f"  填充按层  {inspection.fills_by_layer}")
    console.print(f"  折线按层  {inspection.polylines_by_layer}")
    if inspection.outline:
        console.print(f"  板框  {inspection.outline}")
    console.print("\n[bold]本项目登记的专用艺术板[/bold]")
    if registered:
        console.print(f"  {registered.get('project_name')} / {registered.get('doc_name')}")
        console.print(f"  {registered.get('doc_uuid')}  @ {registered.get('registered_at')}")
    else:
        console.print("  [yellow]尚未登记[/yellow]")
    console.print(f"\n一致：{'✓' if payload['match'] else '✗'}")


@eda_app.command("register-target")
@_guard
def cmd_eda_register_target(
    note: Annotated[str, typer.Option("--note", help="登记备注")] = "",
    force: Annotated[bool, typer.Option("--force", help="允许登记非空板（危险）")] = False,
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
) -> None:
    """把当前打开的 PCB 登记为本项目的专用艺术板。"""
    from .eda_bridge import EdaBridge, find_bridge
    from .eda_preflight import inspect_board, register_target

    config = _cfg(config_path)
    proj = _open(config, project)
    info = find_bridge()
    if info is None:
        raise EdaError("找不到 easyeda-bridge（49620-49629）")
    inspection = inspect_board(EdaBridge(port=info.port))
    record = register_target(
        proj, inspection,
        board_mm=(config.board.width_mm, config.board.height_mm),
        note=note,
        require_empty=not force,
    )
    console.print(f"[green]✓ 已登记[/green] {record['project_name']} / {record['doc_name']}")
    console.print(f"  doc_uuid : {record['doc_uuid']}")
    console.print(f"  空板基线 : {record['baseline']}")


@eda_app.command("new-target")
@_guard
def cmd_eda_new_target(
    name: Annotated[str, typer.Option("--name", help="新 PCB 文档名")] = "PCB_ART",
    yes: Annotated[bool, typer.Option("--yes", help="确认创建并登记")] = False,
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
) -> None:
    """在当前工程里新建独立 PCB 文档，并登记为本项目艺术板（V1.1 §3.3 P0）。"""
    from .eda_bridge import EdaBridge, find_bridge
    from .eda_preflight import create_dedicated_pcb, inspect_board, register_target

    if not yes:
        raise ProjectError("新建 PCB 文档会改动工程结构，必须显式加 --yes")
    config = _cfg(config_path)
    proj = _open(config, project)
    info = find_bridge()
    if info is None:
        raise EdaError("找不到 easyeda-bridge（49620-49629）")
    bridge = EdaBridge(port=info.port)

    created = create_dedicated_pcb(bridge, name=name)
    console.print(f"[green]✓ 已新建 PCB[/green] {created}")
    inspection = inspect_board(bridge)
    record = register_target(
        proj, inspection,
        board_mm=(config.board.width_mm, config.board.height_mm),
        note=f"新建专用艺术板：{name}",
    )
    proj.mark_stage(Stage.EDA_TARGET_VERIFIED, reason="已创建并登记专用艺术板")
    console.print(f"[green]✓ 已登记[/green] {record['doc_name']} ({record['doc_uuid']})")
    console.print(f"  阶段：{proj.stage.value}")


def _expected_for_gerber(proj: Any) -> dict:
    """从层 SVG 算出 Gerber 的期望几何（bbox + 子路径数）。"""
    from .gerber_audit import expected_from_svg

    purple = expected_from_svg(proj.paths.layer_svg("purple_top_art"))
    gold = expected_from_svg(proj.paths.layer_svg("gold_exposed_copper"))
    silk = expected_from_svg(proj.paths.layer_svg("white_silkscreen"))

    def union(a: list[float], b: list[float]) -> list[float]:
        return [min(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), max(a[3], b[3])]

    copper_bbox = None
    if purple.get("bbox") and gold.get("bbox"):
        copper_bbox = union(purple["bbox"], gold["bbox"])
    elif purple.get("bbox"):
        copper_bbox = purple["bbox"]
    return {
        "top_copper": {
            "subpaths": int(purple.get("subpaths", 0)) + int(gold.get("subpaths", 0)),
            "bbox": copper_bbox,
        },
        "top_silkscreen": {"subpaths": silk.get("subpaths", 0), "bbox": silk.get("bbox")},
        "top_soldermask": {"subpaths": gold.get("subpaths", 0), "bbox": gold.get("bbox")},
        "gold": {"subpaths": gold.get("subpaths", 0), "bbox": gold.get("bbox")},
    }


@app.command("audit-gerber")
@_guard
def cmd_audit_gerber(
    zip_path: Annotated[Path | None, typer.Option("--zip", help="Gerber zip 路径")] = None,
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
    as_json: JSON_OPT = False,
) -> None:
    """Gate C：逐层解析 Gerber，检查区域数、坐标范围、铜/开窗关系。"""
    from .gerber_audit import audit_gerber, dump_audit

    config = _cfg(config_path)
    proj = _open(config, project)
    target = zip_path or (proj.paths.eda / "gerber_pcb_art.zip")
    if not Path(target).exists():
        raise ProjectError(f"找不到 Gerber：{target}。先用 to-eda --gerber-out 导出")

    audit = audit_gerber(
        Path(target),
        expected=_expected_for_gerber(proj),
        tolerance_mm=config.gates.gerber_bbox_tolerance_mm,
    )
    dest = dump_audit(audit, proj.paths.eda / "gerber_audit.json")
    payload = audit.as_dict()
    if as_json:
        console.print_json(json.dumps(payload, ensure_ascii=False, default=str))
    else:
        console.print(f"[bold]Gerber 审计[/bold] {target}")
        if audit.outline:
            o = audit.outline
            console.print(f"  板框 {o['width']:.3f}×{o['height']:.3f}mm")
        for chk in audit.checks:
            mark = {"PASS": "✓", "FAIL": "✗", "UNKNOWN": "?", "WAIVED": "~"}.get(chk["status"], "?")
            color = {"PASS": "green", "FAIL": "red"}.get(chk["status"], "yellow")
            console.print(f"  [{color}]{mark}[/{color}] {chk['check']:<36} {chk['detail']}")
        console.print(f"\n  总状态：{audit.status}   → {dest}")
    if audit.status != "PASS":
        raise typer.Exit(3)


@app.command("measure")
@_guard
def cmd_measure(
    px_per_mm: Annotated[float, typer.Option("--px-per-mm", help="栅格分辨率")] = 40.0,
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
    as_json: JSON_OPT = False,
) -> None:
    """Gate D 数据源：量各层最小线宽/间隙与窄于 5mil 的面积占比。"""
    from .manufacturing import dump, measure_mask, min_edge_clearance_mm, rasterize_polys
    from .svg_layers import parse_svg_paths

    config = _cfg(config_path)
    proj = _open(config, project)
    min_w = config.manufacturing.min_feature_mm
    measurements = []
    copper_polys: list = []
    board = (config.board.width_mm, config.board.height_mm)

    for name in ("white_silkscreen", "purple_top_art", "gold_exposed_copper"):
        svg = proj.paths.layer_svg(name)
        if not svg.exists():
            continue
        polys, (bw, bh) = parse_svg_paths(svg.read_text(encoding="utf-8"))
        board = (bw, bh)
        mask = rasterize_polys(polys, bw, bh, px_per_mm)
        measurements.append(measure_mask(mask, layer=name, px_per_mm=px_per_mm,
                                        min_width_mm=min_w))
        if name != "white_silkscreen":
            copper_polys.extend(polys)

    edge = min_edge_clearance_mm(copper_polys, *board) if copper_polys else None
    dest = dump(measurements, proj.paths.eda / "manufacturing.json")
    payload = {
        "measurements": [m.as_dict() for m in measurements],
        "copper_edge_clearance_mm": None if edge is None else round(edge, 4),
        "board_mm": list(board),
        "min_feature_mm": round(min_w, 4),
    }
    (proj.paths.eda / "manufacturing.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if as_json:
        console.print_json(json.dumps(payload, ensure_ascii=False, default=str))
    else:
        console.print(f"[bold]几何测量[/bold]  min_feature={min_w:.4f}mm")
        for m in measurements:
            console.print(
                f"  {m.layer:<22} 覆盖 {m.coverage_pct:>6.2f}%  "
                f"窄面积 {m.narrow_area_ratio*100:>6.3f}%  "
                f"min线宽 {m.min_width_mm}  min间隙 {m.min_gap_mm}"
            )
        console.print(f"  铜到板边最近距离：{'未知' if edge is None else f'{edge:.3f}mm'}")
        console.print(f"  → {dest}")
    return


@app.command("gates")
@_guard
def cmd_gates(
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
    as_json: JSON_OPT = False,
) -> None:
    """汇总 Gate A–D，写出 eda/gates.json 与 reports/final_acceptance.md。"""
    from .gates import (
        GateReport, evaluate_gate_a, evaluate_gate_b,
        evaluate_gate_c, evaluate_gate_d, write_gate_report,
    )

    config = _cfg(config_path)
    proj = _open(config, project)
    report = GateReport(project_id=proj.state.project_id)

    report.gates["A"] = evaluate_gate_a(proj, config)

    write_rep = {}
    log_file = proj.paths.execution_log_file
    if log_file.exists():
        write_rep = json.loads(log_file.read_text(encoding="utf-8"))
    report.gates["B"] = evaluate_gate_b(write_rep)

    audit_file = proj.paths.eda / "gerber_audit.json"
    report.gates["C"] = evaluate_gate_c(
        json.loads(audit_file.read_text(encoding="utf-8")) if audit_file.exists() else {}
    )

    mfg_file = proj.paths.eda / "manufacturing.json"
    if mfg_file.exists():
        mfg = json.loads(mfg_file.read_text(encoding="utf-8"))
        report.gates["D"] = evaluate_gate_d(
            mfg.get("measurements") or [],
            edge_clearance_mm=mfg.get("copper_edge_clearance_mm"),
            config=config,
        )
    else:
        from .gates import GateResult

        gd = GateResult(name="Gate D · 可制造性")
        gd.add("measurements", "UNKNOWN", "还没有 measure 结果")
        report.gates["D"] = gd

    paths = write_gate_report(report, proj)
    payload = report.as_dict()

    # 闸门结果推进状态机（只前进，不后退；FAIL/UNKNOWN 不推进）
    advanced: list[str] = []
    if report.gates["B"].finalize() == "PASS":
        proj.mark_stage(Stage.EDA_VALIDATED, reason="Gate B 通过")
        advanced.append("EDA_VALIDATED")
    if report.gates["C"].finalize() == "PASS":
        proj.mark_stage(Stage.GERBER_PASS, reason="Gate C 通过")
        advanced.append("GERBER_PASS")
    if report.gates["D"].finalize() in {"PASS", "WAIVED"}:
        proj.mark_stage(Stage.MANUFACTURING_PASS, reason="Gate D 通过/豁免")
        advanced.append("MANUFACTURING_PASS")
    payload["stage_advanced"] = advanced
    payload["stage"] = proj.stage.value

    if as_json:
        console.print_json(json.dumps(payload, ensure_ascii=False, default=str))
    else:
        console.print(f"[bold]验收闸门[/bold] 总状态 = {report.status}")
        for key, gate in report.gates.items():
            console.print(f"\n  {gate.name}  →  {gate.finalize()}")
            for row in gate.rows:
                mark = {"PASS": "✓", "FAIL": "✗", "UNKNOWN": "?", "WAIVED": "~"}.get(row["status"], "?")
                color = {"PASS": "green", "FAIL": "red"}.get(row["status"], "yellow")
                console.print(f"    [{color}]{mark}[/{color}] {row['item']:<34} {row['detail']}")
        console.print(f"\n  报告：{paths['markdown']}")
    if report.status in {"FAIL", "UNKNOWN"}:
        raise typer.Exit(3)


@app.command("risks")
@_guard
def cmd_risks(
    image: Annotated[Path | None, typer.Option("--image", help="要评估的图，默认用已确认的 approved.png")] = None,
    write: Annotated[bool, typer.Option("--write/--no-write", help="把结果与提示词补强写入 prompts/")] = True,
    config_path: CONFIG_OPT = None,
    project: PROJECT_OPT = "-",
    as_json: JSON_OPT = False,
) -> None:
    """四色可做性评估：出图前指出会怎么翻车，并产出提示词补强（不参与闸门）。

    这是"让模型理解图片"的落点之一：把统计出来的风险翻译成**具体的画面约束**，
    交给生图模型去解决，而不是在分层阶段用阈值硬判。
    """
    from .four_color import assess_image, prompt_addendum

    config = _cfg(config_path)
    proj = _open(config, project)
    target = image or proj.paths.approved_image
    if not Path(target).exists():
        raise ProjectError(f"找不到图片：{target}")

    risk = assess_image(Path(target), config)
    addendum = prompt_addendum(risk)
    payload = {"risk": risk.as_dict(), "prompt_addendum": addendum}

    if write:
        prompts = Path(proj.paths.prompts)
        prompts.mkdir(parents=True, exist_ok=True)
        (prompts / "four_color_risks.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (prompts / "prompt_addendum.md").write_text(addendum + "\n", encoding="utf-8")

    if as_json:
        console.print_json(json.dumps(payload, ensure_ascii=False))
        return

    console.print(f"[bold]四色风险[/bold] {Path(target).name}")
    console.print(f"  白占比        {risk.light_frac*100:.1f}%")
    console.print(f"  白内明度跨度  {risk.light_lum_spread:.4f}（p90-p10，腐蚀掉边缘后）")
    console.print(f"  浅色区非白颜色 {risk.light_layer_colors} 种")
    console.print(f"  白压白        {'⚠ 是' if risk.fused_light else '否'}")
    console.print(f"  浅色缺层次    {'⚠ 是' if risk.flattened_light else '否'}")
    for note in risk.notes:
        console.print(f"  [yellow]- {note}[/yellow]")
    console.print("\n[bold]提示词补强[/bold]")
    for line in addendum.splitlines():
        console.print(f"  {line}")
    if write:
        console.print(f"\n[dim]已写入 {proj.paths.prompts / 'four_color_risks.json'} 与 prompt_addendum.md[/dim]")


def main() -> None:
    app()
