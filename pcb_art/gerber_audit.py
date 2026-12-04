"""Gerber 逐层数值审计（V1.1 §9 / Gate C）。

为什么不能只看"导出成功"
------------------------
本项目实测过一次：`getGerberFile` 返回 305KB 的 zip，文件完全正常，
但**板框在 `Y=-86..0`、艺术图在 `Y=0..84`**，整幅图落在板框外 86mm。
导出成功、文件大小合理、能解压——三个信号全绿，几何全错。

所以这里逐层做四件事：

1. 文件可解析、层类型对得上。
2. `G36/G37` 区域数 vs 源几何子路径数（有拓扑解释才允许不等）。
3. 每层坐标范围 vs 板框坐标范围（必须落在里面）。
4. 金色区域的铜与阻焊开窗必须同范围、同区域数。
"""

from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass, field, asdict
from pathlib import Path

__all__ = [
    "GerberLayer",
    "GerberAudit",
    "parse_gerber_layers",
    "expected_from_svg",
    "audit_gerber",
]

#: Gerber 扩展名 → 本项目的层名
EXT_TO_LAYER = {
    ".GTL": "top_copper",
    ".GBL": "bottom_copper",
    ".GTO": "top_silkscreen",
    ".GBO": "bottom_silkscreen",
    ".GTS": "top_soldermask",
    ".GBS": "bottom_soldermask",
    ".GKO": "board_outline",
    ".GTP": "top_paste",
    ".GBP": "bottom_paste",
}

_COORD = re.compile(r"X(-?\d+)Y(-?\d+)")
_FS = re.compile(r"%FSLAX(\d)(\d)Y(\d)(\d)\*%")
#: %...% 是 Gerber 的扩展指令（FS/MO/AD 等）。**必须先剔掉再找坐标**：
#: `%FSLAX35Y35*%` 里就有一段 `X35Y35`，会被当作 (0.00035, 0.00035) 的坐标，
#: 于是每一层的 bbox 都从 (0,0) 开始——这个假点会让所有 bbox 校验失效。
_META = re.compile(r"%[^%]*%")
_DIRECTIVE = re.compile(r"^G04.*\*$", re.M)


def _strip_meta(body: str) -> str:
    return _DIRECTIVE.sub("", _META.sub("", body))


@dataclass
class GerberLayer:
    filename: str
    layer: str
    bytes: int = 0
    parseable: bool = True
    regions: int = 0
    points: int = 0
    xmin: float | None = None
    xmax: float | None = None
    ymin: float | None = None
    ymax: float | None = None
    width: float | None = None
    height: float | None = None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class GerberAudit:
    zip_path: str
    ok: bool = True
    status: str = "UNKNOWN"
    units_per_mm: float = 1e5
    layers: dict[str, GerberLayer] = field(default_factory=dict)
    outline: dict | None = None
    checks: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def add(self, name: str, status: str, detail: str, **extra) -> None:
        entry = {"check": name, "status": status, "detail": detail}
        entry.update(extra)
        self.checks.append(entry)
        if status == "FAIL":
            self.ok = False

    def as_dict(self) -> dict:
        return {
            "zip_path": self.zip_path,
            "ok": self.ok,
            "status": self.status,
            "units_per_mm": self.units_per_mm,
            "outline": self.outline,
            "layers": {k: v.as_dict() for k, v in self.layers.items()},
            "checks": self.checks,
            "warnings": self.warnings,
        }


def _scale_from_body(body: str) -> float:
    m = _FS.search(body)
    if m:
        decimals = int(m.group(2))
        return float(10 ** decimals)
    return 1e5


def parse_gerber_layers(zip_path: Path) -> tuple[dict[str, GerberLayer], float]:
    """解析 zip 里所有 `Gerber_*` 文件，返回 {层名: 统计} 与坐标换算比例。"""
    out: dict[str, GerberLayer] = {}
    scale = 1e5
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = info.filename
            if not name.startswith("Gerber_"):
                continue
            suffix = Path(name).suffix.upper()
            layer_key = EXT_TO_LAYER.get(suffix, suffix.lstrip(".").lower())
            raw = zf.read(name)
            body = raw.decode("utf-8", "replace")
            scale = _scale_from_body(body)
            pts = [
                (int(a) / scale, int(b) / scale)
                for a, b in _COORD.findall(_strip_meta(body))
            ]
            gl = GerberLayer(
                filename=name,
                layer=layer_key,
                bytes=info.file_size,
                parseable=("%FS" in body or body.startswith("G04")),
                regions=body.count("G36*"),
                points=len(pts),
            )
            if pts:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                gl.xmin, gl.xmax = min(xs), max(xs)
                gl.ymin, gl.ymax = min(ys), max(ys)
                gl.width = gl.xmax - gl.xmin
                gl.height = gl.ymax - gl.ymin
            out[layer_key] = gl
    return out, scale


def expected_from_svg(path: Path) -> dict:
    """从层 SVG 算出**期望的 Gerber 几何**：子路径数与 bbox（mm）。

    关键：SVG 的 y 向下、EDA/Gerber 的 y 向上，期望值必须 `board_h - y_svg`。
    这里刻意和 `svg_layers.to_polygon` 用同一套变换，避免两处漂移。
    """
    from .svg_layers import area_mm2, parse_svg_paths

    polys, (bw, bh) = parse_svg_paths(Path(path).read_text(encoding="utf-8"))
    kept = [p for p in polys if area_mm2(p) >= 0.02]
    if not kept:
        return {"subpaths": 0, "bbox": None, "board_mm": [bw, bh]}
    xs = [x for poly in kept for x, _ in poly]
    ys = [(bh - y) for poly in kept for _, y in poly]
    return {
        "subpaths": len(kept),
        "bbox": [min(xs), max(xs), min(ys), max(ys)],
        "board_mm": [bw, bh],
    }


def _inside(inner: list[float], outer: list[float], tol: float) -> bool:
    return (
        inner[0] >= outer[0] - tol
        and inner[1] <= outer[1] + tol
        and inner[2] >= outer[2] - tol
        and inner[3] <= outer[3] + tol
    )


def audit_gerber(
    zip_path: Path,
    *,
    expected: dict[str, dict] | None = None,
    required_layers: tuple[str, ...] = ("top_copper", "top_silkscreen", "top_soldermask"),
    tolerance_mm: float = 0.01,
    bbox_tolerance_mm: float = 0.05,
) -> GerberAudit:
    """逐层审计。``expected`` = {层名: expected_from_svg() 的结果}。"""
    zip_path = Path(zip_path)
    audit = GerberAudit(zip_path=str(zip_path))
    if not zip_path.exists():
        audit.add("zip_exists", "FAIL", f"找不到 {zip_path}")
        audit.status = "FAIL"
        return audit

    layers, scale = parse_gerber_layers(zip_path)
    audit.layers = layers
    audit.units_per_mm = scale
    audit.add("zip_parse", "PASS", f"{len(layers)} 个 Gerber 层，坐标精度 {scale:g}/mm")

    outline = layers.get("board_outline")
    if outline and outline.xmin is not None:
        audit.outline = {
            "xmin": outline.xmin, "xmax": outline.xmax,
            "ymin": outline.ymin, "ymax": outline.ymax,
            "width": outline.width, "height": outline.height,
        }
        audit.add(
            "outline_present", "PASS",
            f"板框 {outline.width:.3f}×{outline.height:.3f}mm"
            f" @ x{outline.xmin:.2f}..{outline.xmax:.2f} y{outline.ymin:.2f}..{outline.ymax:.2f}",
        )
    else:
        audit.add("outline_present", "FAIL", "没有板框层，无法判定图形是否在板内")
        audit.status = "FAIL"
        return audit

    obox = [outline.xmin, outline.xmax, outline.ymin, outline.ymax]

    for layer_name in required_layers:
        gl = layers.get(layer_name)
        if gl is None:
            audit.add(f"{layer_name}_present", "FAIL", "该层没有 Gerber 文件")
            continue
        if gl.xmin is None:
            audit.add(f"{layer_name}_geometry", "FAIL", "该层没有任何坐标")
            continue

        box = [gl.xmin, gl.xmax, gl.ymin, gl.ymax]
        inside = _inside(box, obox, tolerance_mm)
        audit.add(
            f"{layer_name}_inside_outline", "PASS" if inside else "FAIL",
            f"x{gl.xmin:.3f}..{gl.xmax:.3f} y{gl.ymin:.3f}..{gl.ymax:.3f}"
            f" 板框 x{obox[0]:.3f}..{obox[1]:.3f} y{obox[2]:.3f}..{obox[3]:.3f}",
            bbox=box,
        )

        exp = (expected or {}).get(layer_name)
        if exp and exp.get("bbox"):
            eb = exp["bbox"]
            # 期望 bbox 与实测 bbox 对得上（不含板框容差，直接比几何）
            close = all(abs(a - b) <= bbox_tolerance_mm for a, b in zip(box, eb))
            audit.add(
                f"{layer_name}_bbox_matches_source",
                "PASS" if close else "FAIL",
                f"实测 {[round(v, 3) for v in box]}  期望 {[round(v, 3) for v in eb]}"
                f"  容差 {bbox_tolerance_mm}mm",
            )
        if exp:
            audit.add(
                f"{layer_name}_region_count",
                "PASS" if gl.regions == exp["subpaths"] else "FAIL",
                f"Gerber 区域 {gl.regions}，源子路径 {exp['subpaths']}",
                gerber_regions=gl.regions,
                source_subpaths=exp["subpaths"],
            )

    # 金铜 / 阻焊开窗配对
    cu = layers.get("top_copper")
    mask = layers.get("top_soldermask")
    if cu and mask and cu.xmin is not None and mask.xmin is not None:
        mask_box = [mask.xmin, mask.xmax, mask.ymin, mask.ymax]
        # 开窗必须落在铜的范围内（否则开窗底下是基板）
        within = _inside(mask_box, [cu.xmin, cu.xmax, cu.ymin, cu.ymax], tolerance_mm)
        audit.add(
            "gold_mask_within_copper", "PASS" if within else "FAIL",
            "阻焊开窗范围必须落在铜范围内；否则开窗处无铜",
        )
        exp_gold = (expected or {}).get("gold") or {}
        if exp_gold.get("bbox"):
            eb = exp_gold["bbox"]
            close = all(abs(a - b) <= bbox_tolerance_mm for a, b in zip(mask_box, eb))
            audit.add(
                "gold_mask_bbox_matches_source",
                "PASS" if close else "FAIL",
                f"开窗实测 {[round(v, 3) for v in mask_box]}  期望 {[round(v, 3) for v in eb]}",
            )
        if exp_gold.get("subpaths"):
            audit.add(
                "gold_mask_region_count",
                "PASS" if mask.regions == exp_gold["subpaths"] else "FAIL",
                f"开窗区域 {mask.regions}，源金色子路径 {exp_gold['subpaths']}",
            )

    # 重复写入的典型症状：区域数翻倍
    for name, gl in layers.items():
        if gl.regions and gl.regions >= 2:
            audit.warnings.append(f"{name}: {gl.regions} 个区域，确认不是重复写入")

    audit.status = "PASS" if audit.ok else "FAIL"
    return audit


def dump_audit(audit: GerberAudit, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(audit.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return dest
