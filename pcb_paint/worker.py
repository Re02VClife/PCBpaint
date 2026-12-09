"""单张 / 批量工作流：原图 → Qwen 四色重绘 → 分层 → 4 张 PNG。

与 ``scripts/batch_to_png.py`` 的区别：本模块是插件形态，色号来自可编辑的
:class:`pcb_paint.palette.PaletteLibrary`，输出 5 色语义（基材/裸铜/铺铜阻焊/
阻焊/丝印）里实际用到的 4 种。
"""

from __future__ import annotations

import json
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from pcb_art.comfy_client import ComfyClient
from pcb_art.config import Config, load_config
from pcb_art.log import NullLogger
from pcb_art.pipeline import PipelineOptions, generate_layers

from .palette import PcbPalette

DPI = 542.0
FILES = {
    "silk": "white_silkscreen.png",
    "copper": "purple_top_art.png",
    "gold": "gold_exposed_copper.png",
    "substrate": "substrate_exposed.png",
}


class EventSink:
    """正式事件流（--jsonl）：每行一个 JSON，带 job_id/sequence/timestamp。"""

    def __init__(self, job_id: str | None = None, enabled: bool = False) -> None:
        self.job_id = job_id or "job_local"
        self.enabled = enabled
        self._sequence = 0

    def emit(self, event: str, **payload: Any) -> None:
        if not self.enabled:
            return
        self._sequence += 1
        record = {
            "version": 1,
            "job_id": self.job_id,
            "sequence": self._sequence,
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
            "event": event,
            **payload,
        }
        print(json.dumps(record, ensure_ascii=False), flush=True)


@dataclass
class BatchResult:
    index: int
    title: str
    source: str
    out_dir: str
    palette: str
    size: list[int] = field(default_factory=list)
    canvas: list[int] = field(default_factory=list)
    coverage: dict[str, float] = field(default_factory=dict)
    fragments: dict[str, int] = field(default_factory=dict)
    #: 超过提示线的图层与块数（只提示，不判失败——还原优先）
    fragment_notice: dict[str, int] = field(default_factory=dict)
    generate_s: float = 0.0
    layers_s: float = 0.0
    elapsed_s: float = 0.0
    ok: bool = False
    error: str | None = None
    pipeline_error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "title": self.title,
            "source": self.source,
            "out_dir": self.out_dir,
            "palette": self.palette,
            "size": self.size,
            "canvas": self.canvas,
            "coverage": self.coverage,
            "fragments": self.fragments,
            "fragment_notice": self.fragment_notice,
            "generate_s": self.generate_s,
            "layers_s": self.layers_s,
            "elapsed_s": self.elapsed_s,
            "ok": self.ok,
            "error": self.error,
            "pipeline_error": self.pipeline_error,
        }


def hex_rgb(value: str) -> tuple[int, int, int]:
    v = value.lstrip("#")
    return (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16))


def image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as im:
        return im.size


def fit_generated(gen: Path, size: tuple[int, int]) -> Image.Image:
    """生成稿按 cover 缩放到原图尺寸（比例一致时就是等比缩放）。"""
    img = Image.open(gen).convert("RGBA")
    base = Image.new("RGB", img.size, (255, 255, 255))
    base.paste(img, mask=img.split()[-1])
    return ImageOps.fit(base, size, Image.LANCZOS, centering=(0.5, 0.5))


def _alpha(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGBA"))[..., 3] > 0


def _fragments(mask: np.ndarray) -> int:
    n, _ = cv2.connectedComponents(mask.astype(np.uint8), connectivity=8)
    return max(0, int(n) - 1)


def write_layer(
    mask: np.ndarray,
    color: str,
    dest: Path,
    *,
    background: str | None = None,
) -> None:
    """写一层 PNG：有墨迹处为该层颜色，其余**透明**（alpha=0）。

    早期实现把板底色铺满整张，做成"印在板上"的观感；但分层文件一旦被叠加或导入，
    整片底色就会变成实色挡住下层。现在板底只出现在 ``00_转换图`` 里，分层保持透明；
    需要旧的实底效果时传 ``background``（如板底色）。
    """
    arr = np.zeros((*mask.shape, 4), dtype=np.uint8)
    if background is not None:
        arr[:, :] = (*hex_rgb(background), 255)
    arr[mask] = (*hex_rgb(color), 255)
    Image.fromarray(arr, "RGBA").save(dest, optimize=True)


def render_outputs(layer_dir: Path, palette: PcbPalette, out_dir: Path) -> dict[str, Any]:
    """把 pipeline 的视觉层蒙版按色号渲染成 5 张成品 PNG。"""
    masks = {k: _alpha(layer_dir / v) for k, v in FILES.items()}
    h, w = masks["silk"].shape
    copper = masks["copper"] | masks["gold"]
    colors = palette.render_map()

    canvas = np.zeros((h, w, 3), dtype=np.uint8)
    canvas[:, :] = hex_rgb(colors["base"])
    canvas[masks["substrate"]] = hex_rgb(colors["substrate"])
    canvas[copper] = hex_rgb(colors["copper"])
    canvas[masks["gold"]] = hex_rgb(colors["gold"])
    canvas[masks["silk"]] = hex_rgb(colors["silk"])
    Image.fromarray(canvas, "RGB").save(out_dir / "00_转换图.png", optimize=True)

    write_layer(masks["silk"], colors["silk"], out_dir / "01_分层_丝印.png")
    write_layer(copper, colors["copper"], out_dir / "02_分层_铜.png")
    write_layer(masks["gold"], colors["gold"], out_dir / "03_分层_露铜.png")
    write_layer(masks["substrate"], colors["substrate"], out_dir / "04_分层_基材.png")

    return {
        "canvas": [w, h],
        "coverage": {
            "base": round(float(1 - copper.mean() - (masks["silk"] & ~copper).mean()), 4),
            "copper_mask": round(float((copper & ~masks["gold"]).mean()), 4),
            "copper": round(float(masks["gold"].mean()), 4),
            "silk": round(float(masks["silk"].mean()), 4),
            "substrate": round(float(masks["substrate"].mean()), 4),
        },
        "fragments": {
            "silk": _fragments(masks["silk"]),
            "copper": _fragments(copper),
            "gold": _fragments(masks["gold"]),
            "substrate": _fragments(masks["substrate"]),
        },
    }


def pipeline_options(size: tuple[int, int], palette: PcbPalette, cfg: Config, *, dpi: float = DPI) -> PipelineOptions:
    """按 ``config.yaml`` 的 ``pipeline`` / ``texture`` 段构造选项。

    这里以前把 ``style`` 写死成 ``exact``、``tonal_screen`` 与 ``texture`` 全关，
    导致 config.yaml 里那一整段档位取舍（flat / lineart / exact）和七档网点
    （``TONAL_TIERS``）对 pcb_paint —— 也就是批量插件与右侧栏 UI 这条链路 ——
    完全无效，只有 ``pcb_art`` 自己的 CLI 才读得到。现在统一从 cfg 读。

    两个仍然强制关闭的地方，与 ``pcb_art.pipeline`` 的语义保持一致：

    * ``exact`` 档不加粗、不内缩、不降噪、不打网点（"原样直转"就是它的定义）；
    * ``texture`` 只在 ``texture.enabled`` 为真且允许的层上施加。
    """
    w, h = size
    style = (cfg.pipeline_style or "exact").strip().lower()
    is_exact = style == "exact"
    return PipelineOptions(
        board_width_mm=w / dpi * 25.4,
        board_height_mm=h / dpi * 25.4,
        dpi=int(round(dpi)),
        palette=dict(palette.quantize_map()),
        texture_enabled=bool(cfg.texture.enabled) and not is_exact,
        halftone_pitch_mm=cfg.texture.halftone_pitch_mm,
        halftone_dot_mm=cfg.texture.halftone_dot_mm,
        quantize=cfg.quantize,
        validation=cfg.validation,
        texture_layers=() if is_exact else tuple(cfg.texture.layers),
        style=style,
        tonal_screen=bool(cfg.pipeline_tonal_screen) and not is_exact,
        silk_solid_pct=cfg.pipeline_silk_solid_pct,
        min_line_mm=0.0 if is_exact else cfg.pipeline_min_line_mm,
        outline_inset_mm=0.0 if is_exact else cfg.pipeline_outline_inset_mm,
        copper_min_island_mm2=cfg.pipeline_copper_min_island_mm2,
        denoise_radius=0.0 if is_exact else 0.8,
        fit_mode="cover",
    )


def run_one(
    source: Path,
    out_dir: Path,
    palette: PcbPalette,
    *,
    index: int = 1,
    client: ComfyClient | None = None,
    cfg: Config | None = None,
    seed: int = 20261206,
    dpi: float = DPI,
    reuse: bool = False,
    skip_generate: bool = False,
    prompt_override: str | None = None,
    max_pixels: int | None = None,
    overwrite: bool = True,
    sink: EventSink | None = None,
) -> BatchResult:
    cfg = cfg or load_config()
    out_dir = Path(out_dir)
    result = BatchResult(
        index=index,
        title=f"{index:02d} {source.stem[:28]}",
        source=str(source),
        out_dir=str(out_dir),
        palette=palette.slug,
    )
    started = time.time()
    if sink is not None:
        sink.emit("item_started", item={"index": index, "source": str(source), "palette": palette.slug})
    try:
        if out_dir.exists() and any(out_dir.iterdir()) and not overwrite:
            raise RuntimeError(f"输出目录非空且未允许覆盖：{out_dir}")
        work = out_dir / "_work"
        work.mkdir(parents=True, exist_ok=True)
        size = image_size(source)
        result.size = list(size)

        generated = work / "generated.png"
        if generated.exists() and (reuse or skip_generate):
            pass
        else:
            if client is None:
                raise RuntimeError("没有生成稿，且 skip_generate=True")
            prompt = prompt_override or palette.prompt()
            (work / "prompt.md").write_text(prompt, encoding="utf-8")
            t0 = time.time()
            client.generate(
                prompt=prompt,
                seed=seed,
                reference_images=[source],
                dest=generated,
                mode="edit",
                max_pixels=max_pixels or cfg.image.final_max_pixels,
            )
            result.generate_s = round(time.time() - t0, 1)

        fitted = work / "fitted.png"
        fit_generated(generated, size).save(fitted)

        layer_dir = work / "layers"
        t0 = time.time()
        try:
            generate_layers(
            fitted,
            layer_dir,
            pipeline_options(size, palette, cfg, dpi=dpi),
            logger=NullLogger(),
            # 网点的明度取自**原图**而不是生成图：生成图是平涂的，明度只有几级，
            # 拿它分档每片区域都是均匀点阵；原图有完整明暗，才撑得起七档疏密。
            luminance_source=source,
        )
        except Exception as exc:  # noqa: BLE001
            # pipeline 在写 PNG 之后才做几何校验；PNG 齐了就当分层完成
            if not all((layer_dir / name).exists() for name in FILES.values()):
                raise
            result.pipeline_error = f"{type(exc).__name__}: {str(exc)[:300]}"
        result.layers_s = round(time.time() - t0, 1)

        metrics = render_outputs(layer_dir, palette, out_dir)
        result.canvas = metrics["canvas"]
        result.coverage = metrics["coverage"]
        result.fragments = metrics["fragments"]
        # 碎片只提示、不管制：超过提示线记一笔，`ok` 仍然是 True。
        # 原则是还原原图优先——exact 语义下块数多只是细节多的代价。
        notice_limit = int(cfg.validation.max_fragments)
        result.fragment_notice = {
            key: count for key, count in result.fragments.items() if count > notice_limit
        }
        result.ok = True
    except Exception as exc:  # noqa: BLE001 - 单张失败不影响整批
        result.error = f"{type(exc).__name__}: {str(exc)[:300]}"
        traceback.print_exc(limit=1)
    result.elapsed_s = round(time.time() - started, 1)
    if sink is not None:
        if result.ok:
            sink.emit("item_done", item={
                "index": index,
                "source": str(source),
                "status": "success",
                "out_dir": str(out_dir),
                "outputs": ["00_转换图.png", "01_分层_丝印.png", "02_分层_铜.png", "03_分层_露铜.png"],
                "coverage": result.coverage,
                "fragments": result.fragments,
                "elapsed_s": result.elapsed_s,
            })
        else:
            sink.emit("item_failed", item={
                "index": index,
                "source": str(source),
                "status": "failed",
                "error": result.error,
                "elapsed_s": result.elapsed_s,
            })
    return result


def parse_plan(text: str) -> dict[int, str]:
    """'3:blue,8:purple' → {3: 'blue', 8: 'purple'}"""
    plan: dict[int, str] = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        if ":" not in part:
            raise ValueError(f"色系计划应形如 3:blue，收到 {part!r}")
        idx, slug = part.split(":", 1)
        plan[int(idx)] = slug.strip()
    return plan


def contact_sheet(
    items: list[BatchResult],
    dest: Path,
    thumb_h: int = 300,
    base_colors: dict[str, str] | None = None,
) -> None:
    """逐张对照表：原图 / 转换图 / 三层。

    分层 PNG 现在是透明底，这里垫上该张的板底色再贴，对照表才看得见丝印白线；
    转换图本身不透明，垫底对它没有影响。
    """
    base_colors = base_colors or {}
    rows = []
    for item in items:
        out = Path(item.out_dir)
        base = hex_rgb(base_colors.get(item.palette, "#FFFFFF"))
        cells = []
        for label, path in (
            ("原图", Path(item.source)),
            ("转换图", out / "00_转换图.png"),
            ("丝印", out / "01_分层_丝印.png"),
            ("铜", out / "02_分层_铜.png"),
            ("露铜", out / "03_分层_露铜.png"),
        ):
            if not path.exists():
                cells.append((label, None))
                continue
            im = Image.open(path).convert("RGBA")
            canvas = Image.new("RGB", im.size, base)
            canvas.paste(im, mask=im.split()[-1])
            canvas.thumbnail((thumb_h * 2, thumb_h), Image.LANCZOS)
            cells.append((label, canvas.copy()))
        rows.append((item.title, cells))
    if not rows:
        return
    pad, label_h = 8, 20
    tw = max(im.width for _, cells in rows for _, im in cells if im)
    cell_w, cell_h = max(tw, 120) + pad, thumb_h + label_h + pad
    sheet = Image.new("RGB", (5 * cell_w + pad, len(rows) * cell_h + pad), (245, 245, 245))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 13)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    for r, (title, cells) in enumerate(rows):
        y = pad + r * cell_h
        draw.text((pad, y), title, fill=(20, 20, 20), font=font)
        for c, (label, im) in enumerate(cells):
            if im is None:
                continue
            x = pad + c * cell_w
            sheet.paste(im, (x + (cell_w - pad - im.width) // 2, y + label_h))
            draw.text((x, y + label_h + 2), label, fill=(90, 90, 90), font=font)
    sheet.save(dest)


def run_batch(
    sources: list[Path],
    out_root: Path,
    palettes_by_index: dict[int, PcbPalette],
    *,
    start: int = 1,
    cfg: Config | None = None,
    client: ComfyClient | None = None,
    seed: int = 20261206,
    dpi: float = DPI,
    reuse: bool = False,
    skip_generate: bool = False,
    contact: bool = True,
    job_id: str | None = None,
    jsonl: bool = False,
    prompt_override: str | None = None,
    max_pixels: int | None = None,
    overwrite: bool = True,
) -> list[BatchResult]:
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    sink = EventSink(job_id=job_id, enabled=jsonl)
    sink.emit("job_started", total=len(sources), start=start, out_dir=str(out_root))
    results_path = out_root / "results.json"
    previous: list[dict] = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else []
    by_index = {int(r["index"]): r for r in previous}

    batch: list[BatchResult] = []
    began = time.time()
    for offset, source in enumerate(sources):
        index = start + offset
        palette = palettes_by_index[index]
        out_dir = out_root / f"{index:02d}_{source.stem[:28]}"
        print(f"\n[{index:02d}] {source.name}  palette={palette.slug}({palette.label})")
        result = run_one(
            source, out_dir, palette,
            index=index, client=client, cfg=cfg, seed=seed, dpi=dpi,
            reuse=reuse, skip_generate=skip_generate,
            prompt_override=prompt_override, max_pixels=max_pixels, overwrite=overwrite, sink=sink,
        )
        if result.ok:
            cov = result.coverage
            print("   分层 " + " ".join(f"{k}={v*100:.1f}%" for k, v in cov.items())
                  + f"  碎片 丝印{result.fragments['silk']} 铜{result.fragments['copper']}")
            if result.fragment_notice:
                detail = " ".join(f"{k}={v}" for k, v in result.fragment_notice.items())
                print(f"   · 游离图元超过提示线 {cfg.validation.max_fragments}：{detail}"
                      "（仅提示，不影响产出）")
        else:
            print(f"   ✗ {result.error}")
        by_index[index] = result.as_dict()
        batch.append(result)

    results_path.write_text(
        json.dumps(sorted(by_index.values(), key=lambda r: r["index"]), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    ok = sum(1 for r in batch if r.ok)
    sink.emit("job_done", total=len(batch), succeeded=ok, failed=len(batch) - ok,
              elapsed_s=round(time.time() - began, 1), out_dir=str(out_root))
    print(f"\n本批成功 {ok}/{len(batch)}")
    if contact:
        base_colors = {p.slug: p.mask for p in palettes_by_index.values()}
        contact_sheet(
            batch,
            out_root / f"contact_{start:02d}-{start + len(batch) - 1:02d}.png",
            base_colors=base_colors,
        )
    return batch
