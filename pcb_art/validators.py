"""几何与制造规则校验。

对应方案 §15.1 的检查项：尺寸一致、自相交路径、极小几何、网点越界、
碎片数量。所有检查都返回 :class:`Issue` 列表而不是抛异常——校验的目的是
"把问题全部收集起来交给人和 manifest 判断"，中途抛出会让后面的问题看不到。
只有**调用方式错误**（蒙版不是二维、SVG 文件不存在）才抛 ``ValidationError``。

与 ``vectorizer`` 的关系：最小特征用同一个 :func:`vectorizer.min_feature_mm`
度量（距离变换 + 骨架），保证"矢量化时报的窄"和"校验时报的窄"是同一把尺子。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import cv2
import numpy as np
from PIL import Image
from shapely.geometry import Polygon
from shapely.validation import explain_validity

from .config import Config, ValidationConfig
from .errors import ValidationError
from .vectorizer import min_feature_mm

__all__ = [
    "Issue",
    "validate_mask",
    "validate_svg",
    "validate_alignment",
    "validate_dimensions",
    "summarize",
]


@dataclass
class Issue:
    """一条校验结论。``code`` 必须稳定（会被写进 manifest / 日志，便于回归比对）。"""

    level: str        # "error" | "warning"
    code: str
    layer: str
    message: str
    value: float | None = None
    limit: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "code": self.code,
            "layer": self.layer,
            "message": self.message,
            "value": self.value,
            "limit": self.limit,
        }

    def __str__(self) -> str:
        head = f"[{self.level}] {self.code} @ {self.layer}: {self.message}"
        if self.value is not None and self.limit is not None:
            head += f"（实测 {self.value:g}，阈值 {self.limit:g}）"
        return head


def _issue(
    level: str,
    code: str,
    layer: str,
    message: str,
    value: float | None = None,
    limit: float | None = None,
) -> Issue:
    return Issue(
        level=level,
        code=code,
        layer=layer,
        message=message,
        value=None if value is None else float(value),
        limit=None if limit is None else float(limit),
    )


# --------------------------------------------------------------------------
# 蒙版校验
# --------------------------------------------------------------------------


def validate_mask(
    mask: np.ndarray,
    *,
    layer: str,
    px_per_mm: float,
    rules: ValidationConfig,
) -> list[Issue]:
    """检查一个布尔蒙版的制造可行性。

    检查项：连通块数（``fragment_count``）、最小孤立面积（``min_island``）、
    最小特征宽度（``min_feature``）、是否接触画布边缘（``touches_border``）。

    空蒙版返回空列表：空层是 ``pipeline`` 的语义问题（``EmptyMaskError``），
    不是几何问题，这里不重复报告。
    """

    if not isinstance(layer, str) or not layer:
        raise ValidationError(f"layer 必须是非空字符串，收到 {layer!r}")
    if not (isinstance(px_per_mm, (int, float)) and float(px_per_mm) > 0):
        raise ValidationError(f"px_per_mm 必须是正数，收到 {px_per_mm!r}")

    arr = np.asarray(mask)
    if arr.ndim != 2:
        raise ValidationError(
            f"蒙版必须是二维数组（H×W），收到 shape={arr.shape}、dtype={arr.dtype}"
        )

    binary = arr if arr.dtype == np.bool_ else arr != 0
    issues: list[Issue] = []
    if not binary.any():
        return issues

    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(
        binary.astype(np.uint8), connectivity=8
    )
    fragments = int(count) - 1
    areas_px = stats[1:, cv2.CC_STAT_AREA].astype(np.float64)
    areas_mm2 = areas_px / (float(px_per_mm) ** 2)

    # 碎片数只提示、不阻断：exact 模式刻意保留原图每一个细节，碎片多是设计代价
    # 而不是缺陷，能否制造由 Gate D 按窄特征**面积占比**判，不用固定块数把图判死。
    max_fragments = int(getattr(rules, "max_fragments", 0) or 0)
    if max_fragments and fragments > max_fragments:
        issues.append(
            _issue(
                "warning",
                "fragment_count",
                layer,
                f"连通块 {fragments} 个，超过提示线 {max_fragments} 个："
                "仅提示，不阻断分层与写板（exact 语义下碎片是保留细节的代价）",
                value=fragments,
                limit=max_fragments,
            )
        )

    min_island = float(getattr(rules, "min_island_mm2", 0.0) or 0.0)
    if min_island > 0 and areas_mm2.size:
        tiny = areas_mm2[areas_mm2 < min_island]
        if tiny.size:
            issues.append(
                _issue(
                    "warning",
                    "min_island",
                    layer,
                    f"{tiny.size} 个连通块面积小于 {min_island:g}mm²，"
                    "应在上游 clean_mask 清理，否则会留下焊不上的孤立铜/丝印点",
                    value=float(tiny.min()),
                    limit=min_island,
                )
            )

    min_feature = float(getattr(rules, "min_feature_mm", 0.0) or 0.0)
    if min_feature > 0:
        measured = min_feature_mm(binary, px_per_mm=float(px_per_mm))
        if measured < min_feature:
            issues.append(
                _issue(
                    "error",
                    "min_feature",
                    layer,
                    f"最窄特征约 {measured:.4f}mm，低于制造下限 {min_feature:g}mm"
                    f"（约 {min_feature * float(px_per_mm):.2f}px）："
                    "板厂蚀刻/丝印会断线或糊死",
                    value=measured,
                    limit=min_feature,
                )
            )

    touches = bool(
        binary[0, :].any()
        or binary[-1, :].any()
        or binary[:, 0].any()
        or binary[:, -1].any()
    )
    if touches:
        issues.append(
            _issue(
                "warning",
                "touches_border",
                layer,
                "内容接触画布边缘：若这不是刻意的出血效果，说明构图被裁切，"
                "导入 EDA 后会贴着板边，需确认板边留白",
            )
        )

    return issues


# --------------------------------------------------------------------------
# SVG 校验
# --------------------------------------------------------------------------

_PATH_TOKEN = re.compile(
    r"[MmLlHhVvZzCcSsQqTtAa]|[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?"
)
_STROKE_STYLE_RE = re.compile(r"stroke\s*:\s*(?!none\b)[^;]+", re.IGNORECASE)
_LENGTH_RE = re.compile(
    r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z%]*)\s*$"
)

#: 不是 <path> 的几何元素：本项目的 SVG 规范只允许 path 填充
_NON_PATH_GEOMETRY = {
    "rect",
    "circle",
    "ellipse",
    "line",
    "polyline",
    "polygon",
    "image",
    "text",
    "use",
}


def _local_name(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _parse_length(value: str | None) -> tuple[float, str] | None:
    if value is None:
        return None
    match = _LENGTH_RE.match(value)
    if not match:
        return None
    try:
        return float(match.group(1)), match.group(2).lower()
    except ValueError:  # pragma: no cover
        return None


def _parse_viewbox(value: str | None) -> tuple[float, float, float, float] | None:
    if not value:
        return None
    parts = re.split(r"[\s,]+", value.strip())
    if len(parts) != 4:
        return None
    try:
        numbers = [float(p) for p in parts]
    except ValueError:
        return None
    return numbers[0], numbers[1], numbers[2], numbers[3]


def _parse_path_data(d: str) -> tuple[list[dict], list[str]]:
    """解析 ``d`` 里的直线段子路径。

    只理解 ``M/L/H/V/Z``（相对与绝对都支持）。曲线命令（``C/S/Q/T/A``）
    会被记录进 ``unsupported`` 并跳过其参数——不做几何校验，但必须让调用者
    知道"这段没验"。

    返回 ``([{"points": [(x, y), ...], "closed": bool}], unsupported_commands)``。
    """

    tokens = _PATH_TOKEN.findall(d or "")
    subpaths: list[dict] = []
    unsupported: list[str] = []
    i, n = 0, len(tokens)
    x = y = 0.0
    start_x = start_y = 0.0
    cur: dict | None = None

    while i < n:
        token = tokens[i]
        if not token.isalpha():
            i += 1  # 游离数字（非法 SVG），跳过
            continue
        command = token
        i += 1
        upper = command.upper()
        relative = command.islower()

        if upper == "Z":
            if cur is not None:
                cur["closed"] = True
                subpaths.append(cur)
                cur = None
            x, y = start_x, start_y
            continue

        if upper not in {"M", "L", "H", "V"}:
            unsupported.append(command)
            while i < n and not tokens[i].isalpha():
                i += 1
            continue

        if upper in {"M", "L"}:
            first = True
            while i + 1 < n and not tokens[i].isalpha():
                ax = float(tokens[i])
                ay = float(tokens[i + 1])
                i += 2
                if relative:
                    ax += x
                    ay += y
                if upper == "M" and first:
                    x, y = ax, ay
                    start_x, start_y = ax, ay
                    if cur is not None:
                        subpaths.append(cur)
                    cur = {"points": [(x, y)], "closed": False}
                else:
                    x, y = ax, ay
                    if cur is None:
                        cur = {"points": [(x, y)], "closed": False}
                    else:
                        cur["points"].append((x, y))
                first = False
            continue

        # H / V
        while i < n and not tokens[i].isalpha():
            value = float(tokens[i])
            i += 1
            if upper == "H":
                x = (x + value) if relative else value
            else:
                y = (y + value) if relative else value
            if cur is None:
                cur = {"points": [(x, y)], "closed": False}
            else:
                cur["points"].append((x, y))
        continue

    if cur is not None:
        subpaths.append(cur)
    return subpaths, unsupported


def _ring_area(ring: list[tuple[float, float]]) -> float:
    total = 0.0
    count = len(ring)
    for index in range(count):
        x1, y1 = ring[index]
        x2, y2 = ring[(index + 1) % count]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def _narrow_width_mm(polygon: Polygon, limit_mm: float) -> float:
    """估计多边形的最窄宽度（mm）。

    做法：不断向内做负缓冲，找"还能保持连通非空"的最大半径 r，宽度 ≈ 2r。
    只有在候选宽度低于 ``limit_mm`` 时才二分（8 次），避免给每个正常图形
    都付 8 次 buffer 的钱。

    不用 shapely 的 ``minimum_clearance``：它衡量的是"顶点移动多少会让多边形
    无效"，对顶点密集的圆会给出 0.1mm 级的小值，把正常的平滑曲线误判成细线
    （实测 124 边圆的 minimum_clearance 只有 0.12mm）。负缓冲测的才是真实宽度。
    """

    half = limit_mm / 2.0

    def wide_enough(radius: float) -> bool:
        try:
            eroded = polygon.buffer(-radius)
        except Exception:  # pragma: no cover - 防御
            return True
        return (not eroded.is_empty) and eroded.geom_type == "Polygon"

    if wide_enough(half):
        return limit_mm
    low, high = 0.0, half
    for _ in range(8):
        mid = (low + high) / 2.0
        if mid <= 1e-9:
            break
        if wide_enough(mid):
            low = mid
        else:
            high = mid
    return 2.0 * low


def validate_svg(
    svg_path: Path,
    *,
    layer: str,
    px_per_mm: float,
    rules: ValidationConfig,
) -> list[Issue]:
    """解析 SVG 并检查几何有效性。

    检查项：``svg_parse`` / ``viewbox_missing`` / ``stroke`` / ``transform`` /
    ``non_path_element`` / ``self_intersect`` / ``min_feature`` / ``min_island`` /
    ``out_of_bounds`` / ``open_path`` / ``zero_length_edge``。

    每个闭合子路径单独用 shapely 检查；整条 path 的 even-odd 复合关系不在这里
    重新求值（矢量化的层级已经保证外轮廓+孔洞同属一条 path，见 vectorizer
    的模块说明）。曲线命令不做几何校验，只报 ``unsupported_command``。
    ``min_feature`` 用负缓冲（见 :func:`_narrow_width_mm`），不用
    ``minimum_clearance``——后者会把顶点密集的正常曲线误判成细线。
    """

    if not isinstance(layer, str) or not layer:
        raise ValidationError(f"layer 必须是非空字符串，收到 {layer!r}")
    if not (isinstance(px_per_mm, (int, float)) and float(px_per_mm) > 0):
        raise ValidationError(f"px_per_mm 必须是正数，收到 {px_per_mm!r}")

    path = Path(svg_path)
    if not path.exists():
        raise ValidationError(f"SVG 文件不存在：{path}")

    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        return [
            _issue(
                "error",
                "svg_parse",
                layer,
                f"SVG 不是合法 XML：{path}（{exc}）",
            )
        ]
    except OSError as exc:  # pragma: no cover - 权限等问题
        raise ValidationError(f"无法读取 SVG：{path}（{exc}）") from exc

    issues: list[Issue] = []
    if _local_name(root.tag) != "svg":
        return [
            _issue(
                "error",
                "svg_root",
                layer,
                f"根元素必须是 <svg>，实际是 <{_local_name(root.tag)}>",
            )
        ]

    view_box = _parse_viewbox(root.get("viewBox"))
    width_attr = _parse_length(root.get("width"))
    height_attr = _parse_length(root.get("height"))
    if view_box is None:
        issues.append(
            _issue("error", "viewbox_missing", layer, "SVG 缺少 viewBox，无法确认坐标系")
        )
    if width_attr is None or height_attr is None:
        issues.append(
            _issue(
                "warning",
                "size_missing",
                layer,
                "SVG 根元素缺少 width/height（或单位无法解析），"
                "EDA 导入时可能按 viewBox 推算尺寸",
            )
        )
    if view_box is not None and width_attr is not None and height_attr is not None:
        if abs(view_box[2] - width_attr[0]) > 1e-3 or abs(view_box[3] - height_attr[0]) > 1e-3:
            issues.append(
                _issue(
                    "warning",
                    "viewbox_mismatch",
                    layer,
                    f"viewBox 宽高 {view_box[2]:g}×{view_box[3]:g} 与 "
                    f"width/height {width_attr[0]:g}×{height_attr[0]:g} 不一致",
                )
            )

    min_feature_limit = float(getattr(rules, "min_feature_mm", 0.0) or 0.0)
    min_island_limit = float(getattr(rules, "min_island_mm2", 0.0) or 0.0)

    path_count = 0
    has_evenodd = (root.get("fill-rule") or "").strip().lower() == "evenodd"

    for element in root.iter():
        tag = _local_name(element.tag)

        for attr_name, attr_value in element.attrib.items():
            key = _local_name(attr_name)
            text = (attr_value or "").strip()
            if key == "stroke":
                if text.lower() not in {"none", ""}:
                    issues.append(
                        _issue(
                            "error",
                            "stroke",
                            layer,
                            f"<{tag}> 使用了 stroke={text!r}："
                            "本项目要求用填充表达图形，EDA 不会把描边转成实体区域",
                        )
                    )
            elif key.startswith("stroke-"):
                if text and text.lower() != "none":
                    issues.append(
                        _issue(
                            "error",
                            "stroke",
                            layer,
                            f"<{tag}> 设置了 {key}={text!r}：存在描边属性",
                        )
                    )
            elif key == "style":
                match = _STROKE_STYLE_RE.search(text)
                if match:
                    issues.append(
                        _issue(
                            "error",
                            "stroke",
                            layer,
                            f"<{tag}> 的 style 里含描边：{match.group(0)!r}",
                        )
                    )
            elif key == "transform" and text:
                issues.append(
                    _issue(
                        "error",
                        "transform",
                        layer,
                        f"<{tag}> 使用了 transform={text!r}："
                        "坐标系必须与 PNG 一致，变换会让几何对不上蒙版",
                    )
                )

        if tag in _NON_PATH_GEOMETRY:
            issues.append(
                _issue(
                    "warning",
                    "non_path_element",
                    layer,
                    f"出现 <{tag}>：规范要求只有 <path> 填充，"
                    "矢量导入可能不认这个元素",
                )
            )

        if tag != "path":
            continue

        path_count += 1
        if (element.get("fill-rule") or "").strip().lower() == "evenodd":
            has_evenodd = True

        data = element.get("d") or ""
        subpaths, unsupported = _parse_path_data(data)
        if unsupported:
            issues.append(
                _issue(
                    "warning",
                    "unsupported_command",
                    layer,
                    f"SVG 含曲线命令 {sorted(set(unsupported))}，本校验器只验证直线段，"
                    "该 path 的几何有效性未被确认",
                )
            )
        if not subpaths:
            issues.append(
                _issue("warning", "path_empty", layer, "<path> 没有可解析的直线段")
            )
            continue

        for index, sub in enumerate(subpaths):
            points = sub["points"]
            if len(points) < 3:
                issues.append(
                    _issue(
                        "warning",
                        "degenerate_path",
                        layer,
                        f"第 {index + 1} 个子路径只有 {len(points)} 个点，退化无法成面",
                        value=len(points),
                        limit=3,
                    )
                )
                continue
            if not sub["closed"]:
                issues.append(
                    _issue(
                        "warning",
                        "open_path",
                        layer,
                        f"第 {index + 1} 个子路径未闭合（缺 Z）："
                        "填充结果依赖解析器的隐式闭合，不可靠",
                    )
                )

            for point_index in range(len(points)):
                x1, y1 = points[point_index]
                x2, y2 = points[(point_index + 1) % len(points)]
                if abs(x1 - x2) < 1e-9 and abs(y1 - y2) < 1e-9:
                    issues.append(
                        _issue(
                            "warning",
                            "zero_length_edge",
                            layer,
                            f"第 {index + 1} 个子路径第 {point_index + 1} 段长度为零",
                        )
                    )
                    break

            polygon = Polygon(points)
            if not polygon.is_valid:
                issues.append(
                    _issue(
                        "error",
                        "self_intersect",
                        layer,
                        f"第 {index + 1} 个子路径自交/退化：{explain_validity(polygon)}",
                    )
                )
                continue  # 无效多边形算不出可靠的最小特征

            area = _ring_area(points)
            if min_island_limit > 0 and area < min_island_limit:
                issues.append(
                    _issue(
                        "warning",
                        "min_island",
                        layer,
                        f"第 {index + 1} 个子路径面积 {area:.4f}mm²，"
                        f"小于 {min_island_limit:g}mm²",
                        value=area,
                        limit=min_island_limit,
                    )
                )

            if min_feature_limit > 0:
                width = _narrow_width_mm(polygon, min_feature_limit)
                if width < min_feature_limit:
                    issues.append(
                        _issue(
                            "error",
                            "min_feature",
                            layer,
                            (
                                f"第 {index + 1} 个子路径最窄处约 {width:.4f}mm，"
                                f"低于 {min_feature_limit:g}mm"
                                f"（{min_feature_limit * float(px_per_mm):.2f}px）："
                                "该处蚀刻后会断开"
                            ),
                            value=width,
                            limit=min_feature_limit,
                        )
                    )

    if path_count == 0:
        issues.append(
            _issue("warning", "empty_svg", layer, "SVG 里没有任何 <path>，该层是空图")
        )
    elif not has_evenodd:
        issues.append(
            _issue(
                "warning",
                "fill_rule_missing",
                layer,
                '缺少 fill-rule="evenodd"：孔洞会被 nonzero 规则按绕向解释，可能填实',
            )
        )

    # 越界检查：所有解析出的点必须落在 viewBox 内。
    # 容差 1px：板宽 54mm @300dpi = 638px，而 638/11.811 = 54.0173mm，整数像素
    # 取整会让"满画布"图形天生多出零点几像素；这种溢出不是构图错误。
    if view_box is not None:
        min_x, min_y, box_w, box_h = view_box
        max_x = min_x + box_w
        max_y = min_y + box_h
        tolerance = 1.0 / float(px_per_mm)
        worst = 0.0
        for element in root.iter():
            if _local_name(element.tag) != "path":
                continue
            subpaths, _ = _parse_path_data(element.get("d") or "")
            for sub in subpaths:
                for x, y in sub["points"]:
                    over = max(min_x - x, x - max_x, min_y - y, y - max_y)
                    if over > worst:
                        worst = over
        if worst > tolerance:
            issues.append(
                _issue(
                    "error",
                    "out_of_bounds",
                    layer,
                    f"图形超出画布 {worst:.4f}mm（viewBox 0 0 {box_w:g} {box_h:g}，"
                    f"容差 {tolerance:.4f}mm = 1px）：导入 EDA 后会被裁掉或落到板外",
                    value=worst,
                    limit=tolerance,
                )
            )

    return issues


# --------------------------------------------------------------------------
# 图层对齐 / 尺寸
# --------------------------------------------------------------------------


def validate_alignment(layer_pngs: dict[str, Path]) -> list[Issue]:
    """检查一组图层 PNG 的尺寸与色彩模式是否一致。

    契约要求：全部 RGBA、透明背景、画布尺寸严格等于 ``canvas.width_px × height_px``、
    像素原点左上角。签名里没有 config，所以这里只保证**互相之间**一致
    （绝对尺寸是 manifest/``validate_dimensions`` 的职责；PNG 文件本身是否等于
    板面画布需要调用方拿 ``config.board`` 再比一次——本函数不猜）。
    """

    if not isinstance(layer_pngs, dict):
        raise ValidationError("layer_pngs 必须是 {图层名: PNG 路径} 的字典")
    if not layer_pngs:
        return []

    issues: list[Issue] = []
    seen: dict[str, tuple[tuple[int, int], str]] = {}

    for name in sorted(layer_pngs):
        path = Path(layer_pngs[name])
        label = str(name)
        if not path.exists():
            issues.append(
                _issue("error", "alignment_missing", label, f"图层 PNG 不存在：{path}")
            )
            continue
        try:
            with Image.open(path) as image:
                image.load()
                size = (int(image.width), int(image.height))
                mode = image.mode
        except Exception as exc:
            issues.append(
                _issue(
                    "error",
                    "alignment_unreadable",
                    label,
                    f"图层 PNG 无法解码：{path}（{exc}）",
                )
            )
            continue
        seen[label] = (size, mode)

    if not seen:
        return issues

    # 基准取"出现次数最多的尺寸"（平票取面积大的）：一张异常图不该让其它正常
    # 图层一起背锅。若所有图都错但彼此一致，绝对尺寸只能靠调用方对照 config 核对。
    counts: dict[tuple[int, int], int] = {}
    for size, _mode in seen.values():
        counts[size] = counts.get(size, 0) + 1
    reference_size = max(
        counts, key=lambda size: (counts[size], size[0] * size[1], size)
    )
    reference_name = next(
        name for name, (size, _mode) in seen.items() if size == reference_size
    )
    for name, (size, mode) in seen.items():
        if size != reference_size:
            issues.append(
                _issue(
                    "error",
                    "alignment_size",
                    name,
                    f"尺寸 {size[0]}×{size[1]} 与基准层 {reference_name} 的 "
                    f"{reference_size[0]}×{reference_size[1]} 不一致："
                    "各层必须共用同一画布",
                )
            )
        if mode != "RGBA":
            issues.append(
                _issue(
                    "error",
                    "alignment_mode",
                    name,
                    f"色彩模式是 {mode}，必须是 RGBA（透明背景）："
                    "非 RGBA 会把透明区域压成实色，布尔关系全错",
                )
            )

    return issues


def validate_dimensions(manifest: dict, config: Config) -> list[Issue]:
    """检查 manifest 里的板尺寸 / 画布像素 / 调色板是否与 config 一致。"""

    if not isinstance(manifest, dict):
        raise ValidationError("manifest 必须是字典")

    issues: list[Issue] = []
    board = manifest.get("board")
    canvas = manifest.get("canvas")

    if not isinstance(board, dict):
        issues.append(_issue("error", "dimension_board", "board", "manifest 缺少 board 块"))
    else:
        expected = (
            ("width_mm", float(config.board.width_mm)),
            ("height_mm", float(config.board.height_mm)),
        )
        for key, want in expected:
            got = board.get(key)
            if not isinstance(got, (int, float)) or isinstance(got, bool):
                issues.append(
                    _issue("error", "dimension_board", "board", f"board.{key} 缺失或不是数字")
                )
            elif abs(float(got) - want) > 1e-6:
                issues.append(
                    _issue(
                        "error",
                        "dimension_board",
                        "board",
                        f"board.{key} = {got:g}mm，与 config 的 {want:g}mm 不一致",
                        value=float(got),
                        limit=want,
                    )
                )
        got_dpi = board.get("dpi")
        if got_dpi != int(config.board.dpi):
            issues.append(
                _issue(
                    "error",
                    "dimension_dpi",
                    "board",
                    f"board.dpi = {got_dpi!r}，与 config 的 {config.board.dpi} 不一致",
                    value=float(got_dpi) if isinstance(got_dpi, (int, float)) else None,
                    limit=float(config.board.dpi),
                )
            )

    if not isinstance(canvas, dict):
        issues.append(_issue("error", "dimension_canvas", "canvas", "manifest 缺少 canvas 块"))
    else:
        for key, want in (
            ("width_px", int(config.board.width_px)),
            ("height_px", int(config.board.height_px)),
        ):
            got = canvas.get(key)
            if not isinstance(got, int) or isinstance(got, bool):
                issues.append(
                    _issue("error", "dimension_canvas", "canvas", f"canvas.{key} 缺失或不是整数")
                )
            elif got != want:
                issues.append(
                    _issue(
                        "error",
                        "dimension_canvas",
                        "canvas",
                        f"canvas.{key} = {got}，按 {config.board.width_mm:g}mm×"
                        f"{config.board.height_mm:g}mm @ {config.board.dpi}dpi 应为 {want}",
                        value=float(got),
                        limit=float(want),
                    )
                )
        if canvas.get("origin") != "top_left":
            issues.append(
                _issue(
                    "error",
                    "dimension_origin",
                    "canvas",
                    f"canvas.origin = {canvas.get('origin')!r}，必须为 'top_left'",
                )
            )

    palette = manifest.get("palette")
    expected_palette = config.palette.as_dict()
    if not isinstance(palette, dict):
        issues.append(_issue("error", "palette_missing", "palette", "manifest 缺少 palette 块"))
    else:
        for key, want in expected_palette.items():
            got = palette.get(key)
            if got is None:
                issues.append(
                    _issue("error", "palette_missing", "palette", f"palette 缺少 {key}")
                )
            elif not isinstance(got, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", got):
                issues.append(
                    _issue(
                        "error",
                        "palette_format",
                        "palette",
                        f"palette.{key} = {got!r}，不是 #RRGGBB",
                    )
                )
            elif got.upper() != want.upper():
                issues.append(
                    _issue(
                        "warning",
                        "palette_mismatch",
                        "palette",
                        f"palette.{key} = {got}，config 里是 {want}："
                        "图层颜色与配置不一致，审阅时会看错色",
                    )
                )

    return issues


# --------------------------------------------------------------------------
# 汇总
# --------------------------------------------------------------------------


def summarize(issues: Iterable[Issue]) -> dict[str, Any]:
    """把 Issue 列表压成 manifest / 日志用的计数字典。"""

    errors = 0
    warnings = 0
    by_code: dict[str, int] = {}
    for issue in issues:
        if issue.level == "error":
            errors += 1
        elif issue.level == "warning":
            warnings += 1
        by_code[issue.code] = by_code.get(issue.code, 0) + 1
    return {"errors": errors, "warnings": warnings, "by_code": by_code}
