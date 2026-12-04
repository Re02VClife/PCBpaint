"""Layer Manifest 生成、写盘、读回与手写 schema 校验。

Manifest 是"视觉图层 → PCB 制造语义"的唯一凭据：EDA 阶段只按本文件里的
``eda`` 块执行，不做二次判断。因此这里有两条不可妥协的规则：

1. **结构严格对齐** ``schemas/layer_manifest.schema.json``。schema 顶层是
   ``additionalProperties: false``，所以不要往顶层塞 ``manufacturing_layers``
   之类的自定义块——视觉层到制造层的合并关系用 ``eda.target`` + ``eda.notes``
   表达（例如 ``white_silkscreen`` 的 target 是 ``TOP_SILKSCREEN``，
   notes 里写明"合并进制造层 top_silkscreen"）。
2. **负空间必须如实标注**：``negative_space`` 的 ``eda.supported`` 强制为
   ``false``。它不落层，只是布尔依据；把它当能制造的层上报等于骗人。

不引入 ``jsonschema`` 依赖：校验逻辑手写在 :func:`validate_manifest` 里，
只覆盖 schema 实际用到的关键字（required / type / enum / pattern /
additionalProperties / minimum / maximum）。
"""

from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Config
from .errors import ManifestError
from .hashing import sha256_file, sha256_json
from .layer_specs import LAYER_SPECS, MANUFACTURING_SPECS, LayerSpec

__all__ = [
    "build_manifest",
    "write_manifest",
    "read_manifest",
    "validate_manifest",
    "manifest_sha256",
    "MANIFEST_VERSION",
]

MANIFEST_VERSION = "1.0"

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)

#: schema 允许的键（additionalProperties: false 的全部白名单）
_TOP_KEYS = frozenset(
    {"version", "generated_at", "board", "canvas", "palette", "source", "layers", "validation"}
)
_BOARD_KEYS = frozenset({"width_mm", "height_mm", "dpi", "units"})
_CANVAS_KEYS = frozenset({"width_px", "height_px", "origin"})
_LAYER_KEYS = frozenset(
    {"name", "type", "role", "color", "png", "svg", "sha256", "stats", "eda"}
)
_EDA_KEYS = frozenset({"supported", "action", "target", "layer_id", "notes"})
_TOP_REQUIRED = ("version", "generated_at", "board", "canvas", "palette", "layers", "validation")
_LAYER_REQUIRED = ("name", "type", "png", "svg", "color", "eda")
_VALIDATION_REQUIRED = ("alignment", "dimensions", "geometry", "manufacturing_rules")

#: layer_specs 里的 kind → schema 的 type 枚举
_TYPE_MAP = {
    "silkscreen": "silkscreen",
    "copper": "copper",
    "negative": "negative_space",
    "negative_space": "negative_space",
}

_STATS_INT_KEYS = ("pixels", "fragments", "contours", "vertices")
_STATS_NUM_KEYS = ("coverage", "min_feature_mm")


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------


def _now_iso() -> str:
    """UTC 时间，秒级，``Z`` 结尾（schema 的 format=date-time）。"""

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _jsonable(value: Any) -> Any:
    """把 numpy 标量 / Path 转成可 JSON 序列化的基本类型。"""

    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, str)) or value is None:
        return value
    # numpy 标量
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return _jsonable(item())
        except Exception:  # pragma: no cover
            return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    return str(value)


def _file_name(value: Any) -> str:
    """manifest 里只记文件名：它和 PNG/SVG 放在同一目录，绝对路径不可迁移。"""

    text = str(value)
    if "/" in text or "\\" in text:
        return Path(text).name
    return text


def _resolve_spec(entry: dict) -> LayerSpec | None:
    for candidate in (entry.get("key"), entry.get("name")):
        if isinstance(candidate, str) and candidate:
            if candidate in LAYER_SPECS:
                return LAYER_SPECS[candidate]
            for spec in LAYER_SPECS.values():
                if spec.name == candidate:
                    return spec
    return None


# --------------------------------------------------------------------------
# 构建
# --------------------------------------------------------------------------


def _hash_entry(
    path_value: Any, provided: Any, label: str, image: Path | None
) -> str:
    """优先用调用方提供的哈希，其次对真实文件计算；两者都没有就报错。

    ``layers[].png`` 习惯只写文件名（与 manifest 同目录），所以这里不假设
    文件就在 cwd：依次试 ``image`` 同目录、``<image 的上一级>/layers``
    （本项目 ``ProjectPaths`` 的布局：``final/`` 与 ``layers/`` 同级）、cwd。
    """

    if isinstance(provided, str) and provided:
        if not _SHA_RE.match(provided):
            raise ManifestError(f"{label} 的 sha256 不是 64 位小写十六进制：{provided!r}")
        return provided

    located = _locate_file(path_value, image)
    if located is not None:
        return sha256_file(located)

    tried = []
    if image is not None:
        source = Path(image)
        tried.append(str(source.parent / str(path_value)))
        tried.append(str(source.parent.parent / "layers" / str(path_value)))
    tried.append(str(Path.cwd() / str(path_value)))
    raise ManifestError(
        f"{label} 文件不存在，也没有提供现成 sha256：{path_value}。"
        f"已尝试：{tried}。manifest 必须绑定真实产物，不允许留空"
    )


def _locate_file(value: Any, image: Path | None) -> Path | None:
    """把 manifest 里的相对文件名解析到真实文件；解析不到返回 None。"""

    raw = Path(str(value))
    if raw.is_absolute():
        return raw if raw.is_file() else None

    candidates: list[Path] = []
    if image is not None:
        source = Path(image)
        candidates.append(source.parent / raw)
        candidates.append(source.parent.parent / "layers" / raw)
    candidates.append(Path.cwd() / raw)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _build_eda(entry: dict, spec: LayerSpec | None, layer_type: str) -> dict:
    if spec is not None:
        eda: dict[str, Any] = {
            "supported": bool(spec.supported),
            "action": spec.action,
            "target": spec.manufacturing,
            "layer_id": spec.layer_id,
            "notes": spec.notes or "",
        }
    else:
        eda = {
            "supported": False,
            "action": None,
            "target": None,
            "layer_id": None,
            "notes": "layer_specs 未定义该图层，无法判断制造语义",
        }

    override = entry.get("eda")
    if isinstance(override, dict):
        for key in _EDA_KEYS:
            if key in override:
                eda[key] = override[key]

    # 合并关系必须写清楚：视觉层 → 哪个制造层、用什么 action 落层
    extra: list[str] = []
    if spec is not None and spec.merges_into:
        manufacturing = MANUFACTURING_SPECS.get(spec.merges_into)
        if manufacturing is not None:
            extra.append(
                f"视觉层 {spec.key} 合并进制造层 {manufacturing.key}"
                f"（{manufacturing.target}，layer {manufacturing.layer_id}，"
                f"{manufacturing.action}）"
            )
        else:  # pragma: no cover - layer_specs 自洽性由它自己的测试保证
            extra.append(f"视觉层 {spec.key} 合并进未知制造层 {spec.merges_into}")
    if layer_type == "negative_space":
        extra.append("负空间不落层，仅作为铜层挖空/丝印留白的布尔依据")

    notes = eda.get("notes") or ""
    merged = "；".join([part for part in [notes, *extra] if part])
    eda["notes"] = merged
    return {key: eda.get(key) for key in ("supported", "action", "target", "layer_id", "notes")}


def _build_layer(entry: dict, visual_stats: dict[str, dict], image: Path | None) -> dict:
    if not isinstance(entry, dict):
        raise ManifestError(f"layers 的每一项必须是字典，收到 {type(entry).__name__}")

    spec = _resolve_spec(entry)
    name = entry.get("name") or (spec.name if spec else None)
    if not isinstance(name, str) or not name:
        raise ManifestError(f"图层缺少 name，且无法从 layer_specs 推断：{entry!r}")

    raw_kind = entry.get("type") or (spec.kind if spec else None)
    if raw_kind is None:
        raise ManifestError(f"图层 {name!r} 缺少 type，且 layer_specs 未定义")
    layer_type = _TYPE_MAP.get(str(raw_kind))
    if layer_type is None:
        raise ManifestError(
            f"图层 {name!r} 的 type={raw_kind!r} 不在 "
            f"{sorted(set(_TYPE_MAP.values()))} 之内"
        )

    color = entry.get("color") or (spec.color if spec else "#FFFFFF")
    if not isinstance(color, str) or not _COLOR_RE.match(color):
        raise ManifestError(f"图层 {name!r} 的 color 必须是 #RRGGBB，收到 {color!r}")

    png = entry.get("png")
    if not png:
        raise ManifestError(f"图层 {name!r} 缺少 png 字段")
    svg = entry.get("svg")

    stats: dict[str, Any] = {}
    key = entry.get("key") or (spec.key if spec else None)
    for source in (visual_stats.get(name), visual_stats.get(key)):
        if isinstance(source, dict):
            stats.update(source)
    if isinstance(entry.get("stats"), dict):
        stats.update(entry["stats"])
    stats = {str(k): _jsonable(v) for k, v in stats.items() if v is not None}

    provided_sha = entry.get("sha256") if isinstance(entry.get("sha256"), dict) else {}
    hashes: dict[str, str] = {
        "png": _hash_entry(png, provided_sha.get("png"), f"{name}.png", image),
    }
    if svg:
        hashes["svg"] = _hash_entry(svg, provided_sha.get("svg"), f"{name}.svg", image)

    return {
        "name": name,
        "type": layer_type,
        "role": str(entry.get("role") or (spec.role if spec else "")),
        "color": color,
        "png": _file_name(png),
        "svg": _file_name(svg) if svg else None,
        "sha256": hashes,
        "stats": stats,
        "eda": _build_eda(entry, spec, layer_type),
    }


def _build_validation(validation: dict | None) -> dict:
    if validation is None:
        validation = {}
    if not isinstance(validation, dict):
        raise ManifestError(f"validation 必须是字典，收到 {type(validation).__name__}")

    block: dict[str, Any] = {
        key: bool(validation.get(key, False)) for key in _VALIDATION_REQUIRED
    }
    raw_issues = validation.get("issues")
    if raw_issues is None:
        block["issues"] = []
    elif isinstance(raw_issues, (list, tuple)):
        block["issues"] = [str(item) for item in raw_issues]
    else:
        raise ManifestError("validation.issues 必须是字符串列表")

    for key, value in validation.items():
        if key in block or key == "issues":
            continue
        block[str(key)] = _jsonable(value)
    return block


def build_manifest(
    *,
    config: Config,
    image: Path,
    image_sha256: str,
    layers: list[dict],
    validation: dict,
    visual_stats: dict[str, dict],
) -> dict:
    """组装完整 manifest 并立即自校验。

    ``layers`` 每项至少要有 ``png``；``name``/``type``/``color``/``role``/
    ``eda`` 可省略——能从 :mod:`pcb_art.layer_specs` 推断的都会补上。
    ``visual_stats`` 的键可以是视觉键（``white``）或图层名
    （``white_silkscreen``），会被合并进对应层的 ``stats``。

    生成后若结构不合 schema 直接抛 :class:`ManifestError`：宁可在这里失败，
    也不要把一份 EDA 阶段会误读的 manifest 写进磁盘。
    """

    if not isinstance(image_sha256, str) or not _SHA_RE.match(image_sha256):
        raise ManifestError(f"image_sha256 必须是 64 位小写十六进制，收到 {image_sha256!r}")
    if not isinstance(layers, list) or not layers:
        raise ManifestError("layers 必须是非空列表")
    if not isinstance(visual_stats, dict):
        raise ManifestError("visual_stats 必须是 {图层: 统计} 字典")

    board = config.board
    # 自己从 mm + dpi 推画布像素，而不是读 board.width_px：pipeline 传进来的
    # 是只暴露 width_mm/height_mm/dpi/units 的 shim，不一定有那个 property。
    width_px = round(float(board.width_mm) / 25.4 * int(board.dpi))
    height_px = round(float(board.height_mm) / 25.4 * int(board.dpi))
    manifest = {
        "version": MANIFEST_VERSION,
        "generated_at": _now_iso(),
        "board": {
            "width_mm": float(board.width_mm),
            "height_mm": float(board.height_mm),
            "dpi": int(board.dpi),
            "units": str(board.units),
        },
        "canvas": {
            "width_px": int(width_px),
            "height_px": int(height_px),
            "origin": "top_left",
        },
        "palette": config.palette.as_dict(),
        "source": {
            # source 是"来源记录"，保留调用方给的路径（含目录）便于追溯；
            # 而 layers 的 png/svg 与 manifest 同目录，只记文件名。
            "image": str(image),
            "sha256": image_sha256,
        },
        "layers": [_build_layer(entry, visual_stats, Path(image)) for entry in layers],
        "validation": _build_validation(validation),
    }

    problems = validate_manifest(manifest)
    if problems:
        raise ManifestError(
            "生成的 manifest 不符合 schema/layers 语义：" + "；".join(problems)
        )
    return manifest


# --------------------------------------------------------------------------
# 读写
# --------------------------------------------------------------------------


def write_manifest(manifest: dict, dest: Path) -> Path:
    """写 ``layer_manifest.json``（UTF-8、2 空格缩进、原子替换）。"""

    problems = validate_manifest(manifest)
    if problems:
        raise ManifestError("拒绝写出不合规的 manifest：" + "；".join(problems))

    path = Path(dest)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():  # pragma: no cover - 正常路径上 replace 已把它移走
            tmp.unlink(missing_ok=True)
    return path


def read_manifest(dest: Path) -> dict:
    """读回 manifest。JSON 坏了抛 :class:`ManifestError`，不做静默修复。"""

    path = Path(dest)
    if not path.exists():
        raise ManifestError(f"manifest 不存在：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ManifestError(f"manifest 不是合法 JSON：{path}（{exc}）") from exc
    except OSError as exc:
        raise ManifestError(f"无法读取 manifest：{path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"manifest 顶层必须是对象，实际是 {type(data).__name__}")
    return data


def manifest_sha256(manifest: dict) -> str:
    """manifest 内容的规范化哈希（键排序、紧凑分隔符）。"""

    if not isinstance(manifest, dict):
        raise ManifestError("manifest 必须是字典")
    try:
        return sha256_json(manifest)
    except (TypeError, ValueError) as exc:
        raise ManifestError(f"manifest 含无法序列化的内容，无法计算哈希：{exc}") from exc


# --------------------------------------------------------------------------
# 手写 schema 校验
# --------------------------------------------------------------------------


def _check_unknown(
    problems: list[str], block: dict, allowed: frozenset[str], where: str
) -> None:
    for key in block:
        if key not in allowed:
            problems.append(
                f"{where} 出现 schema 不允许的字段 {key!r}"
                f"（additionalProperties:false，允许：{sorted(allowed)}）"
            )


def _check_str(
    problems: list[str], value: Any, where: str, *, nullable: bool = False
) -> None:
    if value is None and nullable:
        return
    if not isinstance(value, str):
        problems.append(f"{where} 必须是字符串，实际 {type(value).__name__}")


def validate_manifest(manifest: dict) -> list[str]:
    """手写校验 manifest 是否满足 ``schemas/layer_manifest.schema.json``。

    返回违反项的中文描述列表；空列表 = 通过。只覆盖 schema 实际用到的关键字，
    不追求通用 JSON Schema 兼容。
    """

    problems: list[str] = []
    if not isinstance(manifest, dict):
        return [f"manifest 顶层必须是对象，实际是 {type(manifest).__name__}"]

    _check_unknown(problems, manifest, _TOP_KEYS, "顶层")

    for key in _TOP_REQUIRED:
        if key not in manifest:
            problems.append(f"顶层缺少必填字段 {key!r}")

    version = manifest.get("version")
    if "version" in manifest:
        _check_str(problems, version, "version")
        if isinstance(version, str) and not version:
            problems.append("version 不能是空字符串")

    generated_at = manifest.get("generated_at")
    if "generated_at" in manifest:
        if not isinstance(generated_at, str):
            problems.append("generated_at 必须是字符串")
        elif not _DATETIME_RE.match(generated_at):
            problems.append(
                f"generated_at 必须是 ISO-8601 UTC 时间（如 2026-01-01T00:00:00Z），"
                f"收到 {generated_at!r}"
            )

    # ---- board ----
    board = manifest.get("board")
    if "board" in manifest:
        if not isinstance(board, dict):
            problems.append("board 必须是对象")
        else:
            _check_unknown(problems, board, _BOARD_KEYS, "board")
            for key in ("width_mm", "height_mm"):
                if key not in board:
                    problems.append(f"board 缺少必填字段 {key!r}")
                elif not _is_number(board[key]):
                    problems.append(f"board.{key} 必须是数字")
                elif float(board[key]) <= 0:
                    problems.append(f"board.{key} 必须大于 0")
            if "dpi" not in board:
                problems.append("board 缺少必填字段 'dpi'")
            elif not _is_integer(board["dpi"]):
                problems.append("board.dpi 必须是整数")
            elif int(board["dpi"]) < 1:
                problems.append("board.dpi 必须 >= 1")
            if "units" not in board:
                problems.append("board 缺少必填字段 'units'")
            elif board["units"] not in ("mil", "mm"):
                problems.append(f"board.units 只能是 'mil' 或 'mm'，收到 {board['units']!r}")

    # ---- canvas ----
    canvas = manifest.get("canvas")
    if "canvas" in manifest:
        if not isinstance(canvas, dict):
            problems.append("canvas 必须是对象")
        else:
            _check_unknown(problems, canvas, _CANVAS_KEYS, "canvas")
            for key in ("width_px", "height_px"):
                if key not in canvas:
                    problems.append(f"canvas 缺少必填字段 {key!r}")
                elif not _is_integer(canvas[key]):
                    problems.append(f"canvas.{key} 必须是整数")
                elif int(canvas[key]) < 1:
                    problems.append(f"canvas.{key} 必须 >= 1")
            if "origin" not in canvas:
                problems.append("canvas 缺少必填字段 'origin'")
            elif canvas["origin"] != "top_left":
                problems.append(
                    f"canvas.origin 必须是 'top_left'，收到 {canvas['origin']!r}"
                )

    # ---- palette ----
    palette = manifest.get("palette")
    if "palette" in manifest:
        if not isinstance(palette, dict):
            problems.append("palette 必须是对象")
        else:
            if not palette:
                problems.append("palette 不能是空对象")
            for key, value in palette.items():
                if not isinstance(value, str) or not _COLOR_RE.match(value):
                    problems.append(f"palette.{key} 必须是 #RRGGBB，收到 {value!r}")

    # ---- source（可选）----
    if "source" in manifest:
        source = manifest["source"]
        if not isinstance(source, dict):
            problems.append("source 必须是对象")
        else:
            if "image" in source:
                _check_str(problems, source["image"], "source.image")
            if "sha256" in source:
                value = source["sha256"]
                if not isinstance(value, str) or not _SHA_RE.match(value):
                    problems.append(
                        f"source.sha256 必须是 64 位小写十六进制，收到 {value!r}"
                    )

    # ---- layers ----
    layers = manifest.get("layers")
    if "layers" in manifest:
        if not isinstance(layers, list):
            problems.append("layers 必须是数组")
        elif not layers:
            problems.append("layers 至少要有 1 个元素")
        else:
            seen_names: set[str] = set()
            for index, layer in enumerate(layers):
                where = f"layers[{index}]"
                if not isinstance(layer, dict):
                    problems.append(f"{where} 必须是对象")
                    continue
                _check_unknown(problems, layer, _LAYER_KEYS, where)

                for key in _LAYER_REQUIRED:
                    if key not in layer:
                        problems.append(f"{where} 缺少必填字段 {key!r}")

                name = layer.get("name")
                if "name" in layer:
                    if not isinstance(name, str) or not name:
                        problems.append(f"{where}.name 必须是非空字符串")
                    elif name in seen_names:
                        problems.append(f"{where}.name = {name!r} 与前面的图层重名")
                    else:
                        seen_names.add(name)

                layer_type = layer.get("type")
                if "type" in layer:
                    if layer_type not in ("silkscreen", "copper", "negative_space"):
                        problems.append(
                            f"{where}.type 只能是 silkscreen/copper/negative_space，"
                            f"收到 {layer_type!r}"
                        )

                if "role" in layer:
                    _check_str(problems, layer["role"], f"{where}.role")

                color = layer.get("color")
                if "color" in layer:
                    if not isinstance(color, str) or not _COLOR_RE.match(color):
                        problems.append(f"{where}.color 必须是 #RRGGBB，收到 {color!r}")

                if "png" in layer:
                    if not isinstance(layer["png"], str) or not layer["png"]:
                        problems.append(f"{where}.png 必须是非空字符串")
                if "svg" in layer:
                    _check_str(problems, layer["svg"], f"{where}.svg", nullable=True)

                hashes = layer.get("sha256")
                if "sha256" in layer:
                    if not isinstance(hashes, dict):
                        problems.append(f"{where}.sha256 必须是对象")
                    else:
                        for key, value in hashes.items():
                            if not isinstance(value, str) or not _SHA_RE.match(value):
                                problems.append(
                                    f"{where}.sha256.{key} 必须是 64 位小写十六进制，"
                                    f"收到 {value!r}"
                                )
                        if "png" in hashes and layer.get("png") is None:
                            problems.append(f"{where}.sha256 有 png 哈希但缺少 png 字段")

                stats = layer.get("stats")
                if "stats" in layer:
                    if not isinstance(stats, dict):
                        problems.append(f"{where}.stats 必须是对象")
                    else:
                        for key in _STATS_INT_KEYS:
                            if key in stats:
                                value = stats[key]
                                if not _is_integer(value) or int(value) < 0:
                                    problems.append(
                                        f"{where}.stats.{key} 必须是非负整数，收到 {value!r}"
                                    )
                        for key in _STATS_NUM_KEYS:
                            if key in stats:
                                value = stats[key]
                                if not _is_number(value) or float(value) < 0:
                                    problems.append(
                                        f"{where}.stats.{key} 必须是非负数，收到 {value!r}"
                                    )
                        coverage = stats.get("coverage")
                        if coverage is not None and _is_number(coverage):
                            if float(coverage) > 1.0:
                                problems.append(
                                    f"{where}.stats.coverage 必须在 0..1，收到 {coverage!r}"
                                )

                eda = layer.get("eda")
                if "eda" in layer:
                    if not isinstance(eda, dict):
                        problems.append(f"{where}.eda 必须是对象")
                        continue
                    _check_unknown(problems, eda, _EDA_KEYS, f"{where}.eda")
                    for key in ("supported", "action", "target"):
                        if key not in eda:
                            problems.append(f"{where}.eda 缺少必填字段 {key!r}")
                    if "supported" in eda and not isinstance(eda["supported"], bool):
                        problems.append(f"{where}.eda.supported 必须是布尔值")
                    if "action" in eda:
                        _check_str(problems, eda["action"], f"{where}.eda.action", nullable=True)
                    if "target" in eda:
                        _check_str(problems, eda["target"], f"{where}.eda.target", nullable=True)
                    if "layer_id" in eda:
                        value = eda["layer_id"]
                        if value is not None and not _is_integer(value):
                            problems.append(
                                f"{where}.eda.layer_id 必须是整数或 null，收到 {value!r}"
                            )
                    if "notes" in eda:
                        _check_str(problems, eda["notes"], f"{where}.eda.notes")

                    # 负空间不允许声称可制造（见模块 docstring 第 2 条）
                    if layer_type == "negative_space" and eda.get("supported") is True:
                        problems.append(
                            f"{where}.eda.supported 必须为 false："
                            "negative_space 是布尔依据，不落制造层"
                        )

    # ---- validation ----
    validation = manifest.get("validation")
    if "validation" in manifest:
        if not isinstance(validation, dict):
            problems.append("validation 必须是对象")
        else:
            for key in _VALIDATION_REQUIRED:
                if key not in validation:
                    problems.append(f"validation 缺少必填字段 {key!r}")
                elif not isinstance(validation[key], bool):
                    problems.append(f"validation.{key} 必须是布尔值")
            raw_issues = validation.get("issues")
            if raw_issues is not None:
                if not isinstance(raw_issues, list):
                    problems.append("validation.issues 必须是字符串数组")
                else:
                    for item in raw_issues:
                        if not isinstance(item, str):
                            problems.append("validation.issues 的每一项都必须是字符串")

    return problems
