"""``pcb-paint`` / ``python -m pcb_paint`` 命令行入口。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.table import Table

from pcb_art.comfy_client import ComfyClient
from pcb_art.config import load_config
from pcb_art.log import NullLogger

from .palette import (
    DEFAULT_LIBRARY,
    FIELDS,
    FIELD_LABELS,
    PaletteLibrary,
    PcbPalette,
    preview_image,
)
from .worker import DPI, EventSink, parse_plan, remap_one, run_batch, run_one
from .editor import apply_editor, editor_snapshot, suggest_transitions
from .art import run_art

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="把插画批量转换成 PCB 艺术画：每张图 4 个 PNG + 可编辑色号库。",
)
palettes_app = typer.Typer(no_args_is_help=True, help="色号库：查看 / 修改 / 新增 / 预览。")
app.add_typer(palettes_app, name="palettes")

console = Console()

LIB_OPT = Annotated[Optional[Path], typer.Option("--library", help="色号库 JSON 路径（默认 palettes/pcb_colors.json）")]
CFG_OPT = Annotated[Optional[Path], typer.Option("--config", "-c", help="config.yaml 路径")]


def _lib(path: Path | None) -> PaletteLibrary:
    return PaletteLibrary.load(path or DEFAULT_LIBRARY)


# --------------------------------------------------------------------------
# palettes
# --------------------------------------------------------------------------


@palettes_app.command("list")
def palettes_list(
    library: LIB_OPT = None,
    card_only: Annotated[bool, typer.Option("--card-only", help="只看实物色卡系列")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="JSON 输出")] = False,
) -> None:
    lib = _lib(library)
    items = lib.sorted(include_estimated=not card_only)
    if as_json:
        console.print_json(json.dumps({p.slug: p.to_dict() for p in items}, ensure_ascii=False))
        return
    table = Table(title=f"色号库 · {lib.path}")
    table.add_column("slug", style="cyan")
    table.add_column("名称")
    table.add_column("来源")
    for name in FIELDS:
        table.add_column(FIELD_LABELS[name])
    for p in items:
        table.add_row(
            p.slug, p.label, "色卡" if p.source == "card" else "自拟",
            *[p.color(n) for n in FIELDS],
        )
    console.print(table)


@palettes_app.command("show")
def palettes_show(
    name: Annotated[str, typer.Argument(help="色系 slug 或名称")],
    library: LIB_OPT = None,
    as_json: Annotated[bool, typer.Option("--json", help="JSON 输出")] = False,
) -> None:
    p = _lib(library).get(name)
    if as_json:
        console.print_json(json.dumps(p.to_dict(), ensure_ascii=False))
        return
    console.print(f"[bold]{p.slug}[/bold] · {p.label}  ({'色卡' if p.source == 'card' else '自拟'})")
    for field_name in FIELDS:
        console.print(f"  {FIELD_LABELS[field_name]:<6} {p.color(field_name)}")
    if p.note:
        console.print(f"  [dim]{p.note}[/dim]")
    if p.hint:
        console.print(f"  [dim]{p.hint}[/dim]")


@palettes_app.command("set")
def palettes_set(
    name: Annotated[str, typer.Argument(help="色系 slug")],
    field_name: Annotated[str, typer.Argument(help=f"颜色字段：{', '.join(FIELDS)}")],
    value: Annotated[str, typer.Argument(help="色号，如 #0061BE")],
    library: LIB_OPT = None,
) -> None:
    updated = _lib(library).set_color(name, field_name, value)
    console.print(f"已更新 {updated.slug}.{field_name} = {updated.color(field_name)}")


@palettes_app.command("add")
def palettes_add(
    slug: Annotated[str, typer.Argument(help="新色系 slug（字母数字）")],
    label: Annotated[str, typer.Option("--label", help="显示名")] = "",
    substrate: Annotated[str, typer.Option("--substrate", help="基材色")] = "#AEAE67",
    copper: Annotated[str, typer.Option("--copper", help="裸铜色")] = "#E6BC4E",
    copper_mask: Annotated[str, typer.Option("--copper-mask", help="铺铜阻焊色")] = "#0061BE",
    mask: Annotated[str, typer.Option("--mask", help="阻焊（无铜区）色")] = "#002B6B",
    silk: Annotated[str, typer.Option("--silk", help="丝印色")] = "#FFFFFF",
    hint: Annotated[str, typer.Option("--hint", help="提示词里的一句风格描述")] = "",
    note: Annotated[str, typer.Option("--note", help="备注")] = "",
    overwrite: Annotated[bool, typer.Option("--overwrite", help="覆盖同名")] = False,
    library: LIB_OPT = None,
) -> None:
    palette = PcbPalette(
        slug=slug, label=label or slug,
        substrate=substrate, copper=copper, copper_mask=copper_mask, mask=mask, silk=silk,
        hint=hint, source="card" if not note else "estimated", note=note,
    )
    _lib(library).add(palette, overwrite=overwrite)
    console.print(f"已加入 {palette.slug}（{palette.label}）")


@palettes_app.command("remove")
def palettes_remove(
    name: Annotated[str, typer.Argument(help="色系 slug")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="确认删除")] = False,
    library: LIB_OPT = None,
) -> None:
    if not yes:
        raise typer.BadParameter("删除色系需要 --yes")
    _lib(library).remove(name)
    console.print(f"已删除 {name}")


@palettes_app.command("preview")
def palettes_preview(
    names: Annotated[Optional[str], typer.Option("--names", help="逗号分隔的 slug；省略=全部")] = None,
    out: Annotated[Path, typer.Option("--out", help="输出 PNG")] = DEFAULT_LIBRARY.parent / "preview.png",
    library: LIB_OPT = None,
) -> None:
    lib = _lib(library)
    items = [lib.get(n) for n in names.split(",")] if names else lib.sorted()
    image = preview_image(items)
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out)
    console.print(f"色卡预览：{out}  ({image.width}×{image.height})")


# --------------------------------------------------------------------------
# 工作流
# --------------------------------------------------------------------------


@palettes_app.command("prompt")
def palettes_prompt(
    name: Annotated[str, typer.Argument(help="色系 slug")],
    library: LIB_OPT = None,
) -> None:
    """输出该色系的默认提示词（纯文本，给插件/脚本用）。"""
    typer.echo(_lib(library).get(name).prompt())


@app.command("one")
def cmd_one(
    image: Annotated[Path, typer.Argument(help="原图")],
    palette: Annotated[str, typer.Option("--palette", "-p", help="色系 slug")] = "blue",
    out: Annotated[Path, typer.Option("--out", "-o", help="输出目录")] = Path("out/pcb"),
    seed: Annotated[int, typer.Option("--seed", help="生成种子")] = 20261206,
    dpi: Annotated[float, typer.Option("--dpi", help="像素密度（默认 542）")] = DPI,
    reuse: Annotated[bool, typer.Option("--reuse", help="复用已有生成稿")] = False,
    skip_generate: Annotated[bool, typer.Option("--skip-generate", help="完全不生图")] = False,
    jsonl: Annotated[bool, typer.Option("--jsonl", help="输出 JSONL 事件流")] = False,
    job_id: Annotated[Optional[str], typer.Option("--job-id", help="任务 id（事件里回显）")] = None,
    prompt_file: Annotated[Optional[Path], typer.Option("--prompt-file", help="覆盖提示词的文件")] = None,
    max_pixels: Annotated[Optional[int], typer.Option("--max-pixels", help="生成总像素")] = None,
    no_overwrite: Annotated[bool, typer.Option("--no-overwrite", help="目标目录非空时拒绝")] = False,
    library: LIB_OPT = None,
    config: CFG_OPT = None,
) -> None:
    lib = _lib(library)
    cfg = load_config(config)
    client = None if skip_generate else ComfyClient(cfg, NullLogger())
    prompt_override = prompt_file.read_text(encoding="utf-8") if prompt_file else None
    sink = EventSink(job_id=job_id, enabled=jsonl)
    sink.emit("job_started", total=1, out_dir=str(out))
    result = run_one(
        image, out, lib.get(palette), index=1, client=client, cfg=cfg,
        seed=seed, dpi=dpi, reuse=reuse, skip_generate=skip_generate,
        prompt_override=prompt_override, max_pixels=max_pixels,
        overwrite=not no_overwrite, sink=sink,
    )
    sink.emit("job_done", total=1, succeeded=1 if result.ok else 0, failed=0 if result.ok else 1,
              out_dir=str(out))
    if result.ok:
        console.print(f"完成：{out}  " + " ".join(f"{k}={v*100:.1f}%" for k, v in result.coverage.items()))
    else:
        console.print(f"[red]失败：{result.error}[/red]")
        raise typer.Exit(1)


@app.command("batch")
def cmd_batch(
    input_dir: Annotated[Path, typer.Option("--input", "-i", help="原图目录")] = Path("."),
    out: Annotated[Path, typer.Option("--out", "-o", help="输出根目录")] = Path("out/pcb"),
    start: Annotated[int, typer.Option("--start", help="从第几张开始（按文件名排序，1 起）")] = 1,
    count: Annotated[int, typer.Option("--count", help="本次跑几张")] = 5,
    palettes: Annotated[str, typer.Option("--palettes", help="序号:色系，如 3:blue,8:purple")] = "",
    default_palette: Annotated[str, typer.Option("--default-palette", help="未指定序号的默认色系")] = "blue",
    seed: Annotated[int, typer.Option("--seed", help="生成种子")] = 20261206,
    dpi: Annotated[float, typer.Option("--dpi", help="像素密度（默认 542）")] = DPI,
    reuse: Annotated[bool, typer.Option("--reuse", help="复用已有生成稿")] = False,
    skip_generate: Annotated[bool, typer.Option("--skip-generate", help="完全不生图")] = False,
    contact: Annotated[bool, typer.Option("--contact/--no-contact", help="生成对照表")] = True,
    jsonl: Annotated[bool, typer.Option("--jsonl", help="输出 JSONL 事件流")] = False,
    job_id: Annotated[Optional[str], typer.Option("--job-id", help="任务 id（事件里回显）")] = None,
    prompt_file: Annotated[Optional[Path], typer.Option("--prompt-file", help="覆盖提示词的文件")] = None,
    max_pixels: Annotated[Optional[int], typer.Option("--max-pixels", help="生成总像素")] = None,
    no_overwrite: Annotated[bool, typer.Option("--no-overwrite", help="目标目录非空时拒绝")] = False,
    library: LIB_OPT = None,
    config: CFG_OPT = None,
) -> None:
    lib = _lib(library)
    cfg = load_config(config)
    plan = parse_plan(palettes)
    files = sorted(p for p in Path(input_dir).iterdir() if p.is_file())
    selected = files[start - 1: start - 1 + count]
    if not selected:
        console.print("[red]没有选中任何图[/red]")
        raise typer.Exit(1)

    mapping = {start + i: lib.get(plan.get(start + i, default_palette)) for i in range(len(selected))}
    client = None if skip_generate else ComfyClient(cfg, NullLogger())
    prompt_override = prompt_file.read_text(encoding="utf-8") if prompt_file else None
    run_batch(
        selected, out, mapping, start=start, cfg=cfg, client=client,
        seed=seed, dpi=dpi, reuse=reuse, skip_generate=skip_generate, contact=contact,
        job_id=job_id, jsonl=jsonl, prompt_override=prompt_override,
        max_pixels=max_pixels, overwrite=not no_overwrite,
    )


@app.command("art")
def cmd_art(
    image: Annotated[Path, typer.Argument(help="原图")],
    out: Annotated[Path, typer.Option("--out", "-o", help="输出目录")] = Path("out/art"),
    seed: Annotated[int, typer.Option("--seed", help="生成种子")] = 20261206,
    prompt_file: Annotated[Optional[Path], typer.Option("--prompt-file", help="覆盖提示词的文件")] = None,
    max_pixels: Annotated[Optional[int], typer.Option("--max-pixels", help="生成总像素")] = None,
    config: CFG_OPT = None,
) -> None:
    """纯出图：模型一次画完（含网点），不量化、不分层、不做制造检查。"""
    cfg = load_config(config)
    client = ComfyClient(cfg, NullLogger())
    prompt_override = prompt_file.read_text(encoding="utf-8") if prompt_file else None
    try:
        dest = run_art(
            image, out, cfg=cfg, client=client, seed=seed,
            max_pixels=max_pixels or cfg.image.final_max_pixels,
            prompt=prompt_override,
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]失败：{type(exc).__name__}: {exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"完成：{dest}")


@app.command("remap")
def cmd_remap(
    out_dir: Annotated[Path, typer.Argument(help="单张输出目录（含 _work/color_regions.json）")],
    mapping_json: Annotated[str, typer.Option("--mapping-json", help='{"c1":"silk", ...} 的五色 → 板层映射')],
    config: CFG_OPT = None,
) -> None:
    """按新的五色 → 板层映射重渲成品（不重新生图）；stdout 输出 JSON 结果。"""
    try:
        mapping = json.loads(mapping_json)
        result = remap_one(out_dir, mapping, cfg=load_config(config))
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"{type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, ensure_ascii=False))


@app.command("edit-state")
def cmd_edit_state(
    out_dir: Annotated[Path, typer.Argument(help="单张输出目录（含 _work/color_regions.json）")],
) -> None:
    """读取（首次会建立）图像编辑状态；stdout 输出 JSON 快照。"""
    try:
        result = editor_snapshot(out_dir)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"{type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, ensure_ascii=False))


@app.command("edit-apply")
def cmd_edit_apply(
    out_dir: Annotated[Path, typer.Argument(help="单张输出目录")],
    request_file: Annotated[Path, typer.Option("--request-file", help="请求 JSON（bindings/strokes/transitions）")],
) -> None:
    """保存图像编辑状态并重渲成品；stdout 输出 JSON 快照。"""
    try:
        payload = json.loads(request_file.read_text(encoding="utf-8"))
        result = apply_editor(out_dir, payload)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"{type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, ensure_ascii=False))


@app.command("edit-suggest")
def cmd_edit_suggest(
    out_dir: Annotated[Path, typer.Argument(help="单张输出目录")],
    band: Annotated[Optional[int], typer.Option("--band", help="过渡带半宽（像素，默认按图幅自动）")] = None,
    limit: Annotated[int, typer.Option("--limit", help="最多添加几组边界过渡")] = 6,
) -> None:
    """按相邻色区边界自动建议波点过渡带，并保存重渲；stdout 输出 JSON 快照。"""
    try:
        result = suggest_transitions(out_dir, {"band": band, "limit": limit})
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"{type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    app()
