"""生成后图像编辑：色卡一对多绑定、色块手绘、灰度波点过渡。

编辑状态保存在 ``<out>/_work/editor/``，不改 ``_work/generated.png``（模型原始生成稿）。
``bindings`` 允许一个生成色区同时绑到多个 PCB 板层角色，也允许多个色区绑到同一角色。
``strokes`` 以矢量笔画记录（柳叶笔 / 圆头笔 / 恢复笔），每次保存时从基线色区图重放，
所以撤销就是去掉最后一笔。``transitions`` 是波点过渡区，程序按相邻两层颜色的灰度与
距离场计算过渡进度，再在旋转点阵上生成波点。
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

import cv2
import numpy as np
from PIL import Image, ImageDraw

from .palette import FIELDS, PaletteLibrary, PcbPalette
from .regions import palette_from_snapshot, palette_snapshot
from .worker import FILES, _alpha, _update_results_json, render_outputs, write_layer

STATE_VERSION = 1
_EDIT_DIR = "editor"
#: 生成色区角色 → _work/layers 里已有的蒙版文件（mask 角色是底色，无独立蒙版）
_ROLE_FILE = {
    "silk": FILES["silk"],
    "copper_mask": FILES["copper"],
    "copper": FILES["gold"],
    "substrate": FILES["substrate"],
}
#: 与 render_outputs 一致的可见性优先级：后画的盖住先画的
_PAINT_ORDER = ("mask", "substrate", "copper_mask", "copper", "silk")
_DEFAULT_DOTSIZE = 1.0
_DEFAULT_GRADIENT = 1.0
_DEFAULT_ANGLE = 45.0
#: 自动边界建议：带宽半宽 = 短边 × 此比例；只取「局部小斑块」，不把整条边界网铺满。
_AUTO_BAND_FRACTION = 0.008
_AUTO_MAX_TOTAL_FRACTION = 0.035
_AUTO_MAX_COMPONENT_FRACTION = 0.05
_AUTO_MIN_COMPONENT_FRACTION = 0.00015


class EditorError(ValueError):
    """编辑请求不合法。"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _rgb(hexv: str) -> tuple[int, int, int]:
    v = str(hexv).lstrip("#")
    return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)


def _hex_key(rgb: np.ndarray) -> np.ndarray:
    a = rgb.astype(np.int32)
    return (a[..., 0] << 16) | (a[..., 1] << 8) | a[..., 2]


def _gray(hexv: str) -> float:
    """与项目其它地方一致：sRGB 通道的相对亮度（0..1），用来比较两层谁深谁浅。"""
    r, g, b = _rgb(hexv)
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


def _editor_dir(out_dir: Path) -> Path:
    return out_dir / "_work" / _EDIT_DIR


def _state_path(out_dir: Path) -> Path:
    return _editor_dir(out_dir) / "state.json"


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _image_size(out_dir: Path) -> tuple[int, int]:
    work = out_dir / "_work"
    for candidate in (work / "fitted.png", out_dir / "00_转换图.png"):
        if candidate.exists():
            with Image.open(candidate) as im:
                return im.width, im.height
    raise EditorError(f"找不到生成稿或成品图：{out_dir}")


# ---------------------------------------------------------------------------
# 基线色区图：从生成时的分层蒙版 + 五色 mapping 还原
# ---------------------------------------------------------------------------


def _labels_from_initial_layers(out_dir: Path, meta: dict[str, Any]) -> tuple[np.ndarray, tuple[int, int]]:
    """把现有分层蒙版还原成「每个像素属于哪个生成色区」的索引图。

    旧任务没有显式保存色区图；初始 mapping 是 5 个色区 ↔ 5 个角色的一一对应，
    所以可以直接从 _work/layers 的四张蒙版 + 负空间还原，保证打开编辑器时
    看到的色块与当前成品完全一致。
    """
    work = out_dir / "_work"
    layer_dir = work / "layers"
    regions = meta.get("regions") or []
    ids = [str(r.get("id")) for r in regions]
    mapping = meta.get("mapping") or {}
    if len(ids) != 5:
        raise EditorError(f"color_regions.json 里的色区不是 5 个（收到 {len(ids)} 个）")
    role_to_id = {str(v): str(k) for k, v in mapping.items()}
    if set(role_to_id) != set(FIELDS) or set(role_to_id.values()) != set(ids):
        raise EditorError("color_regions.json 的 mapping 不是完整的五色一一对应，无法建立编辑基线")
    id_index = {rid: i for i, rid in enumerate(ids)}

    masks: dict[str, np.ndarray] = {}
    shape: tuple[int, int] | None = None
    for role, name in _ROLE_FILE.items():
        path = layer_dir / name
        if path.exists():
            masks[role] = _alpha(path)
            shape = masks[role].shape
    fitted = work / "fitted.png"
    if shape is None and fitted.exists():
        with Image.open(fitted) as im:
            w, h = im.size
        shape = (h, w)
    if shape is None:
        raise EditorError("缺少生成稿与分层蒙版，无法建立编辑基线")
    h, w = shape
    empty = np.zeros((h, w), dtype=bool)
    for role in _ROLE_FILE:
        masks.setdefault(role, empty.copy())
    covered = np.zeros((h, w), dtype=bool)
    for role in ("silk", "copper_mask", "copper", "substrate"):
        covered |= masks[role]
    masks["mask"] = ~covered

    labels = np.zeros((h, w), dtype=np.uint8)
    fallback = id_index[role_to_id["mask"]]
    labels[:, :] = fallback
    # 与 render_outputs 相同的先后顺序：后画的在上，重叠处归上层面。
    for role in _PAINT_ORDER:
        rid = role_to_id.get(role)
        if not rid:
            continue
        labels[masks[role]] = id_index[rid]
    return labels, (w, h)


def _write_label_png(path: Path, labels: np.ndarray, regions: list[dict[str, Any]]) -> None:
    colors = np.array([_rgb(r["hex"]) for r in regions], dtype=np.uint8)
    rgb = colors[labels]
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb, "RGB").save(path, optimize=True)


def _read_label_png(path: Path, regions: list[dict[str, Any]]) -> np.ndarray:
    with Image.open(path) as im:
        rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
    keys = _hex_key(rgb)
    out = np.full(rgb.shape[:2], -1, dtype=np.int16)
    for i, region in enumerate(regions):
        out[keys == _hex_key(np.array(_rgb(region["hex"]), dtype=np.uint8))] = i
    if (out < 0).any():
        raise EditorError("色区图里有未知颜色，可能文件被外部改坏；请重新打开编辑器")
    return out.astype(np.uint8)


def _write_state(out_dir: Path, state: dict[str, Any]) -> None:
    state["revision"] = int(state.get("revision") or 0) + 1
    state["updated_at"] = _now()
    _write_json(_state_path(out_dir), state)


def ensure_editor(out_dir: Path, palette: PcbPalette | None = None) -> dict[str, Any]:
    """读取（或首次建立）编辑状态。只读时创建的文件不会重渲成品。"""
    out_dir = Path(out_dir)
    work = out_dir / "_work"
    meta_path = work / "color_regions.json"
    if not meta_path.exists():
        raise EditorError(f"这个输出目录没有五色识色记录：{meta_path}")
    meta = _read_json(meta_path)
    editor_dir = _editor_dir(out_dir)
    editor_dir.mkdir(parents=True, exist_ok=True)
    state_path = _state_path(out_dir)
    regions = [dict(r) for r in (meta.get("regions") or [])]
    ids = [str(r["id"]) for r in regions]
    if len(ids) != 5:
        raise EditorError("只有 5 色色区图才能进入图像编辑")
    base_path = editor_dir / "base_labels.png"
    if state_path.exists():
        state = _read_json(state_path)
        # 旧版本状态容错：补字段 / 用已有区域 id 约束
        state.setdefault("bindings", {rid: [str(meta.get("mapping", {}).get(rid, "silk"))] for rid in ids})
        state.setdefault("strokes", [])
        state.setdefault("transitions", [])
        state["version"] = STATE_VERSION
        state["revision"] = int(state.get("revision") or 1)
    else:
        labels, _ = _labels_from_initial_layers(out_dir, meta)
        _write_label_png(base_path, labels, regions)
        _write_label_png(editor_dir / "labels.png", labels, regions)
        mapping = meta.get("mapping") or {}
        missing = [rid for rid in ids if rid not in mapping]
        if missing:
            raise EditorError(f"mapping 缺少色区：{missing}")
        state = {
            "version": STATE_VERSION,
            "revision": 1,
            "updated_at": _now(),
            "bindings": {rid: [str(mapping[rid])] for rid in ids},
            "strokes": [],
            "transitions": [],
        }
        _write_json(state_path, state)
    if not (editor_dir / "labels.png").exists():
        labels = _read_label_png(base_path, regions)
        _write_label_png(editor_dir / "labels.png", labels, regions)
    if palette is not None:
        # 调用方可传当前色号库；快照仍是编辑时的优先（任务可离线重渲）。
        pass
    return state


# ---------------------------------------------------------------------------
# 输入校验 / 笔画重放
# ---------------------------------------------------------------------------


def _normalize_bindings(raw: Any, ids: list[str]) -> dict[str, list[str]]:
    if not isinstance(raw, Mapping):
        raise EditorError("bindings 必须是 {色区id: [板层角色]} 对象")
    if set(map(str, raw.keys())) != set(ids):
        raise EditorError(f"bindings 的键必须恰好是色区 id：{ids}")
    out: dict[str, list[str]] = {}
    for rid in ids:
        val = raw[rid]
        if isinstance(val, str):
            val = [val]
        if not isinstance(val, (list, tuple)):
            raise EditorError(f"bindings[{rid}] 必须是角色数组")
        roles: list[str] = []
        for role in val:
            role = str(role)
            if role not in FIELDS:
                raise EditorError(f"未知板层角色：{role}")
            if role not in roles:
                roles.append(role)
        out[rid] = [r for r in FIELDS if r in roles]
    if not any(out.values()):
        raise EditorError("至少要保留一个色区 → 板层的绑定")
    return out


def _norm_point(p: Any, w: int, h: int) -> list[int]:
    if not isinstance(p, (list, tuple)) or len(p) < 2:
        raise EditorError("笔画点必须是 [x, y]")
    try:
        x, y = float(p[0]), float(p[1])
    except (TypeError, ValueError) as exc:
        raise EditorError("笔画点坐标不是数字") from exc
    if not (math.isfinite(x) and math.isfinite(y)):
        raise EditorError("笔画点坐标不是有限数字")
    return [int(round(min(max(x, 0.0), w - 1.0))), int(round(min(max(y, 0.0), h - 1.0)))]


def _normalize_strokes(raw: Any, ids: list[str], w: int, h: int) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise EditorError("strokes 必须是数组")
    if len(raw) > 4000:
        raise EditorError("笔画太多了（上限 4000）")
    out: list[dict[str, Any]] = []
    used: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise EditorError("每一笔必须是对象")
        tool = str(item.get("tool") or "round")
        if tool not in {"leaf", "round", "erase"}:
            raise EditorError(f"未知画笔工具：{tool}")
        points_raw = item.get("points")
        if not isinstance(points_raw, list) or not points_raw:
            raise EditorError("笔画缺少 points")
        if len(points_raw) > 4000:
            raise EditorError("单笔的点太多了（上限 4000）")
        points = [_norm_point(p, w, h) for p in points_raw]
        if tool == "leaf" and len(points) > 2:
            points = [points[0], points[-1]]
        size = float(item.get("size") or max(3.0, min(w, h) * 0.02))
        size = float(min(max(size, 1.0), max(w, h)))
        sid = str(item.get("id") or "")
        if not sid or sid in used:
            j = i + 1
            while f"s{j}" in used:
                j += 1
            sid = f"s{j}"
        used.add(sid)
        entry: dict[str, Any] = {"id": sid, "tool": tool, "points": points, "size": size}
        if tool in {"leaf", "round"}:
            region = str(item.get("region") or "")
            if region not in ids:
                raise EditorError(f"笔画绑定到未知色区：{region!r}")
            entry["region"] = region
        out.append(entry)
    return out


def _leaf_points(p0: list[int], p1: list[int], size: float) -> list[tuple[float, float]]:
    """柳叶笔：两端尖、中间胖的梭形，沿起止点生成多边形。"""
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy)
    radius = size / 2.0
    if length < 0.5:
        return [(x0 + radius * math.cos(a), y0 + radius * math.sin(a))
                for a in np.linspace(0, 2 * math.pi, 20, endpoint=False)]
    nx, ny = -dy / length, dx / length
    ts = np.linspace(0.0, 1.0, 25)
    left: list[tuple[float, float]] = []
    right: list[tuple[float, float]] = []
    for t in ts:
        cx, cy = x0 + dx * t, y0 + dy * t
        half = radius * (math.sin(math.pi * float(t)) ** 0.7)
        left.append((cx + nx * half, cy + ny * half))
        right.append((cx - nx * half, cy - ny * half))
    return left + right[::-1]


def _draw_stroke_shape(draw: ImageDraw.ImageDraw, stroke: Mapping[str, Any], fill: int = 255) -> None:
    tool = stroke["tool"]
    pts = stroke["points"]
    size = float(stroke.get("size") or 8.0)
    if tool == "leaf":
        draw.polygon(_leaf_points(pts[0], pts[-1], size), fill=fill)
        return
    width = max(1, int(round(size)))
    if len(pts) == 1 or (len(pts) == 2 and pts[0] == pts[1]):
        x, y = pts[0]
        r = max(0.5, size / 2.0)
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)
        return
    draw.line([tuple(p) for p in pts], fill=fill, width=width, joint="curve")
    r = max(0.5, size / 2.0)
    for x, y in (pts[0], pts[-1]):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)


def _replay_strokes(base: np.ndarray, strokes: list[dict[str, Any]], ids: list[str]) -> np.ndarray:
    labels = base.astype(np.uint8).copy()
    h, w = labels.shape
    for stroke in strokes:
        shape = Image.new("L", (w, h), 0)
        draw = ImageDraw.Draw(shape)
        _draw_stroke_shape(draw, stroke, 255)
        m = np.asarray(shape, dtype=np.uint8) > 0
        if not m.any():
            continue
        if stroke["tool"] == "erase":
            labels[m] = base[m]
        else:
            labels[m] = ids.index(str(stroke["region"]))
    return labels


# ---------------------------------------------------------------------------
# 过渡区：校验、自动建议
# ---------------------------------------------------------------------------


def _rasterize_polygons(polygons: Any, w: int, h: int) -> np.ndarray:
    im = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(im)
    if not isinstance(polygons, list):
        raise EditorError("polygons 必须是多边形数组")
    for poly in polygons:
        if not isinstance(poly, list) or len(poly) < 3:
            continue
        pts = [tuple(_norm_point(p, w, h)) for p in poly]
        if len(pts) >= 3:
            draw.polygon(pts, fill=255)
    return np.asarray(im, dtype=np.uint8) > 0


def _clampf(v: Any, lo: float, hi: float, default: float) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        x = default
    if not math.isfinite(x):
        x = default
    return float(min(max(x, lo), hi))


def _default_pitch(w: int, h: int) -> int:
    return max(4, int(round(min(w, h) / 96.0)))


def _default_band(w: int, h: int) -> int:
    return max(3, int(round(min(w, h) * _AUTO_BAND_FRACTION)))


def _auto_band_mask(
    labels: np.ndarray, from_index: int, to_index: int, band: int
) -> np.ndarray:
    """自动边界过渡蒙版：真实细带 + 只保留局部连通斑块。

    直接对「所有相邻边界」取 dilate 交集，在细密插画上会覆盖大半张图；而把带孔洞的带
    用 cv2.findContours(RETR_EXTERNAL) 再填多边形，还会把带圈住的整个内部都涂满。
    这里返回真实栅格 mask，并过滤掉连接成整片边界的巨型连通域，只按面积限额取少量
    局部斑块用于「自动建议」；大区域过渡由用户矩形框选决定。
    """
    a = (labels == from_index).astype(np.uint8)
    b = (labels == to_index).astype(np.uint8)
    if not a.any() or not b.any():
        return np.zeros(labels.shape, dtype=bool)
    radius = max(1, int(round(band)))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))
    band_mask = cv2.dilate(a, kernel).astype(bool) & cv2.dilate(b, kernel).astype(bool)
    if not band_mask.any():
        return band_mask
    total_px = labels.size
    min_area = max(24, int(total_px * _AUTO_MIN_COMPONENT_FRACTION))
    max_total = max(min_area, int(total_px * _AUTO_MAX_TOTAL_FRACTION))
    max_single = max(min_area, int(total_px * _AUTO_MAX_COMPONENT_FRACTION))
    n, comp, stats, _ = cv2.connectedComponentsWithStats(band_mask.astype(np.uint8), connectivity=8)
    comps = sorted(
        ((int(stats[k, cv2.CC_STAT_AREA]), k) for k in range(1, n)
         if min_area <= stats[k, cv2.CC_STAT_AREA] <= max_single),
        reverse=True,
    )
    selected: list[int] = []
    chosen_area = 0
    for area, k in comps:
        if chosen_area + area <= max_total:
            selected.append(k)
            chosen_area += area
    if not selected and comps:
        # 简单图里只有一条长直边界时，单个连通域可能略大于总预算；允许取这一个紧凑斑块。
        selected.append(comps[0][1])
    if not selected:
        return np.zeros(labels.shape, dtype=bool)
    return np.isin(comp, selected)


def _normalize_transitions(
    raw: Any,
    ids: list[str],
    w: int,
    h: int,
    role_masks: dict[str, np.ndarray],
    labels: np.ndarray | None = None,
    bindings: Mapping[str, list[str]] | None = None,
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise EditorError("transitions 必须是数组")
    if len(raw) > 200:
        raise EditorError("过渡区太多了（上限 200）")
    out: list[dict[str, Any]] = []
    used: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise EditorError("过渡区必须是对象")
        tid = str(item.get("id") or "")
        if not tid or tid in used:
            j = i + 1
            while f"t{j}" in used:
                j += 1
            tid = f"t{j}"
        used.add(tid)

        from_region = str(item.get("fromRegion") or "")
        to_region = str(item.get("toRegion") or "")
        is_auto = (
            str(item.get("source") or "") == "auto-boundary"
            and from_region in ids and to_region in ids and from_region != to_region
        )
        if is_auto:
            # 自动过渡永远跟随「生成色区 → 当前绑定角色」：用户改了绑定后它不会拿着旧角色继续乱画。
            # 直接用 fromRegion/toRegion（由色区边界动态算细带），旧版 polygons 填满孔洞的坏数据作废。
            current_bindings = bindings or {}
            from_role = _visible_role(from_region, current_bindings)
            to_role = _visible_role(to_region, current_bindings)
            if not from_role or not to_role:
                continue
            polys: list[list[list[int]]] = []
            m: np.ndarray | None = None
        else:
            polys_raw = item.get("polygons")
            if not isinstance(polys_raw, list) or not polys_raw:
                raise EditorError("过渡区缺少 polygons")
            # 手动过渡区：先规范化坐标并过滤空多边形
            polys = []
            for poly in polys_raw:
                if not isinstance(poly, list) or len(poly) < 3:
                    continue
                polys.append([_norm_point(p, w, h) for p in poly])
            if not polys:
                raise EditorError("过渡区至少要有一个有效多边形")
            m = _rasterize_polygons(polys, w, h)
            if not m.any():
                continue
            from_role = item.get("fromRole")
            to_role = item.get("toRole")
            if from_role not in FIELDS or to_role not in FIELDS or from_role == to_role:
                from_role, to_role = _infer_role_pair(m, ids, labels, bindings, role_masks)
        pitch_default = _default_pitch(w, h)
        entry: dict[str, Any] = {
            "id": tid,
            "name": str(item.get("name") or f"过渡 {tid}")[:60],
            "enabled": bool(item.get("enabled", True)),
            "fromRole": str(from_role),
            "toRole": str(to_role),
            "polygons": polys,
            "dotSize": round(_clampf(item.get("dotSize"), 0.25, 2.5, _DEFAULT_DOTSIZE), 3),
            "pitch": int(round(_clampf(item.get("pitch"), 2.0, 512.0, float(pitch_default)))),
            "angle": round(_clampf(item.get("angle"), -360.0, 360.0, _DEFAULT_ANGLE), 2),
            "gradient": round(_clampf(item.get("gradient"), 0.1, 8.0, _DEFAULT_GRADIENT), 3),
        }
        if is_auto:
            entry.update({
                "source": "auto-boundary",
                "fromRegion": from_region,
                "toRegion": to_region,
                "band": int(round(_clampf(item.get("band"), 2.0, 80.0, float(_default_band(w, h))))),
            })
        else:
            if item.get("source"):
                entry["source"] = str(item["source"])[:30]
            if item.get("fromRegion") and item.get("toRegion"):
                entry["fromRegion"] = str(item["fromRegion"])
                entry["toRegion"] = str(item["toRegion"])
        out.append(entry)
    return out


def _infer_role_pair(
    m: np.ndarray,
    ids: list[str],
    labels: np.ndarray | None,
    bindings: Mapping[str, list[str]] | None,
    role_masks: Mapping[str, np.ndarray],
) -> tuple[str, str]:
    """手动框选没填交接层时：取框内面积最大的两个生成色区，各取它可见的主角色。

    这样即使某个色区一对多绑了多个角色，也不会把同一色区的两个角色当成「两个交接图层」。
    """
    picks: list[str] = []
    if labels is not None and bindings is not None:
        ranked = sorted(
            ((int((m & (labels == i)).sum()), i) for i in range(len(ids))),
            key=lambda x: (-x[0], x[1]),
        )
        for count, i in ranked:
            if count <= 0:
                continue
            rid = ids[i]
            bound = bindings.get(rid, [])
            order = [_visible_role(rid, bindings)] + [r for r in reversed(_PAINT_ORDER) if r in bound]
            for role in order:
                if role and role not in picks:
                    picks.append(role)
                    break
            if len(picks) >= 2:
                return picks[0], picks[1]
    counts = sorted(
        ((int((m & role_masks[role]).sum()), -FIELDS.index(role), role)
         for role in FIELDS if role_masks.get(role) is not None),
        reverse=True,
    )
    for _, _, role in counts:
        if role not in picks:
            picks.append(role)
        if len(picks) >= 2:
            break
    for role in ("copper_mask", "mask"):
        if len(picks) < 2 and role not in picks:
            picks.append(role)
    return picks[0], picks[1]


def _role_masks_from_labels(
    labels: np.ndarray, ids: list[str], bindings: Mapping[str, list[str]]
) -> dict[str, np.ndarray]:
    masks = {role: np.zeros(labels.shape, dtype=bool) for role in FIELDS}
    for i, rid in enumerate(ids):
        lm = labels == i
        for role in bindings.get(rid, []):
            masks[role] |= lm
    return masks


def _apply_transitions(
    role_masks: Mapping[str, np.ndarray],
    transitions: list[dict[str, Any]],
    palette: PcbPalette,
    *,
    labels: np.ndarray | None = None,
    ids: list[str] | None = None,
) -> tuple[dict[str, np.ndarray], list[str]]:
    """在角色蒙版上应用波点过渡（原地复制后修改）。返回 (masks, warnings)。"""
    masks = {k: v.copy() for k, v in role_masks.items()}
    warnings: list[str] = []
    h, w = next(iter(masks.values())).shape
    for tr in transitions:
        if not tr.get("enabled", True):
            continue
        a, b = tr["fromRole"], tr["toRole"]
        if a == b:
            warnings.append(f"过渡 {tr['id']}：交接的两个图层相同，已跳过")
            continue
        if not palette.enabled.get(a, True) or not palette.enabled.get(b, True):
            warnings.append(f"过渡 {tr['id']}：交接图层有一个已在色卡里取消勾选，已跳过")
            continue
        if (
            tr.get("source") == "auto-boundary" and labels is not None and ids is not None
            and tr.get("fromRegion") in ids and tr.get("toRegion") in ids
        ):
            i = ids.index(str(tr["fromRegion"]))
            j = ids.index(str(tr["toRegion"]))
            band = int(round(_clampf(tr.get("band"), 2.0, 80.0, float(_default_band(w, h)))))
            m = _auto_band_mask(labels, i, j, band)
        else:
            m = _rasterize_polygons(tr.get("polygons") or [], w, h)
        if not m.any():
            continue
        # 判定「确实覆盖两个交接图层」：框内两层都必须有像素
        if not (m & masks[a]).any() or not (m & masks[b]).any():
            warnings.append(f"过渡 {tr['id']}：过渡区内没有同时覆盖「{a}」和「{b}」两层，已跳过")
            continue
        d_a = cv2.distanceTransform((~masks[a]).astype(np.uint8), cv2.DIST_L2, 5)
        d_b = cv2.distanceTransform((~masks[b]).astype(np.uint8), cv2.DIST_L2, 5)
        s = d_a.astype(np.float32) - d_b.astype(np.float32)  # A 侧为负，B 侧为正
        vals = s[m]
        lo, hi = np.percentile(vals, [1.0, 99.0])
        if not np.isfinite(lo) or not np.isfinite(hi) or hi - lo <= 1e-6:
            t = np.full((h, w), 0.5, dtype=np.float32)
        else:
            t = np.clip((s - lo) / (hi - lo), 0.0, 1.0).astype(np.float32)
        # 渐变率：1 = 线性贯穿过渡区；越大越中间突变（更像硬边），越小越平缓
        tc = np.clip((t - 0.5) * float(tr.get("gradient", _DEFAULT_GRADIENT)) + 0.5, 0.0, 1.0)

        color_a = palette.color(a)
        color_b = palette.color(b)
        ga, gb = _gray(color_a), _gray(color_b)
        if abs(ga - gb) < 1e-6:
            # 灰度完全相同：按 from → to 的方向，以小点把 from 褪去。
            ink, paper = a, b
            cov = 1.0 - tc
        else:
            g_mix = ga * (1.0 - tc) + gb * tc  # 两个交接层灰度之间的线性混合
            hi_g, lo_g = max(ga, gb), min(ga, gb)
            ink = a if ga < gb else b
            paper = b if ink == a else a
            cov = (hi_g - g_mix) / (hi_g - lo_g)  # 深色做墨点，浅色做底
        # 点大小 = 覆盖率的幂次调节（端点仍保持纯色，不把两层边界破坏）
        dot_size = float(tr.get("dotSize", _DEFAULT_DOTSIZE))
        cov = np.clip(cov, 0.0, 1.0) ** (1.0 / max(dot_size, 0.05))

        # 只算包围盒里的点阵；点阵旋转 angle 度
        ys, xs = np.nonzero(m)
        y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
        yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
        theta = math.radians(float(tr.get("angle", _DEFAULT_ANGLE)))
        pitch = float(max(2, int(tr.get("pitch", _default_pitch(w, h)))))
        u = (xx * math.cos(theta) + yy * math.sin(theta)) / pitch
        v = (-xx * math.sin(theta) + yy * math.cos(theta)) / pitch
        # 阈值点阵场：0..1 的余弦波；cov 是深色墨点的面积覆盖率（0..1）
        field = (np.cos(2.0 * math.pi * u) + np.cos(2.0 * math.pi * v) + 2.0) / 4.0
        cov_sub = cov[y0:y1, x0:x1]
        m_sub = m[y0:y1, x0:x1]
        dot_sub = (field < cov_sub) & m_sub
        dot_sub |= (cov_sub >= 1.0) & m_sub
        dot_sub &= (cov_sub > 0.0) | (cov_sub >= 1.0)
        dot_full = np.zeros((h, w), dtype=bool)
        dot_full[y0:y1, x0:x1] = dot_sub

        for role in FIELDS:
            masks[role] &= ~m
        masks[ink] |= dot_full
        masks[paper] |= m & ~dot_full
    return masks, warnings


def _visible_role(rid: str, bindings: Mapping[str, list[str]]) -> str | None:
    """该生成色区在成品里最上面的一层（用于自动过渡的默认交接层）。"""
    for role in reversed(_PAINT_ORDER):
        if role in bindings.get(rid, []):
            return role
    return None


def editor_snapshot(out_dir: Path, *, warnings: list[str] | None = None, metrics: dict | None = None) -> dict[str, Any]:
    """给前端的完整编辑器状态（路径为绝对路径，图片通过 /pcb/file 取）。"""
    out_dir = Path(out_dir)
    state = ensure_editor(out_dir)
    meta = _read_json(out_dir / "_work" / "color_regions.json")
    region_ids = [str(r["id"]) for r in (meta.get("regions") or [])]
    # 旧版自动过渡把带孔洞的边界 contour 填成了整片多边形，角色也不会跟随绑定变化；
    # 打开旧作品时按当前绑定 / 色区自动重算一次（revision 递增）。
    cut_bindings = state.get("bindings") or {}
    for tr in state.get("transitions") or []:
        if (tr.get("source") == "auto-boundary" and tr.get("fromRegion") in region_ids
                and tr.get("toRegion") in region_ids):
            want_from = _visible_role(str(tr["fromRegion"]), cut_bindings)
            want_to = _visible_role(str(tr["toRegion"]), cut_bindings)
            if (tr.get("polygons") or "band" not in tr
                    or tr.get("fromRole") != want_from or tr.get("toRole") != want_to):
                return apply_editor(out_dir, {
                    "bindings": cut_bindings,
                    "strokes": state.get("strokes") or [],
                    "transitions": state.get("transitions") or [],
                })
    w, h = _image_size(out_dir)
    regions = [dict(r) for r in (meta.get("regions") or [])]
    labels = _read_label_png(_editor_dir(out_dir) / "labels.png", regions)
    total = max(1, labels.size)
    shares = [round(float((labels == i).sum()) / total, 6) for i in range(len(regions))]
    regs = [{"id": r["id"], "hex": r["hex"], "share": shares[i],
             "baseShare": r.get("share", shares[i])} for i, r in enumerate(regions)]
    palette = palette_from_snapshot(meta.get("palette") or {})
    payload = {
        "regions": regs,
        "mapping": meta.get("mapping") or {},
        "auto": False,
        "bindings": state["bindings"],
        "editor": True,
        "disabled_roles": [name for name in FIELDS if not palette.enabled.get(name, True)],
    }
    if metrics is None:
        # 只读快照不必重渲；用现有转换图尺寸与上次已知指标即可。coverage 从现有 fail-safe。
        metrics = _read_saved_metrics(out_dir)
    return {
        "out_dir": str(out_dir),
        "revision": state.get("revision", 1),
        "updated_at": state.get("updated_at", ""),
        "width": w,
        "height": h,
        "fitted": str(out_dir / "_work" / "fitted.png"),
        "labels": str(_editor_dir(out_dir) / "labels.png"),
        "base_labels": str(_editor_dir(out_dir) / "base_labels.png"),
        "preview": str(out_dir / "00_转换图.png"),
        "regions": regs,
        "bindings": state["bindings"],
        "defaultBindings": _default_bindings(meta),
        "strokes": state["strokes"],
        "transitions": state["transitions"],
        "palette": meta.get("palette") or {},
        "coverage": metrics.get("coverage") or {},
        "fragments": metrics.get("fragments") or {},
        "color_regions": payload,
        "warnings": warnings or [],
    }


def _default_bindings(meta: dict[str, Any]) -> dict[str, list[str]]:
    return {str(r["id"]): [str(meta.get("mapping", {}).get(r["id"], "silk"))]
            for r in (meta.get("regions") or [])}


def _read_saved_metrics(out_dir: Path) -> dict[str, Any]:
    rows: Any = []
    for candidate in (out_dir.parent / "results.json", out_dir / "results.json"):
        try:
            rows = json.loads(candidate.read_text(encoding="utf-8"))
            break
        except (OSError, ValueError):
            continue
    want = str(out_dir.resolve()).casefold()
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict) and row.get("out_dir") and str(Path(row["out_dir"]).resolve()).casefold() == want:
                return {"coverage": row.get("coverage") or {}, "fragments": row.get("fragments") or {}}
    return {}


def _write_final_layer_masks(out_dir: Path, masks: Mapping[str, np.ndarray], palette: PcbPalette) -> None:
    layer_dir = out_dir / "_work" / "layers"
    layer_dir.mkdir(parents=True, exist_ok=True)
    # 与旧分层文件同名同色，只是根据编辑后的蒙版重新画；render_outputs 只读 alpha。
    write_layer(masks["silk"], palette.silk, layer_dir / FILES["silk"])
    write_layer(masks["copper_mask"] | masks["copper"], palette.copper_mask, layer_dir / FILES["copper"])
    write_layer(masks["copper"], palette.copper, layer_dir / FILES["gold"])
    write_layer(masks["substrate"], palette.substrate, layer_dir / FILES["substrate"])
    # 手工编辑后的像素不再对应旧 SVG / manifest，删除以免被误当成当前制造文件。
    for name in ("layer_manifest.json", "white_silkscreen.svg", "purple_top_art.svg",
                 "gold_exposed_copper.svg", "substrate_exposed.svg"):
        p = layer_dir / name
        if p.exists():
            p.unlink()


def apply_editor(
    out_dir: Path, payload: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """保存一次编辑并重渲成品（不重新生图）。返回最新编辑器快照。"""
    out_dir = Path(out_dir)
    state = ensure_editor(out_dir)
    meta = _read_json(out_dir / "_work" / "color_regions.json")
    requested_palette = payload.get("palette") if isinstance(payload, Mapping) else None
    if requested_palette is not None and str(requested_palette).strip() != "":
        slug = str(requested_palette).strip()
        try:
            palette = PaletteLibrary.load().get(slug)
        except Exception as exc:  # noqa: BLE001
            raise EditorError(f"未知的 PCB 色系：{slug}") from exc
        # 切换 PCB 色系后把新快照写进 color_regions.json；之后不带 palette 的编辑沿用此快照。
        meta["palette"] = palette_snapshot(palette)
    else:
        palette = palette_from_snapshot(meta.get("palette") or {})
    regions = [dict(r) for r in (meta.get("regions") or [])]
    ids = [str(r["id"]) for r in regions]
    w, h = _image_size(out_dir)
    payload = dict(payload or {})

    bindings = _normalize_bindings(payload.get("bindings", state["bindings"]), ids)
    strokes = _normalize_strokes(payload.get("strokes", state["strokes"]), ids, w, h)
    base = _read_label_png(_editor_dir(out_dir) / "base_labels.png", regions)
    labels = _replay_strokes(base, strokes, ids)

    role_masks = _role_masks_from_labels(labels, ids, bindings)
    transitions = _normalize_transitions(
        payload.get("transitions", state["transitions"]), ids, w, h, role_masks, labels, bindings
    )
    final_masks, warnings = _apply_transitions(role_masks, transitions, palette, labels=labels, ids=ids)

    _write_label_png(_editor_dir(out_dir) / "labels.png", labels, regions)
    layer_dir = out_dir / "_work" / "layers"
    _write_final_layer_masks(out_dir, final_masks, palette)
    metrics = render_outputs(layer_dir, palette, out_dir)

    state.update({"version": STATE_VERSION, "bindings": bindings, "strokes": strokes, "transitions": transitions})
    _write_state(out_dir, state)

    meta["editor"] = True
    meta["bindings"] = bindings
    meta["editor_revision"] = state["revision"]
    _write_json(out_dir / "_work" / "color_regions.json", meta)

    payload_color = editor_color_payload(meta, palette)
    _update_results_json(out_dir, {
        "palette": palette.slug,
        "coverage": metrics["coverage"],
        "fragments": metrics["fragments"],
        "color_regions": payload_color,
    })

    snap = editor_snapshot(out_dir, warnings=warnings, metrics=metrics)
    snap["suggested"] = payload.get("_suggested") or []
    return snap


def editor_color_payload(meta: dict[str, Any], palette: PcbPalette) -> dict[str, Any]:
    return {
        "regions": [dict(r) for r in (meta.get("regions") or [])],
        "mapping": meta.get("mapping") or {},
        "auto": False,
        "bindings": meta.get("bindings") or {},
        "editor": True,
        "disabled_roles": [name for name in FIELDS if not palette.enabled.get(name, True)],
    }


def _next_transition_id(transitions: list[dict[str, Any]]) -> str:
    used = {str(t.get("id")) for t in transitions}
    i = 1
    while f"t{i}" in used:
        i += 1
    return f"t{i}"


def suggest_transitions(out_dir: Path, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """按当前色区边界自动添加少量「局部」波点过渡带（结果仍可手改）。

    旧版会沿所有边界取 dilate 带再转 contour，既会把带圈住的内部填满，也会在复杂插画上
    覆盖大半张图。现在不存 polygon，而是给 fromRegion/toRegion + band，每次从当前 labels
    动态算真实细带蒙版，并过滤巨型边界网、限制总面积（见 ``_auto_band_mask``）。
    """
    out_dir = Path(out_dir)
    payload = dict(payload or {})
    state = ensure_editor(out_dir)
    meta = _read_json(out_dir / "_work" / "color_regions.json")
    regions = [dict(r) for r in (meta.get("regions") or [])]
    ids = [str(r["id"]) for r in regions]
    w, h = _image_size(out_dir)
    labels = _read_label_png(_editor_dir(out_dir) / "labels.png", regions)
    bindings = _normalize_bindings(state["bindings"], ids)
    band = int(round(_clampf(payload.get("band"), 2.0, 80.0, float(_default_band(w, h)))))
    limit = int(round(_clampf(payload.get("limit"), 1.0, 12.0, 6.0)))
    min_adj = max(8, int(min(w, h) * 0.01))

    existing = list(state["transitions"])
    seen_pairs = {(str(t.get("fromRegion")), str(t.get("toRegion"))) for t in existing
                  if t.get("fromRegion") and t.get("toRegion")}
    candidates: list[tuple[int, int, int]] = []
    for i in range(len(ids)):
        a = labels == i
        if not a.any():
            continue
        for j in range(i + 1, len(ids)):
            b = labels == j
            if not b.any():
                continue
            # 4 邻域接触的边界长度（近似）
            nb = np.zeros_like(a)
            nb[:, :-1] |= a[:, 1:]
            nb[:, 1:] |= a[:, :-1]
            nb[:-1, :] |= a[1:, :]
            nb[1:, :] |= a[:-1, :]
            adj = int((nb & b).sum())
            if adj < min_adj:
                continue
            ra, rb = _visible_role(ids[i], bindings), _visible_role(ids[j], bindings)
            if not ra or not rb or ra == rb:
                continue
            if (ids[i], ids[j]) in seen_pairs:
                continue
            candidates.append((adj, i, j))
    candidates.sort(reverse=True, key=lambda x: x[0])
    added: list[str] = []
    for _adj, i, j in candidates:
        if len(added) >= limit:
            break
        band_mask = _auto_band_mask(labels, i, j, band)
        if int(band_mask.sum()) < 12:
            continue
        ra, rb = _visible_role(ids[i], bindings), _visible_role(ids[j], bindings)
        if not ra or not rb or ra == rb:
            continue
        tid = _next_transition_id(existing)
        existing.append({
            "id": tid,
            "name": f"自动过渡 {ids[i]}↔{ids[j]}",
            "enabled": True,
            "fromRole": ra,
            "toRole": rb,
            "fromRegion": ids[i],
            "toRegion": ids[j],
            "source": "auto-boundary",
            "polygons": [],
            "band": band,
            "dotSize": _DEFAULT_DOTSIZE,
            "pitch": _default_pitch(w, h),
            "angle": _DEFAULT_ANGLE,
            "gradient": _DEFAULT_GRADIENT,
        })
        added.append(tid)
    if not added:
        return editor_snapshot(out_dir, warnings=["没有找到新的局部相邻色区边界，未添加过渡区（可改用矩形过渡区）"])
    result = apply_editor(out_dir, {
        "bindings": state["bindings"],
        "strokes": state["strokes"],
        "transitions": existing,
    })
    result["suggested"] = added
    return result


__all__ = [
    "EditorError",
    "apply_editor",
    "editor_snapshot",
    "ensure_editor",
    "suggest_transitions",
]
