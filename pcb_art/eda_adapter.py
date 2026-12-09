"""EDA 接入层：把分层结果写进嘉立创 EDA Pro（easyeda-agent v1.20.0）。

设计约束（来自 `docs/CONTRACT.md` C 节与 `docs/EDA-FINDINGS.md`）：

* **只走 `easyeda` CLI 子进程**，用 ``list[str]`` 传参，不拼 shell 字符串、
  不做任何 JS 注入、不碰 ``easyeda debug``。
* 每个调用都过 :meth:`Logger.event`，事件足以重建 ``execution_log.json``。
* 失败即停、不盲目重试（方案 §18.3）：任何 task 失败后，后续 task 一律
  ``skipped_after_failure``，已完成的记录保留。
* **不支持的能力如实上报**：``dark_purple_negative`` 不落层；阻焊开窗没有
  typed action，一律写「露铜需人工处理」，不允许假装成功。

### 三个必须知道的实测事实（详见 docs/EDA-FINDINGS.md）

1. ``--width`` 缩放的**不是 viewBox 宽度，而是图形墨迹 bbox 的宽度**，并且会把
   墨迹 bbox 的左上角锚到 ``(--x, --y)``。因此**不能**给所有图层无脑传
   ``--width 2125.984``——那会把每一层的实际内容各自拉满 54mm 并贴到板角，
   图层之间彻底失配。正确做法是逐层求墨迹 bbox 再按
   ``scale = 39.3700787 mil/mm`` 反算 ``--width`` 并用 ``--x/--y`` 补偿偏移。
2. SVG 用户单位默认按 **1 unit = 1 mil** 解释（``width="54mm"`` 属性被忽略）；
   ``(x, y)`` 是图形**左上角**，图形向 y 负方向生长，而 PCB 坐标 y 向上 →
   本模块显式做 y 翻转。
3. 板子的数据坐标原点（板框左上角对应哪个 mil 坐标）**未实测确认**。
   本模块不猜：能从 ``pcb.outline-get`` 读到板框就用它，读不到就把
   ``origin_confirmed=False`` + ``blocked_reason`` 写进 preflight 报告。

单位约定：外部图纸 mm / mil，中间运算一律 float；不做 px 运算。
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from .config import Config, REPO_ROOT
from .errors import EdaError, EdaUnavailable
from .layer_specs import LAYER_SPECS, MANUFACTURING_SPECS, VISUAL_ORDER, LayerSpec, ManufacturingSpec
from .log import Logger

# --------------------------------------------------------------------------
# 常量
# --------------------------------------------------------------------------

#: 1 mm 等于多少 mil（精确值，不要用 39.37）
MIL_PER_MM: float = 1000.0 / 25.4
#: 1 mil 等于多少 mm
MM_PER_MIL: float = 25.4 / 1000.0

#: 嘉立创丝印最小线宽（mil）。`easyeda pcb silk-import-svg --help` 原文：
#: 「JLCPCB silk minimum ≈ 6 mil」，也是 `--min-line-width` 的默认值。
JLCPCB_SILK_MIN_MIL: float = 6.0

#: 默认的 CLI 可执行文件位置（用户目录下的 easyeda CLI）。可用环境变量 EASYEDA_BIN 覆盖。
DEFAULT_EASYEDA_BIN = str(Path.home() / ".local" / "bin" / "easyeda.exe")

#: action 目录（`easyeda actions` 的落盘副本，由 tmp/eda_probe/dump_actions.py 生成）
ACTIONS_CATALOG_PATH = REPO_ROOT / "docs" / "easyeda-actions.json"

#: 允许 execute() 真正执行的写入类 action。其余一律拒绝（白名单原则）。
EXECUTABLE_ACTIONS: frozenset[str] = frozenset(
    {
        "pcb.silk.import_svg",   # 顶层/底层丝印，整层一个 SVG
        "pcb.fill.create",       # 顶层铜，单个多边形一次调用
        "pcb.pour.create",       # 覆铜（必须绑网），备用
        "pcb.image.create",      # DOCUMENT 层参考图，仅用于人工比对
    }
)

#: 明确禁止在自动流程里执行的 action（会改工程结构 / 无 undo）。
FORBIDDEN_ACTIONS: frozenset[str] = frozenset(
    {
        "board.new",
        "board.new_pcb",
        "board.create",
        "board.copy",
        "board.delete",
        "board.rebind",
        "pcb.document.delete",
        "pcb.documents.delete",
        "pcb.page.clear",
        "schematic.page.clear",
        "schematic.page.delete",
        "project.create",
        "project.delete",
        "project.open",
        "project.import",
        "document.source.roundtrip",
        "document.source.restore",
        "pcb.import_changes",
        "pcb.clear_routing",
        "pcb.route.auto",
    }
)

#: 阻焊开窗缺失的统一说明。任何报告里提到"金色裸铜"都必须带上它。
SOLDER_MASK_LIMITATION = (
    "easyeda-agent v1.20.0 没有阻焊开窗（solder mask aperture）的 typed action："
    "SDK 的 pcb_PrimitiveFill/pcb_PrimitiveImage 层枚举虽含 TOP_SOLDER_MASK(5)/"
    "BOTTOM_SOLDER_MASK(6)，但未包装成 action 或 CLI 参数。"
    "因此本次只落了顶层铜几何，是否真的露铜需人工在 EDA 阻焊层处理或由板厂规则决定。"
)

#: Windows 单条命令行长度上限是 32767 字符。铜层的多边形直接写在
#: ``--points`` 里，一个顶点大约 20 字符 → 一条轮廓最多一千多个点。
#: 超过这个长度的 argv 一定失败（CreateProcess 拒绝），必须在执行前就拦住。
MAX_ARGV_CHARS: int = 30_000


# --------------------------------------------------------------------------
# 单位换算（纯函数，便于单测）
# --------------------------------------------------------------------------

def mm_to_mil(mm: float) -> float:
    """毫米 → mil（1mm = 39.37007874015748 mil）。"""
    return float(mm) * MIL_PER_MM


def mil_to_mm(mil: float) -> float:
    """mil → 毫米。"""
    return float(mil) * MM_PER_MIL


def fmt_mil(value: float, digits: int = 9) -> str:
    """把 mil 数值格式化成 CLI 参数（保留足够精度，避免累积误差）。"""
    text = f"{float(value):.{digits}f}".rstrip("0").rstrip(".")
    return text or "0"


def argv_length(argv: Sequence[str]) -> int:
    """估算一条命令行在 Windows 上的长度（含引号与分隔空格，偏保守）。"""
    return sum(len(str(a)) + 3 for a in argv) + 1


# --------------------------------------------------------------------------
# CLI 调用结果
# --------------------------------------------------------------------------

@dataclass
class CliResult:
    """一次 ``easyeda`` 子进程调用的完整结果。

    契约要求 ``json: dict | None``；这里放宽成 ``dict | list | None``，
    因为 ``easyeda actions`` 这类子命令返回的是 JSON 数组。
    """

    ok: bool
    code: int
    stdout: str
    stderr: str
    json: dict | list | None
    argv: list[str]
    elapsed_s: float

    # ---- 便捷 ----

    @property
    def payload(self) -> dict[str, Any]:
        """把 json 结果统一成 dict（数组包进 ``{"items": [...]}``，None 变空 dict）。"""
        if isinstance(self.json, dict):
            return self.json
        if isinstance(self.json, list):
            return {"items": self.json}
        return {}

    @property
    def error_code(self) -> str | None:
        """从 daemon 的响应信封里取错误码（如 ``NO_CONNECTOR``）。"""
        doc = self.json if isinstance(self.json, dict) else {}
        err = doc.get("error")
        if isinstance(err, dict):
            code = err.get("code")
            if isinstance(code, str):
                return code
        return None

    @property
    def error_message(self) -> str:
        """人能读的失败原因：优先信封里的 message，其次 stderr，最后 stdout 尾。"""
        doc = self.json if isinstance(self.json, dict) else {}
        err = doc.get("error")
        if isinstance(err, dict):
            msg = err.get("message")
            detail = err.get("detail")
            if isinstance(msg, str):
                return f"{msg}（{detail}）" if detail else msg
        if self.stderr.strip():
            return self.stderr.strip()
        if not self.ok and self.stdout.strip():
            return self.stdout.strip()[-400:]
        return "" if self.ok else f"退出码 {self.code}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "code": self.code,
            "argv": list(self.argv),
            "elapsed_s": round(self.elapsed_s, 3),
            "json": self.json,
            "stdout": _clip(self.stdout),
            "stderr": _clip(self.stderr),
        }

    def summary(self) -> str:
        """一行摘要，写进日志用。"""
        tail = " | ".join(_clip(line.strip(), 160) for line in self.stdout.splitlines() if line.strip()[:1] not in "[{")
        return f"exit={self.code} {self.elapsed_s:.2f}s" + (f" | {tail}" if tail else "")


def _clip(text: str, limit: int = 2000) -> str:
    text = text or ""
    return text if len(text) <= limit else text[: limit - 3] + "..."


# --------------------------------------------------------------------------
# JSON 提取（CLI 输出格式不统一，必须容错）
# --------------------------------------------------------------------------

_JSON_DECODER = json.JSONDecoder()


def extract_json(text: str) -> dict | list | None:
    """从混杂输出里抠出第一个合法 JSON 对象/数组。

    实际遇到过的形态：

    * ``easyeda health``：先一段 JSON，后面再跟几行人读的状态摘要；
    * ``easyeda doc ls --json`` 无窗口时：纯文本 ``no EasyEDA connector is available``；
    * daemon 响应信封：``{"id": "req_1", "ok": false, "error": {...}}``；
    * 子命令前面偶尔有条进度/警告行。

    做法：从左到右找每个 ``{`` / ``[``，用 ``raw_decode`` 尝试解析，成功就返回。
    全部失败返回 ``None``（调用方自行决定要不要当错误）。
    """

    if not text:
        return None
    attempts = 0
    for index, char in enumerate(text):
        if char not in "{[":
            continue
        attempts += 1
        if attempts > 200:  # 防止病态输入退化成 O(n^2)
            return None
        try:
            value, _end = _JSON_DECODER.raw_decode(text[index:])
        except ValueError:
            continue
        if isinstance(value, (dict, list)):
            return value
    return None


def _unwrap(doc: Any) -> Any:
    """剥掉 daemon 的 ``{"ok": true, "result": {...}}`` 外壳。"""
    if isinstance(doc, dict) and "result" in doc and isinstance(doc["result"], (dict, list)):
        return doc["result"]
    return doc


# ==========================================================================
# SVG 几何：解析 + 求墨迹 bbox
# ==========================================================================
#
# 为什么自己解析：silk-import-svg 的 --width 是按**墨迹 bbox**缩放的（见模块
# docstring 第 1 条），我们必须知道每一层的墨迹 bbox 才能把
#   --width = (u1-u0)*39.3700787,  --x = board_x0 + u0*39.3700787,
#   --y = board_y0 - v0*39.3700787
# 算对。铜层还要从这个 bbox 里拿多边形点串去喂 fill.create。
#
# 支持的子集恰好覆盖本项目 SVG 约定（CONTRACT.md「图层 SVG 约定」）：
# rect / circle / ellipse / polygon / polyline / path（M L H V C S Q T A Z，
# 绝对或相对），以及 <g> 上的 translate / scale / matrix 变换。
# 其它元素（text/image/use）直接忽略并记 warning——它们本来就不该出现在制造层里。

_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ATTR_RE = re.compile(r"([\w:.-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_TAG_RE = re.compile(r"<\s*(/?)\s*([\w:.-]+)((?:[^>\"']|\"[^\"]*\"|'[^']*')*?)(/?)\s*>")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)

_PATH_TOKEN_RE = re.compile(r"([MmZzLlHhVvCcSsQqTtAa])|(" + _NUM_RE.pattern + r")")


class SVGParseError(EdaError):
    """SVG 结构超出本模块支持的子集。"""

    code = "svg_parse_error"


@dataclass
class Ring:
    """一条闭合轮廓（用户单位，通常就是 mm）。"""

    points: list[tuple[float, float]]

    @property
    def area(self) -> float:
        """鞋带公式面积（绝对值）。"""
        pts = self.points
        if len(pts) < 3:
            return 0.0
        total = 0.0
        for i in range(len(pts)):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % len(pts)]
            total += x1 * y2 - x2 * y1
        return abs(total) / 2.0

    def bbox(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return min(xs), min(ys), max(xs), max(ys)

    def interior_point(self) -> tuple[float, float]:
        """取一个尽量落在环内部的点：先用顶点均值，不行再退回"质心公式"。"""
        pts = self.points
        mean = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        if point_in_polygon(mean, pts):
            return mean
        area = 0.0
        cx = cy = 0.0
        for i in range(len(pts)):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % len(pts)]
            cross = x1 * y2 - x2 * y1
            area += cross
            cx += (x1 + x2) * cross
            cy += (y1 + y2) * cross
        if abs(area) < 1e-12:
            return mean
        area *= 0.5
        return cx / (6.0 * area), cy / (6.0 * area)


def point_in_polygon(point: tuple[float, float], polygon: Sequence[tuple[float, float]]) -> bool:
    """射线法判断点是否在多边形内（边界情况按"内"处理，够用）。"""
    x, y = point
    inside = False
    n = len(polygon)
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xin = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xin:
                inside = not inside
    return inside


def ring_contains(outer: "Ring", inner: "Ring", *, samples: int = 5) -> bool:
    """判断 ``inner`` 是否整体落在 ``outer`` 内部。

    用 ``inner`` 上均匀取样的若干顶点投票，而不是用几何中点——同心圆环的中点
    会同时落在内外两个环里，用它判定会把外环判成洞（实测踩过）。
    """
    points = inner.points
    if len(points) < 3:
        return False
    step = max(1, len(points) // samples)
    probes = points[::step][:samples] or points[:1]
    hits = sum(1 for p in probes if point_in_polygon(p, outer.points))
    return hits * 2 > len(probes)


@dataclass
class ParsedSvg:
    """一层 SVG 的解析结果。"""

    rings: list[Ring] = field(default_factory=list)
    bbox: tuple[float, float, float, float] | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.rings

    def ink_bbox(self) -> tuple[float, float, float, float]:
        if self.bbox is None:
            raise SVGParseError("SVG 里没有任何可填充的几何（只有空轮廓或纯描边）")
        return self.bbox

    def classify(self) -> tuple[list[Ring], list[Ring]]:
        """按 even-odd 嵌套深度分出「外环」和「孔洞」两类。

        深度为偶数 = 实心区域；深度为奇数 = 洞（丝印的 counter、铜的挖空）。
        ``fill.create`` 一次只吃一条简单多边形，所以孔洞目前无法表达。

        **不能用环自身的中点当探针**：同心圆环的中点恰好也落在内环里，
        会把外环误判成洞。这里改用「内环的若干顶点落在对方内部」做包含判定
        （本项目 SVG 的轮廓互不相交，这个判据是充分的）。
        """
        rings = [r for r in self.rings if r.area > 0]
        outers: list[Ring] = []
        holes: list[Ring] = []
        for index, ring in enumerate(rings):
            depth = 0
            for other_index, other in enumerate(rings):
                if other_index == index:
                    continue
                if ring_contains(other, ring):
                    depth += 1
            (holes if depth % 2 else outers).append(ring)
        return outers, holes

    def overlaps(self) -> list[tuple[int, int]]:
        """返回疑似「互相重叠但谁都不包含谁」的环下标对（多用于发现图层串色）。"""
        rings = [r for r in self.rings if r.area > 0]
        found: list[tuple[int, int]] = []
        for i in range(len(rings)):
            bi = rings[i].bbox()
            for j in range(i + 1, len(rings)):
                bj = rings[j].bbox()
                touch = not (bi[2] <= bj[0] or bj[2] <= bi[0] or bi[3] <= bj[1] or bj[3] <= bi[1])
                if not touch:
                    continue
                if ring_contains(rings[i], rings[j]) or ring_contains(rings[j], rings[i]):
                    continue
                found.append((i, j))
        return found


def _parse_transform(text: str) -> tuple[float, float, float, float, float, float]:
    """解析 SVG transform，返回 3x2 矩阵 ``(a, b, c, d, e, f)``。

    只支持本项目会用到的 translate/scale/matrix；rotate/skew 抛
    :class:`SVGParseError`（宁可报错也不要算出错位的图形）。
    """
    matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    if not text:
        return matrix
    for name, args_text in re.findall(r"([a-zA-Z]+)\s*\(([^)]*)\)", text):
        nums = [float(n) for n in _NUM_RE.findall(args_text)]
        name = name.lower()
        if name == "translate":
            tx = nums[0] if nums else 0.0
            ty = nums[1] if len(nums) > 1 else 0.0
            step = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif name == "scale":
            sx = nums[0] if nums else 1.0
            sy = nums[1] if len(nums) > 1 else sx
            step = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif name == "matrix" and len(nums) >= 6:
            step = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        else:
            raise SVGParseError(f"SVG 使用了不支持的 transform：{name}（只支持 translate/scale/matrix）")
        matrix = _mat_mul(matrix, step)  # type: ignore[arg-type]
    return matrix


def _mat_mul(
    left: tuple[float, float, float, float, float, float],
    right: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = left
    a2, b2, c2, d2, e2, f2 = right
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply(
    matrix: tuple[float, float, float, float, float, float],
    point: tuple[float, float],
) -> tuple[float, float]:
    a, b, c, d, e, f = matrix
    x, y = point
    return a * x + c * y + e, b * x + d * y + f


def _flatten_cubic(p0, p1, p2, p3, steps: int) -> list[tuple[float, float]]:
    out = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        out.append((x, y))
    return out


def _flatten_quadratic(p0, p1, p2, steps: int) -> list[tuple[float, float]]:
    out = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = mt**2 * p0[0] + 2 * mt * t * p1[0] + t**2 * p2[0]
        y = mt**2 * p0[1] + 2 * mt * t * p1[1] + t**2 * p2[1]
        out.append((x, y))
    return out


def _flatten_arc(
    start: tuple[float, float],
    rx: float,
    ry: float,
    rotation_deg: float,
    large_arc: bool,
    sweep: bool,
    end: tuple[float, float],
    steps: int,
) -> list[tuple[float, float]]:
    """端点参数化的椭圆弧 → 折线（标准 SVG 实现附录 F.6 的换算）。"""
    x1, y1 = start
    x2, y2 = end
    if rx == 0 or ry == 0:
        return [end]
    rx, ry = abs(rx), abs(ry)
    phi = math.radians(rotation_deg % 360.0)
    cos_phi, sin_phi = math.cos(phi), math.sin(phi)
    dx2, dy2 = (x1 - x2) / 2.0, (y1 - y2) / 2.0
    x1p = cos_phi * dx2 + sin_phi * dy2
    y1p = -sin_phi * dx2 + cos_phi * dy2
    lam = (x1p**2) / (rx**2) + (y1p**2) / (ry**2)
    if lam > 1.0:
        scale = math.sqrt(lam)
        rx *= scale
        ry *= scale
    numerator = rx**2 * ry**2 - rx**2 * y1p**2 - ry**2 * x1p**2
    denominator = rx**2 * y1p**2 + ry**2 * x1p**2
    if denominator == 0:
        return [end]
    factor = math.sqrt(max(0.0, numerator / denominator))
    if large_arc == sweep:
        factor = -factor
    cxp = factor * rx * y1p / ry
    cyp = -factor * ry * x1p / rx
    cx = cos_phi * cxp - sin_phi * cyp + (x1 + x2) / 2.0
    cy = sin_phi * cxp + cos_phi * cyp + (y1 + y2) / 2.0

    def angle(ux: float, uy: float, vx: float, vy: float) -> float:
        dot = ux * vx + uy * vy
        norm = math.hypot(ux, uy) * math.hypot(vx, vy)
        if norm == 0:
            return 0.0
        value = max(-1.0, min(1.0, dot / norm))
        sign = -1.0 if ux * vy - uy * vx < 0 else 1.0
        return sign * math.acos(value)

    theta1 = angle(1.0, 0.0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    delta = angle((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and delta > 0:
        delta -= 2 * math.pi
    elif sweep and delta < 0:
        delta += 2 * math.pi

    count = max(2, int(steps * max(1.0, abs(delta) / (math.pi / 2))))
    out = []
    for i in range(1, count + 1):
        theta = theta1 + delta * i / count
        px = rx * math.cos(theta)
        py = ry * math.sin(theta)
        out.append((cos_phi * px - sin_phi * py + cx, sin_phi * px + cos_phi * py + cy))
    out[-1] = end
    return out


def _parse_path_data(data: str, steps: int) -> list[list[tuple[float, float]]]:
    """把 path 的 ``d`` 拆成若干子路径（每条是点列）。"""
    tokens: list[tuple[str, str]] = []
    for match in _PATH_TOKEN_RE.finditer(data):
        if match.group(1):
            tokens.append(("cmd", match.group(1)))
        elif match.group(2):
            tokens.append(("num", match.group(2)))
    subpaths: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    pos = (0.0, 0.0)
    start = (0.0, 0.0)
    last_cmd = ""
    last_ctrl: tuple[float, float] | None = None
    i = 0
    cmd = ""

    def take(count: int) -> list[float]:
        nonlocal i
        values = []
        for _ in range(count):
            if i >= len(tokens):
                raise SVGParseError("SVG path 的 d 属性参数个数不够（提前结束）")
            if tokens[i][0] != "num":
                raise SVGParseError(
                    f"SVG path 的 d 属性在 {cmd!r} 的参数位置上遇到了命令 {tokens[i][1]!r}"
                )
            values.append(float(tokens[i][1]))
            i += 1
        return values

    while i < len(tokens):
        kind, value = tokens[i]
        if kind == "cmd":
            cmd = value
            i += 1
            if cmd in ("Z", "z"):
                if current:
                    current.append(start)
                    subpaths.append(current)
                    current = []
                pos = start
                last_ctrl = None
                last_cmd = cmd
                continue
        elif not cmd:
            raise SVGParseError("SVG path 的 d 属性不是以命令开头")
        # 参数不足时按重复上一命令处理（SVG 规范）
        relative = cmd.islower()
        letter = cmd.upper()
        ox, oy = pos if relative else (0.0, 0.0)

        if letter == "M":
            x, y = take(2)
            point = (x + ox, y + oy)
            if current:
                subpaths.append(current)
            current = [point]
            pos = point
            start = point
            last_ctrl = None
            # 后续隐式参数按 L 处理
            cmd = "l" if relative else "L"
        elif letter == "L":
            x, y = take(2)
            point = (x + ox, y + oy)
            current.append(point)
            pos = point
            last_ctrl = None
        elif letter == "H":
            (x,) = take(1)
            point = (x + (pos[0] if relative else 0.0), pos[1])
            current.append(point)
            pos = point
            last_ctrl = None
        elif letter == "V":
            (y,) = take(1)
            point = (pos[0], y + (pos[1] if relative else 0.0))
            current.append(point)
            pos = point
            last_ctrl = None
        elif letter == "C":
            x1, y1, x2, y2, x, y = take(6)
            p1 = (x1 + ox, y1 + oy)
            p2 = (x2 + ox, y2 + oy)
            p3 = (x + ox, y + oy)
            current.extend(_flatten_cubic(pos, p1, p2, p3, steps))
            pos = p3
            last_ctrl = p2
        elif letter == "S":
            x2, y2, x, y = take(4)
            p2 = (x2 + ox, y2 + oy)
            p3 = (x + ox, y + oy)
            p1 = pos if last_ctrl is None else (2 * pos[0] - last_ctrl[0], 2 * pos[1] - last_ctrl[1])
            current.extend(_flatten_cubic(pos, p1, p2, p3, steps))
            pos = p3
            last_ctrl = p2
        elif letter == "Q":
            x1, y1, x, y = take(4)
            p1 = (x1 + ox, y1 + oy)
            p2 = (x + ox, y + oy)
            current.extend(_flatten_quadratic(pos, p1, p2, steps))
            pos = p2
            last_ctrl = p1
        elif letter == "T":
            x, y = take(2)
            p2 = (x + ox, y + oy)
            p1 = pos if last_ctrl is None else (2 * pos[0] - last_ctrl[0], 2 * pos[1] - last_ctrl[1])
            current.extend(_flatten_quadratic(pos, p1, p2, steps))
            pos = p2
            last_ctrl = p1
        elif letter == "A":
            rx, ry = take(2)
            rot, large, sweep, = take(3)
            x, y = take(2)
            end = (x + ox, y + oy)
            current.extend(
                _flatten_arc(pos, rx, ry, rot, bool(large), bool(sweep), end, steps)
            )
            pos = end
            last_ctrl = None
        else:  # pragma: no cover - 正则已排除
            raise SVGParseError(f"SVG path 出现不支持的指令 {letter!r}")
        last_cmd = letter

    if current:
        subpaths.append(current)
    return [sp for sp in subpaths if len(sp) >= 2]


def _attrs(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, double, single in _ATTR_RE.findall(text):
        out[name] = double if double else single
    return out


def _polyline_points(text: str) -> list[tuple[float, float]]:
    nums = [float(n) for n in _NUM_RE.findall(text or "")]
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]


def parse_svg(svg_text: str, *, curve_steps: int = 24) -> ParsedSvg:
    """解析一层 SVG，返回闭合轮廓 + 墨迹 bbox。

    与 ``easyeda pcb silk-import-svg`` 的口径对齐：只看 fill 几何，忽略 stroke。
    """
    result = ParsedSvg()
    if not svg_text or "<svg" not in svg_text.lower():
        raise SVGParseError("文件内容不像是 SVG（没有 <svg> 根元素）")
    cleaned = _COMMENT_RE.sub("", svg_text)

    stack: list[tuple[float, float, float, float, float, float]] = [
        (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    ]
    for match in _TAG_RE.finditer(cleaned):
        closing, raw_name, attr_text, self_closing = match.groups()
        name = raw_name.lower()
        if name in ("svg", "g", "defs", "symbol", "title", "desc", "metadata"):
            if name in ("defs", "symbol", "title", "desc", "metadata"):
                continue
            if closing:
                if len(stack) > 1:
                    stack.pop()
                continue
            if self_closing:
                continue
            attrs = _attrs(attr_text)
            ctm = _parse_transform(attrs.get("transform", ""))
            stack.append(_mat_mul(stack[-1], ctm))
            continue

        # ---- 形状 ----
        if closing:
            continue
        attrs = _attrs(attr_text)
        if attrs.get("display") == "none":
            continue
        ctm = _mat_mul(stack[-1], _parse_transform(attrs.get("transform", "")))
        local: list[list[tuple[float, float]]] = []

        if name == "rect":
            try:
                x = float(attrs.get("x", 0))
                y = float(attrs.get("y", 0))
                w = float(attrs.get("width", 0))
                h = float(attrs.get("height", 0))
            except ValueError:
                result.warnings.append("rect 的 x/y/width/height 不是数字，已跳过")
                continue
            if w <= 0 or h <= 0:
                continue
            rx = float(attrs.get("rx", 0) or 0)
            ry = float(attrs.get("ry", rx) or 0)
            if rx > 0 or ry > 0:
                rx = min(rx or ry, w / 2.0)
                ry = min(ry or rx, h / 2.0)
                pts: list[tuple[float, float]] = []
                for cx, cy, a0 in (
                    (x + w - rx, y + ry, -90.0),
                    (x + w - rx, y + h - ry, 0.0),
                    (x + rx, y + h - ry, 90.0),
                    (x + rx, y + ry, 180.0),
                ):
                    for k in range(9):
                        angle = math.radians(a0 + 90.0 * k / 8.0)
                        pts.append((cx + rx * math.cos(angle), cy + ry * math.sin(angle)))
                local.append(pts)
            else:
                local.append([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
        elif name in ("circle", "ellipse"):
            try:
                cx = float(attrs.get("cx", 0))
                cy = float(attrs.get("cy", 0))
                if name == "circle":
                    rx = ry = float(attrs.get("r", 0))
                else:
                    rx = float(attrs.get("rx", 0))
                    ry = float(attrs.get("ry", 0))
            except ValueError:
                result.warnings.append(f"{name} 的圆心/半径不是数字，已跳过")
                continue
            if rx <= 0 or ry <= 0:
                continue
            pts = []
            for k in range(curve_steps * 4):
                angle = 2 * math.pi * k / (curve_steps * 4)
                pts.append((cx + rx * math.cos(angle), cy + ry * math.sin(angle)))
            local.append(pts)
        elif name in ("polygon", "polyline"):
            pts = _polyline_points(attrs.get("points", ""))
            if len(pts) >= 3:
                local.append(pts)
        elif name == "path":
            try:
                local.extend(_parse_path_data(attrs.get("d", ""), curve_steps))
            except SVGParseError as exc:
                raise SVGParseError(f"解析 <path> 失败：{exc}") from exc
        elif name == "line":
            # 零填充面积，CLI 会把它当退化轮廓；我们不参与几何，只记一笔。
            continue
        elif name in ("text", "image", "use", "tspan", "foreignobject", "style", "script"):
            continue
        else:
            result.warnings.append(f"忽略不支持的 SVG 元素 <{name}>")
            continue

        for subpath in local:
            if len(subpath) < 3:
                continue
            result.rings.append(Ring(points=[_apply(ctm, p) for p in subpath]))

    if result.rings:
        xs = [p[0] for ring in result.rings for p in ring.points]
        ys = [p[1] for ring in result.rings for p in ring.points]
        result.bbox = (min(xs), min(ys), max(xs), max(ys))
    return result


def parse_svg_file(path: Path, *, curve_steps: int = 24) -> ParsedSvg:
    """读文件并解析。文件不存在抛 :class:`EdaError`。"""
    path = Path(path)
    if not path.exists():
        raise EdaError(f"SVG 文件不存在：{path}")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise EdaError(f"SVG 文件不是 UTF-8 编码：{path}（{exc}）") from exc
    return parse_svg(text, curve_steps=curve_steps)


# --------------------------------------------------------------------------
# 摆放换算（纯函数）
# --------------------------------------------------------------------------

def placement_for_bbox(
    bbox_mm: Sequence[float],
    *,
    board_origin_mil: Sequence[float] = (0.0, 0.0),
) -> dict[str, Any]:
    """把 SVG 墨迹 bbox（mm，y 向下）换算成 silk-import-svg 的摆放参数。

    ``bbox_mm`` = ``(u0, v0, u1, v1)``，SVG 用户单位即 mm。
    ``board_origin_mil`` = 板框左上角在 PCB 坐标系里的 ``(x0, y0)``（mil，y 向上）。

    返回：

    * ``width_mil``：传给 ``--width``（= 墨迹宽 × 39.3700787）；
    * ``x_mil`` / ``y_mil``：传给 ``--x/--y``（图形左上角落点，已做 y 翻转）；
    * ``bbox_mil``：``[minX, minY, maxX, maxY]``，预期落位。
    """
    if len(bbox_mm) != 4:
        raise EdaError(f"bbox_mm 必须是 4 个数 (u0,v0,u1,v1)，收到 {bbox_mm!r}")
    u0, v0, u1, v1 = (float(v) for v in bbox_mm)
    if u1 <= u0 or v1 <= v0:
        raise EdaError(f"SVG 墨迹 bbox 退化（宽或高为 0）：{bbox_mm!r}")
    x0, y0 = (float(v) for v in board_origin_mil)
    width_mil = (u1 - u0) * MIL_PER_MM
    height_mil = (v1 - v0) * MIL_PER_MM
    x_mil = x0 + u0 * MIL_PER_MM
    y_mil = y0 - v0 * MIL_PER_MM
    return {
        "width_mil": width_mil,
        "height_mil": height_mil,
        "x_mil": x_mil,
        "y_mil": y_mil,
        "bbox_mil": [x_mil, y_mil - height_mil, x_mil + width_mil, y_mil],
        "scale_mil_per_mm": MIL_PER_MM,
    }


def ring_to_mil_points(
    ring: Ring,
    *,
    board_origin_mil: Sequence[float] = (0.0, 0.0),
    digits: int = 4,
) -> list[list[float]]:
    """把一条轮廓（mm，y 向下）换成 PCB 的 mil 点串（y 向上）。"""
    x0, y0 = (float(v) for v in board_origin_mil)
    return [
        [round(x0 + x * MIL_PER_MM, digits), round(y0 - y * MIL_PER_MM, digits)]
        for x, y in ring.points
    ]


def polygon_area(points: Sequence[Sequence[float]]) -> float:
    """鞋带公式求多边形面积（与坐标系无关，返回绝对值）。"""
    n = len(points)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x1, y1 = points[i][0], points[i][1]
        x2, y2 = points[(i + 1) % n][0], points[(i + 1) % n][1]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def polygon_bbox(points: Sequence[Sequence[float]]) -> list[float]:
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return [min(xs), min(ys), max(xs), max(ys)]


# ==========================================================================
# 适配器
# ==========================================================================

class EDAAdapter:
    """easyeda-agent 的类型化接口封装。

    所有方法都通过 :meth:`cli` 走子进程；测试可继承本类覆盖 :meth:`_execute`。

    探测优先级：``prefer_bridge`` 为真时先试 easyeda-bridge（EasyEDA 自带的
    API Gateway），连不上再回落到 CLI。子类把它设成 ``False`` 就能强制走 CLI，
    测试用 `StubAdapter` 就是这么做的。
    """

    #: 是否优先用 easyeda-bridge 探活。测试子类置 False 以固定 CLI 行为。
    prefer_bridge: bool = True

    def __init__(
        self,
        config: Config,
        logger: Logger,
        *,
        project: str = "",
        document: str = "",
        window: str = "",
        bin_path: str | None = None,
        out_dir: Path | None = None,
        timeout: float = 120.0,
    ) -> None:
        self.config = config
        self.logger = logger
        self.project = project or config.eda.project
        self.document = document or config.eda.document
        self.window = window or config.eda.window
        self.bin_path = (
            bin_path
            or os.environ.get("EASYEDA_BIN")
            or (DEFAULT_EASYEDA_BIN if Path(DEFAULT_EASYEDA_BIN).exists() else shutil.which("easyeda") or "easyeda")
        )
        self.out_dir = Path(out_dir) if out_dir else None
        self.timeout = timeout
        #: 每次 CLI 调用的原始记录，execution_log.json 由它重建
        self.calls: list[dict[str, Any]] = []
        self._catalog: dict[str, dict[str, Any]] | None = None

    # ---- 基础设施 ----

    def _global_flags(self) -> list[str]:
        """路由用的全局 flag（放在子命令前，cobra 的 persistent flag 两处都认）。"""
        flags: list[str] = []
        if self.project:
            flags += ["--project", str(self.project)]
        if self.window:
            flags += ["--window", str(self.window)]
        if self.document:
            flags += ["--doc", str(self.document)]
        return flags

    def build_argv(self, args: Sequence[str]) -> list[str]:
        """拼出最终 argv：``[bin, *globals, *args]``。"""
        if not args:
            raise EdaError("CLI 参数不能为空")
        return [str(self.bin_path), *self._global_flags(), *[str(a) for a in args]]

    def cli(self, args: list[str], *, timeout: float = 120) -> CliResult:
        """统一执行 + 记录一次 CLI 调用。

        永远不抛 subprocess 异常：超时、文件缺失、非零退出都折成 ``CliResult``，
        由调用方按业务语义判断（而且**绝不自动重试**）。
        """
        argv = self.build_argv(args)
        result = self._execute(argv, timeout)
        record = {
            "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "argv": list(argv),
            "code": result.code,
            "ok": result.ok,
            "elapsed_s": round(result.elapsed_s, 3),
            "error_code": result.error_code,
            "error_message": result.error_message,
        }
        self.calls.append({**record, "json": result.json, "stdout": _clip(result.stdout), "stderr": _clip(result.stderr)})
        self.logger.event(
            "eda",
            "cli",
            status="ok" if result.ok else "error",
            argv=list(argv),
            returncode=result.code,
            elapsed_s=round(result.elapsed_s, 3),
            error_code=result.error_code,
            stderr=_clip(result.stderr, 400),
            stdout=_clip(result.stdout, 600),
        )
        return result

    def _execute(self, argv: list[str], timeout: float) -> CliResult:
        """真正跑子进程。测试覆盖这一个点就够了。"""
        started = time.monotonic()
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": timeout or self.timeout,
        }
        if os.name == "nt":  # 避免弹出控制台窗口
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            completed = subprocess.run(argv, **kwargs)
        except FileNotFoundError:
            elapsed = time.monotonic() - started
            return CliResult(
                ok=False,
                code=-2,
                stdout="",
                stderr=f"找不到 easyeda CLI：{argv[0]}（可用环境变量 EASYEDA_BIN 指定）",
                json=None,
                argv=argv,
                elapsed_s=elapsed,
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = time.monotonic() - started
            stdout = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
            stderr = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
            return CliResult(
                ok=False,
                code=-1,
                stdout=stdout,
                stderr=(stderr or "") + f"\n调用超时（{kwargs['timeout']}s）——按方案 §18.3 不自动重试",
                json=extract_json(stdout),
                argv=argv,
                elapsed_s=elapsed,
            )
        elapsed = time.monotonic() - started
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        return CliResult(
            ok=completed.returncode == 0,
            code=completed.returncode,
            stdout=stdout,
            stderr=stderr,
            json=extract_json(stdout) or extract_json(stderr),
            argv=argv,
            elapsed_s=elapsed,
        )

    # ---- action 目录 ----

    def load_catalog(self) -> dict[str, dict[str, Any]]:
        """读 ``docs/easyeda-actions.json``（离线，不调 daemon）。"""
        if self._catalog is not None:
            return self._catalog
        if not ACTIONS_CATALOG_PATH.exists():
            raise EdaError(
                f"action 目录不存在：{ACTIONS_CATALOG_PATH}。"
                "先生成：easyeda actions | Out-File tmp\\eda_probe\\actions_raw.txt ；"
                "python tmp\\eda_probe\\dump_actions.py"
            )
        data = json.loads(ACTIONS_CATALOG_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise EdaError(f"action 目录格式不对（应为 JSON 数组）：{ACTIONS_CATALOG_PATH}")
        self._catalog = {str(item.get("name")): item for item in data if isinstance(item, dict)}
        return self._catalog

    def inspect_action(self, action: str) -> dict[str, Any]:
        """返回 §14 要求的 action 记录模板 + 原始定义。"""
        catalog = self.load_catalog()
        record = catalog.get(action)
        if record is None:
            raise EdaError(
                f"action {action!r} 不在本机目录里（v1.20.0 共 {len(catalog)} 个）。"
                "可能拼错，或需要升级 easyeda-agent。"
            )
        required, optional = _split_fields(record.get("inputs") or [])
        outputs = [str(o) for o in (record.get("outputs") or [])]
        description = str(record.get("description") or "")
        return {
            "action": action,
            "domain": record.get("domain"),
            "phase": record.get("phase"),
            "description": description,
            "payload_schema": list(record.get("inputs") or []),
            "required_fields": required,
            "optional_fields": optional,
            "is_mutating": bool(record.get("mutates")),
            "supports_dry_run": ("--dry-run" in description) or (action == "pcb.silk.import_svg"),
            "returns_object_ids": any(
                key in output.lower() for output in outputs for key in ("primitiveid", "uuid", "boardname", "pcbname")
            ),
            "connector_implemented": None,  # 没有窗口就无法判定，不猜
            "access": record.get("access"),
            "verify_with": list(record.get("verifyWith") or []),
            "catalog_version": "easyeda-agent v1.20.0",
        }

    def _assert_action_allowed(self, action: str) -> None:
        if action in FORBIDDEN_ACTIONS:
            raise EdaError(
                f"action {action!r} 属于禁止自动执行的结构性操作"
                "（会改工程结构或不可 undo）。需要时必须由人在 EDA 里操作。"
            )
        if action not in EXECUTABLE_ACTIONS:
            raise EdaError(
                f"action {action!r} 不在执行白名单里，拒绝执行。"
                f"白名单：{sorted(EXECUTABLE_ACTIONS)}"
            )

    # ---- 只读查询 ----

    def _health_via_bridge(self) -> dict[str, Any] | None:
        """优先用 easyeda-bridge（EasyEDA 自带的 API Gateway）探活。

        为什么要有这条路：`easyeda-agent` 的连接器在 **EasyEDA 4.1.93** 上
        握手后立即 EOF，`easyeda health` 永远看不到窗口。而 API Gateway 那条
        通道是好的（2026-12-03 实测），所以探活也走它。

        bridge 不在时返回 ``None``，让调用方回落到原来的 CLI 逻辑。
        """
        if not self.prefer_bridge:
            return None
        try:
            from .eda_bridge import EdaBridge, find_bridge
        except Exception:  # noqa: BLE001 - 缺模块就当这条路不可用
            return None
        info = find_bridge()
        if info is None:
            return None
        try:
            bridge = EdaBridge(port=info.port)
            live = bridge.check()
            layers: list[Any] = []
            if live.eda_connected:
                try:
                    layers = bridge.layers()
                except Exception:  # noqa: BLE001
                    layers = []
        except Exception as exc:  # noqa: BLE001
            return {
                "state": "connector_missing",
                "ready": False,
                "daemon": "ok",
                "connector": "fail",
                "windows": [],
                "version": {"transport": "bridge", "port": info.port},
                "blocked_reason": f"bridge 在 {info.port}，但连不通：{exc}",
                "checks": {},
                "argv": [],
                "elapsed_s": 0.0,
                "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "raw": None,
            }

        ready = live.eda_connected and live.window_count > 0
        blocked = ""
        if not live.eda_connected:
            blocked = (
                f"bridge 在 {info.port}，但 EasyEDA 没连上："
                "先在 EasyEDA 里**打开一个 PCB 文档**，再点「API Gateway → 重新连接」"
            )
        report = {
            "state": "ok" if ready else "connector_missing",
            "ready": ready,
            "daemon": "ok",
            "connector": "ok" if live.eda_connected else "fail",
            "windows": [{"id": live.active_window}] if live.active_window else [],
            "version": {"transport": "bridge", "port": info.port},
            "blocked_reason": blocked,
            "checks": {},
            "argv": [],
            "elapsed_s": 0.0,
            "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "raw": {"layerCount": len(layers)},
        }
        self.logger.event(
            "eda", "health",
            status="ok" if ready else "warn",
            state=report["state"], transport="bridge", port=info.port,
            windows=live.window_count, layers=len(layers),
        )
        return report

    def health(self) -> dict[str, Any]:
        """探活。**优先走 bridge**，失败才回落到 `easyeda health` CLI。

        CLI 那条路依赖 `easyeda-agent` 连接器，而它在 EasyEDA 4.1.93 上不可用
        （握手后 EOF），所以正常情况下应该由 bridge 分支返回。
        """
        bridged = self._health_via_bridge()
        if bridged is not None:
            return bridged

        result = self.cli(["health"], timeout=60)
        doc = result.json if isinstance(result.json, dict) else None
        checks: dict[str, dict[str, Any]] = {}
        windows: list[Any] = []
        version: dict[str, Any] = {}
        if doc:
            for item in doc.get("checks") or []:
                if isinstance(item, dict) and item.get("name"):
                    checks[str(item["name"])] = item
            found = doc.get("found")
            if isinstance(found, dict):
                raw = found.get("raw")
                if isinstance(raw, dict):
                    windows = list(raw.get("windows") or [])
                    version = {
                        "cli": (doc.get("versionGate") or {}).get("cli"),
                        "daemon": (doc.get("versionGate") or {}).get("daemon"),
                        "verdict": (doc.get("versionGate") or {}).get("verdict"),
                    }
        daemon_status = str(checks.get("daemon", {}).get("status") or "").lower()
        connector_status = str(checks.get("connector", {}).get("status") or "").lower()

        if not doc:
            # 只有人读文本：按关键词兜底判断
            blob = f"{result.stdout}\n{result.stderr}"
            if "没有 EasyEDA 窗口连上" in blob or "connector" in blob.lower():
                state = "connector_missing"
                daemon_status = daemon_status or "ok"
                connector_status = connector_status or "fail"
            elif "daemon" in blob.lower() or result.code != 0:
                state = "daemon_down"
                daemon_status = daemon_status or "fail"
            else:
                state = "unknown"
        elif daemon_status == "ok" and connector_status == "ok":
            state = "ok" if windows else "connector_missing"
        elif daemon_status == "ok":
            state = "connector_missing"
        else:
            state = "daemon_down"

        ready = state == "ok" and bool(windows)
        blocked = ""
        if state == "daemon_down":
            blocked = "easyeda daemon 没在运行：先跑 `easyeda daemon start --background`"
        elif state == "connector_missing":
            blocked = (
                "daemon 正常，但没有 EasyEDA 窗口连上："
                "在 EasyEDA Pro 里加载连接器 .eext，打开工程，并开启「设置 → 允许外部交互」"
            )
        elif state == "unknown":
            blocked = f"无法判断 EDA 状态：{result.error_message or _clip(result.stdout, 200)}"

        report = {
            "state": state,                      # ok | connector_missing | daemon_down | unknown
            "ready": ready,
            "daemon": daemon_status or "unknown",  # ok | fail | unknown
            "connector": connector_status or "unknown",
            "windows": windows,
            "version": version,
            "blocked_reason": blocked,
            "checks": checks,
            "argv": result.argv,
            "elapsed_s": round(result.elapsed_s, 3),
            "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "raw": doc,
        }
        self.logger.event(
            "eda", "health",
            status="ok" if ready else "warn",
            state=state, daemon=report["daemon"], connector=report["connector"],
            windows=len(windows), blocked_reason=blocked or None,
        )
        return report

    def require_ready(self) -> dict[str, Any]:
        """health 不就绪就直接抛 :class:`EdaUnavailable`（带可执行的处理建议）。"""
        report = self.health()
        if not report["ready"]:
            raise EdaUnavailable(report["blocked_reason"] or "EDA 未就绪", detail=report)
        return report

    def call_action(self, action: str, payload: dict | None = None) -> dict[str, Any]:
        """``easyeda call <action> --payload {...}``，返回解析后的结果 dict。"""
        args = ["call", action]
        if payload is not None:
            args += ["--payload", json.dumps(payload, ensure_ascii=False)]
        result = self.cli(args)
        if not result.ok:
            self._raise_for(result, f"调用 action {action} 失败")
        doc = _unwrap(result.json)
        return doc if isinstance(doc, dict) else {"items": doc} if isinstance(doc, list) else {}

    def _raise_for(self, result: CliResult, prefix: str) -> None:
        """把一次失败折成具体异常：连不上 → EdaUnavailable，其它 → EdaError。"""
        detail = result.to_dict()
        if result.error_code == "NO_CONNECTOR":
            raise EdaUnavailable(
                f"{prefix}：没有 EasyEDA 窗口连上 daemon（NO_CONNECTOR）。"
                "请先在 EasyEDA Pro 里打开工程并加载连接器。",
                detail=detail,
            )
        raise EdaError(f"{prefix}：{result.error_message or '未知错误'}", detail=detail)

    def current_project(self) -> dict[str, Any]:
        """当前工程信息（需要 editor）。"""
        return self.call_action("project.current")

    def list_documents(self) -> dict[str, Any]:
        """工程内全部可打开的文档（原理图页 + PCB）。"""
        result = self.cli(["doc", "ls", "--json"])
        if not result.ok:
            self._raise_for(result, "列文档失败")
        doc = _unwrap(result.json)
        return doc if isinstance(doc, dict) else {"items": doc}

    def list_pcb_docs(self) -> dict[str, Any]:
        """工程内的 PCB 文档（uuid + name）。"""
        result = self.cli(["pcb", "docs"])
        if not result.ok:
            self._raise_for(result, "列 PCB 文档失败")
        doc = _unwrap(result.json)
        return doc if isinstance(doc, dict) else {"items": doc}

    def board_frame(self) -> dict[str, Any]:
        """读板框，给出 ``board_origin_mil``（左上角）。

        拿不到就**不猜**：``ok=False`` + ``blocked_reason``，调用方据此把
        ``origin_confirmed`` 写成 False。
        """
        result = self.cli(["pcb", "outline-get"])
        if not result.ok:
            reason = "没有 EasyEDA 窗口，无法读取板框" if result.error_code == "NO_CONNECTOR" else result.error_message
            return {"ok": False, "blocked_reason": reason, "origin_confirmed": False, "frame_mil": None}
        doc = _unwrap(result.json)
        frame = _frame_from_outline(doc)
        if frame is None:
            return {
                "ok": False,
                "blocked_reason": f"outline-get 返回里找不到可用板框：{_clip(json.dumps(doc, ensure_ascii=False), 300)}",
                "origin_confirmed": False,
                "frame_mil": None,
            }
        return {"ok": True, "blocked_reason": "", "origin_confirmed": True, "frame_mil": frame,
                "board_origin_mil": [frame[0], frame[3]], "raw": doc}

    # ---- 计划构造 ----

    def board_geometry(
        self,
        width_mm: float,
        height_mm: float,
        frame: dict | None = None,
    ) -> dict[str, Any]:
        """统一的板面坐标系口径（mil，y 向上）。

        * 读得到真板框 → 用 ``outline-get`` 的 bbox，``confirmed=True``；
        * 读不到 → **假设**板子数据原点在板框左下角，即 ``frame = [0, 0, w, h]``，
          ``confirmed=False``。这个假设会写进每份报告，绝不当成已验证。

        ``origin_mil`` 是板框**左上角**，正好是 silk-import-svg 的 ``--x/--y`` 落点。
        """
        if frame and frame.get("ok") and frame.get("frame_mil"):
            fr = [float(v) for v in frame["frame_mil"]]
            source = "editor:pcb.outline-get"
            confirmed = True
        else:
            fr = [0.0, 0.0, mm_to_mil(width_mm), mm_to_mil(height_mm)]
            source = "assumed_board_origin_bottom_left"
            confirmed = False
        return {
            "frame_mil": fr,
            "origin_mil": [fr[0], fr[3]],
            "confirmed": confirmed,
            "source": source,
            "width_mil": mm_to_mil(width_mm),
            "height_mil": mm_to_mil(height_mm),
        }

    @staticmethod
    def _inside_frame(bbox_mil: Sequence[float], frame_mil: Sequence[float], tol: float = 1e-3) -> bool:
        """一个 mil bbox 是否落在板框内。"""
        if len(bbox_mil) != 4 or len(frame_mil) != 4:
            return False
        return (
            bbox_mil[0] >= frame_mil[0] - tol
            and bbox_mil[1] >= frame_mil[1] - tol
            and bbox_mil[2] <= frame_mil[2] + tol
            and bbox_mil[3] <= frame_mil[3] + tol
        )

    def _enrich_target(self, target: dict[str, Any]) -> dict[str, Any]:
        """有窗口时把 target 的 project/document 身份补进计划（纯只读）。"""
        enriched = dict(target)
        try:
            project = self.current_project()
            enriched["project_name"] = project.get("friendlyName") or project.get("name")
            enriched["project_uuid"] = project.get("uuid")
        except EdaError as exc:  # 连不上/查不到都不该让 preflight 崩
            enriched["project_error"] = str(exc)
        try:
            doc = self.call_action("document.current")
            enriched["document_uuid"] = doc.get("uuid") or doc.get("documentUuid")
            enriched["document_type"] = doc.get("documentType") or doc.get("type")
        except EdaError as exc:
            enriched["document_error"] = str(exc)
        return enriched

    def build_plan(
        self, manifest: dict, *, frame: dict | None = None, base_dir: Path | None = None
    ) -> dict[str, Any]:
        """由 layer manifest 生成 ``batch_plan.json`` 结构。

        逐视觉层落到制造层；``dark_purple_negative`` 进 ``unsupported``。

        ``base_dir`` 是图层文件所在目录（manifest 里只存相对文件名）。不传则依次
        试 ``manifest["_base_dir"]``、从图层路径反推、当前目录。
        """
        board = manifest.get("board") or {}
        width_mm = float(board.get("width_mm") or self.config.board.width_mm)
        height_mm = float(board.get("height_mm") or self.config.board.height_mm)
        geometry = self.board_geometry(width_mm, height_mm, frame)
        origin = geometry["origin_mil"]

        layers = manifest.get("layers") or []
        tasks: list[dict[str, Any]] = []
        unsupported: list[dict[str, Any]] = []
        warnings: list[str] = []
        base_dir = Path(base_dir or manifest.get("_base_dir") or self._infer_base_dir(manifest) or ".")

        by_name = {str(item.get("name")): item for item in layers if isinstance(item, dict)}
        counter = 0
        for spec in (LAYER_SPECS[key] for key in VISUAL_ORDER):
            entry = by_name.get(spec.name)
            if entry is None:
                warnings.append(f"manifest 里没有图层 {spec.name}，已跳过")
                continue
            if not spec.supported or spec.manufacturing is None:
                unsupported.append(
                    {
                        "layer": spec.name,
                        "manufacturing_target": None,
                        "action": None,
                        "reason": spec.notes or "该视觉层不落制造层",
                        "kind": spec.kind,
                    }
                )
                continue
            mfg = MANUFACTURING_SPECS[spec.merges_into] if spec.merges_into else None
            if mfg is not None and spec.key != mfg.source_layers[0]:
                # 与别的视觉层合并到同一制造层（gold + red_purple -> top_copper），
                # 由源图层里的第一层负责产出几何，避免重复写两遍铜。
                warnings.append(
                    f"图层 {spec.name} 与 {mfg.source_layers[0]} 同属 {mfg.target}，"
                    "几何由后者的合并结果一次性写入，本层不单独出任务"
                )
                continue
            if mfg is not None and len(mfg.source_layers) > 1:
                # 合并：把多个视觉层的 SVG 轮廓并到一起再出任务
                merged = self._merge_layer_rings(by_name, mfg.source_layers, base_dir, warnings)
                if merged is None:
                    unsupported.append(
                        {
                            "layer": spec.name,
                            "manufacturing_target": mfg.target,
                            "action": mfg.action,
                            "reason": "合并层的 SVG 全部缺失或为空",
                            "kind": spec.kind,
                        }
                    )
                    continue
                counter = self._emit_copper_tasks(
                    tasks, mfg, merged, origin, counter, warnings
                )
                continue
            svg_path = _resolve_layer_file(base_dir, entry.get("svg"))
            if svg_path is None or not svg_path.exists():
                unsupported.append(
                    {
                        "layer": spec.name,
                        "manufacturing_target": spec.manufacturing,
                        "action": spec.action,
                        "reason": f"图层 SVG 缺失：{entry.get('svg')!r}",
                        "kind": spec.kind,
                    }
                )
                continue
            counter += 1
            tasks.append(
                self._make_silk_task(
                    task_id=f"T{counter:02d}",
                    spec=spec,
                    mfg=mfg,
                    svg_path=svg_path,
                    origin=origin,
                )
            )

        plan = {
            "plan_version": "1.0",
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "builder": "pcb_art.eda_adapter.EDAAdapter.build_plan",
            "target": {
                "project": self.project,
                "document": self.document,
                "window": self.window,
                "document_uuid": None,
            },
            "board": {
                "width_mm": width_mm,
                "height_mm": height_mm,
                "width_mil": mm_to_mil(width_mm),
                "height_mil": mm_to_mil(height_mm),
                "origin_mil": origin,
                "frame_mil": geometry["frame_mil"],
                "origin_source": geometry["source"],
                "origin_confirmed": geometry["confirmed"],
            },
            "manifest_sha256": manifest.get("sha256") or manifest.get("manifest_sha256"),
            "tasks": tasks,
            "unsupported": unsupported,
            "warnings": warnings,
        }
        for index, task in enumerate(tasks, 1):
            task["task_id"] = f"T{index:02d}"
        self._write_json("batch_plan.json", plan)
        self.logger.event(
            "eda", "build_plan",
            status="ok" if tasks else "warn",
            tasks=len(tasks), unsupported=len(unsupported), warnings=len(warnings),
            origin_confirmed=plan["board"]["origin_confirmed"],
        )
        return plan

    def _infer_base_dir(self, manifest: dict) -> Path | None:
        """从 manifest 里的图层路径反推 layers/ 所在目录。"""
        for item in manifest.get("layers") or []:
            if not isinstance(item, dict):
                continue
            for key in ("svg", "png"):
                raw = item.get(key)
                if not raw:
                    continue
                path = Path(str(raw))
                if path.is_absolute() and path.exists():
                    return path.parent
        return None

    def _merge_layer_rings(
        self,
        by_name: dict[str, dict],
        sources: Sequence[str],
        base_dir: Path,
        warnings: list[str],
    ) -> ParsedSvg | None:
        """把多个视觉层的 SVG 合成一个 ParsedSvg（铜层的 gold + red_purple）。"""
        merged = ParsedSvg()
        found = False
        for key in sources:
            spec = next((s for s in LAYER_SPECS.values() if s.key == key), None)
            entry = by_name.get(spec.name) if spec else None
            if entry is None:
                warnings.append(f"合并层缺少视觉层 {key} 的记录")
                continue
            svg_path = _resolve_layer_file(base_dir, entry.get("svg"))
            if svg_path is None or not svg_path.exists():
                warnings.append(f"合并层缺少 SVG：{entry.get('svg')!r}")
                continue
            parsed = parse_svg_file(svg_path)
            found = True
            merged.rings.extend(parsed.rings)
            merged.warnings.extend(parsed.warnings)
        if not found or not merged.rings:
            return None
        xs = [p[0] for ring in merged.rings for p in ring.points]
        ys = [p[1] for ring in merged.rings for p in ring.points]
        merged.bbox = (min(xs), min(ys), max(xs), max(ys))
        return merged

    def _emit_copper_tasks(
        self,
        tasks: list[dict[str, Any]],
        mfg: ManufacturingSpec,
        parsed: ParsedSvg,
        origin: Sequence[float],
        counter: int,
        warnings: list[str],
    ) -> int:
        """铜层：填充区域一次只吃一条简单多边形 → 每个连通块一个 task。

        ``fill.create`` 的 ``--points`` 只接受**单环**，孔洞无法表达，会被铜填实。
        实测 project_002 的孔面积占该层 14.5%（紫）/ 20.2%（金）——这是真实的还原
        损失，但不阻断流程：只在 warnings 里如实记录面积占比，供人工决定是否在
        EDA 侧挖空。

        试过用 shapely 把带孔环切成无孔块（形状守恒），但三角化对复杂轮廓会产生
        上千块/环（170 个外环 → 1.8 万 task），写板不可用，已放弃。
        """
        outers, holes = parsed.classify()
        if holes:
            outer_area = sum(r.area for r in outers)
            hole_area = sum(r.area for r in holes)
            ratio = (hole_area / outer_area * 100.0) if outer_area else 0.0
            warnings.append(
                f"{mfg.target}：{len(holes)} 个孔洞轮廓无法用 pcb.fill.create 表达"
                f"（单环限制），孔面积占该层 {ratio:.1f}%，已按实心填充。"
                "需要保留孔洞时在 EDA 里人工挖空，或改用丝印层表达。"
            )
        overlaps = parsed.overlaps()
        if overlaps:
            warnings.append(
                f"{mfg.target}：有 {len(overlaps)} 对轮廓互相重叠（既非包含也非分离），"
                "even-odd 分类可能失真；请检查源图层的掩膜是否串色。"
            )
        if not outers:
            warnings.append(f"{mfg.target}：没有可用的外轮廓，未生成任务")
            return counter
        for ring in outers:
            counter += 1
            points = ring_to_mil_points(ring, board_origin_mil=origin)
            area = polygon_area(points)
            tasks.append(
                {
                    "task_id": f"T{counter:02d}",
                    # 铜层由多个视觉层合并而来，没有单一视觉层名，用制造层 key 标识
                    "layer": mfg.key,
                    "visual_layers": list(mfg.source_layers),
                    "layer_key": mfg.key,
                    "manufacturing_target": mfg.target,
                    "action": mfg.action,
                    "layer_id": mfg.layer_id,
                    "argv": [
                        "pcb", "fill", "create",
                        "--points", json.dumps(points, separators=(",", ":")),
                        "--layer", str(mfg.layer_id),
                    ],
                    "points_mil": points,
                    "expected": {
                        "bbox_mil": polygon_bbox(points),
                        "area_mil2": area,
                        "vertices": len(points),
                        "contours": 1,
                    },
                    "payload": {"points": points, "layer": mfg.layer_id},
                    "dry_run": {"ok": None, "dry_run_available": False},
                    "needs": ["net_optional", "force_large_check"],
                    "status": "planned",
                }
            )
        return counter

    def _make_silk_task(
        self,
        *,
        task_id: str,
        spec: LayerSpec,
        mfg: ManufacturingSpec | None,
        svg_path: Path,
        origin: Sequence[float],
    ) -> dict[str, Any]:
        parsed = parse_svg_file(svg_path)
        place = placement_for_bbox(parsed.ink_bbox(), board_origin_mil=origin)
        min_line = fmt_mil(mm_to_mil(self.config.validation.min_feature_mm))
        argv = [
            "pcb", "silk-import-svg",
            "--file", str(svg_path),
            "--x", fmt_mil(place["x_mil"]),
            "--y", fmt_mil(place["y_mil"]),
            "--width", fmt_mil(place["width_mil"]),
            "--layer", str(spec.layer_id),
            "--min-line-width", min_line,
        ]
        return {
            "task_id": task_id,
            "layer": spec.name,
            "layer_key": spec.key,
            "manufacturing_target": spec.manufacturing,
            "action": spec.action,
            "layer_id": spec.layer_id,
            "svg": str(svg_path),
            "argv": argv,
            "placement": {
                "bbox_mm": list(parsed.ink_bbox()),
                "width_mil": place["width_mil"],
                "height_mil": place["height_mil"],
                "x_mil": place["x_mil"],
                "y_mil": place["y_mil"],
                "scale_mil_per_mm": place["scale_mil_per_mm"],
            },
            "expected": {
                "bbox_mil": place["bbox_mil"],
                "contours": len(parsed.rings),
                "min_feature_mm": self.config.validation.min_feature_mm,
                "min_line_width_mil": float(min_line),
            },
            "payload": {"layer": spec.layer_id},
            "dry_run": {"ok": None, "dry_run_available": True},
            "status": "planned",
        }

    # ---- 前置检查 ----

    def preflight(self, manifest: dict, *, plan: dict | None = None) -> dict[str, Any]:
        """校验 manifest / 图层 / 板框 / 单位，产出 ``preflight.json``。"""
        checks: list[dict[str, Any]] = []
        errors: list[str] = []
        warnings: list[str] = []

        def check(name: str, ok: bool, detail: Any = None, *, fatal: bool = True) -> None:
            checks.append({"name": name, "ok": bool(ok), "detail": detail})
            if not ok:
                (errors if fatal else warnings).append(f"{name}: {detail}")

        health = self.health()
        check("connector", health["ready"], health["blocked_reason"] or f"state={health['state']}")
        frame = self.board_frame()
        check(
            "board_frame",
            bool(frame.get("ok")),
            frame.get("blocked_reason") or f"frame_mil={frame.get('frame_mil')}",
            fatal=False,
        )

        board = manifest.get("board") or {}
        if not board:
            errors.append("manifest 缺少 board 段（width_mm / height_mm）")
            checks.append({"name": "manifest_board", "ok": False, "detail": "缺少 board 段"})
            m_width, m_height = self.config.board.width_mm, self.config.board.height_mm
        else:
            m_width = float(board.get("width_mm") or 0)
            m_height = float(board.get("height_mm") or 0)
            same = (
                abs(m_width - self.config.board.width_mm) < 1e-6
                and abs(m_height - self.config.board.height_mm) < 1e-6
            )
            check(
                "board_size",
                same,
                f"manifest {m_width}x{m_height}mm vs config "
                f"{self.config.board.width_mm}x{self.config.board.height_mm}mm",
            )

        # 真板框（能读到就比，读不到就不比——绝不假装通过）
        if frame.get("ok") and frame.get("frame_mil"):
            fr = frame["frame_mil"]
            fw = mil_to_mm(fr[2] - fr[0])
            fh = mil_to_mm(fr[3] - fr[1])
            check(
                "board_frame_size",
                abs(fw - m_width) < 0.5 and abs(fh - m_height) < 0.5,
                f"板框 {fw:.2f}x{fh:.2f}mm vs manifest {m_width}x{m_height}mm（容差 0.5mm）",
                fatal=False,
            )

        if plan is None:
            plan = self.build_plan(manifest, frame=frame)
        # 有窗口时把 target 的工程/文档身份补全（只读，失败不影响结论）
        if health["ready"]:
            plan["target"] = self._enrich_target(plan.get("target") or {})
        warnings.extend(plan.get("warnings") or [])
        # 板面坐标系口径：能读真板框就用真的，读不到就标明"假设左下角为原点"
        geometry = self.board_geometry(m_width, m_height, frame)

        # 逐任务：action 存在性 / 文件 / 墨迹 / 板内
        for task in plan.get("tasks") or []:
            action = str(task.get("action"))
            try:
                self._assert_action_allowed(action)
                check(f"action_allowed:{task['task_id']}", True, action)
            except EdaError as exc:
                errors.append(str(exc))
                checks.append({"name": f"action_allowed:{task['task_id']}", "ok": False, "detail": str(exc)})
            try:
                info = self.inspect_action(action)
                check(f"action_exists:{task['task_id']}", True, f"{action} mutates={info['is_mutating']}")
            except EdaError as exc:
                errors.append(str(exc))
                checks.append({"name": f"action_exists:{task['task_id']}", "ok": False, "detail": str(exc)})

            svg = task.get("svg")
            if svg:
                path = Path(svg)
                if not path.exists():
                    errors.append(f"{task['task_id']} 的 SVG 不存在：{path}")
                else:
                    try:
                        parsed = parse_svg_file(path)
                        bbox = parsed.ink_bbox()
                        check(
                            f"svg_ink:{task['task_id']}",
                            True,
                            {
                                "bbox_mm": list(bbox),
                                "rings": len(parsed.rings),
                                "contours_hint": len(parsed.rings),
                                "warnings": parsed.warnings,
                            },
                        )
                        warnings.extend(f"{task['task_id']}: {w}" for w in parsed.warnings)
                        inside = (
                            -1e-6 <= bbox[0]
                            and -1e-6 <= bbox[1]
                            and bbox[2] <= m_width + 1e-6
                            and bbox[3] <= m_height + 1e-6
                        )
                        check(
                            f"svg_inside_board:{task['task_id']}",
                            inside,
                            f"墨迹 bbox {tuple(round(v, 3) for v in bbox)} 需落在 0..{m_width} x 0..{m_height} mm",
                        )
                        if not inside:
                            warnings.append(
                                f"{task['task_id']}：图形超出板框，导入后会被板框裁剪（或落到板外）"
                            )
                        # 预期落位 vs 板面（口径见 board_geometry）
                        bbox_mil = task["expected"]["bbox_mil"]
                        ok_pos = self._inside_frame(bbox_mil, geometry["frame_mil"])
                        check(
                            f"placement:{task['task_id']}",
                            ok_pos,
                            {
                                "bbox_mil": [round(v, 3) for v in bbox_mil],
                                "frame_mil": [round(v, 3) for v in geometry["frame_mil"]],
                                "origin_source": geometry["source"],
                            },
                            fatal=geometry["confirmed"],
                        )
                        if not ok_pos:
                            warnings.append(
                                f"{task['task_id']}：预期落位超出板面（{geometry['source']}），"
                                "可能是板框原点假设不成立，需 pcb outline-get 复核"
                            )
                    except EdaError as exc:
                        errors.append(f"{task['task_id']}: {exc}")
                        checks.append({"name": f"svg_ink:{task['task_id']}", "ok": False, "detail": str(exc)})

        unit_report = {
            "svg_unit": "1 user unit = 1 mm（viewBox 语义）",
            "mil_per_mm": MIL_PER_MM,
            "mm_per_mil": MM_PER_MIL,
            "board_width_mil": mm_to_mil(m_width),
            "board_height_mil": mm_to_mil(m_height),
            "note": "silk-import-svg 的 --width 缩放的是墨迹 bbox 宽度，不是 viewBox 宽度；"
                    "本报告里的 width_mil 已按墨迹宽换算。",
        }

        report = {
            "preflight_version": "1.0",
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "ok": not errors,
            "errors": errors,
            "warnings": _dedup(warnings),
            "checks": checks,
            "health": {k: health[k] for k in ("state", "ready", "daemon", "connector", "windows", "blocked_reason")},
            "board_frame": frame,
            "origin_confirmed": bool(frame.get("ok")),
            "blocked_reason": "" if (health["ready"] and not errors) else (errors[0] if errors else health["blocked_reason"]),
            "units": unit_report,
            "layers": self._layer_support_table(),
            "tasks": plan.get("tasks") or [],
            "unsupported": plan.get("unsupported") or [],
            "manual_actions": self._manual_actions(),
        }
        self._write_json("preflight.json", report)
        self.logger.event(
            "eda", "preflight",
            status="ok" if report["ok"] else "error",
            checks=len(checks), errors=len(errors), warnings=len(report["warnings"]),
            blocked_reason=report["blocked_reason"] or None,
        )
        return report

    def _layer_support_table(self) -> list[dict[str, Any]]:
        rows = []
        for key in VISUAL_ORDER:
            spec = LAYER_SPECS[key]
            rows.append(
                {
                    "visual_key": key,
                    "name": spec.name,
                    "kind": spec.kind,
                    "manufacturing_target": spec.manufacturing,
                    "action": spec.action,
                    "layer_id": spec.layer_id,
                    "supported": spec.supported,
                    "notes": spec.notes,
                }
            )
        return rows

    def _manual_actions(self) -> list[dict[str, Any]]:
        """自动流程做不到、必须人来做的事。不许省略。"""
        return [
            {
                "item": "solder_mask_aperture",
                "layers": ["gold_exposed_copper"],
                "reason": SOLDER_MASK_LIMITATION,
            },
            {
                "item": "negative_space",
                "layers": ["dark_purple_negative"],
                "reason": "深紫负空间是无铜区域，不落任何制造层；只能作为布尔依据，由人决定铜层挖空。",
            },
            {
                "item": "board_origin",
                "layers": [],
                "reason": "板框原点未实机确认时，图形落位可能与板框错位；需 pcb outline-get 后复核。",
            },
        ]

    # ---- dry-run ----

    def dry_run(self, plan: dict) -> dict[str, Any]:
        """逐任务 dry-run。

        * 丝印：真的调 ``silk-import-svg --dry-run``（纯 CLI 解析，不碰 editor）；
        * 铜层：``pcb.fill.create`` **没有 dry-run** → 只做几何自检，
          并显式标 ``dry_run_available = false``。
        """
        results: list[dict[str, Any]] = []
        warnings: list[str] = []
        for task in plan.get("tasks") or []:
            action = str(task.get("action"))
            if action == "pcb.silk.import_svg":
                results.append(self._dry_run_silk(task, warnings))
            elif action in ("pcb.fill.create", "pcb.pour.create"):
                results.append(self._dry_run_copper(task, plan, warnings))
            else:
                warnings.append(f"{task.get('task_id')}: action {action} 没有 dry-run 通道，只做静态检查")
                results.append(
                    {
                        "task_id": task.get("task_id"),
                        "action": action,
                        "ok": False,
                        "dry_run_available": False,
                        "reason": "该 action 无 dry-run 通道",
                        "warnings": [],
                    }
                )
        report = {
            "ok": all(item.get("ok") for item in results) if results else False,
            "dry_run_version": "1.0",
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "tasks": results,
            "warnings": _dedup(warnings),
            "unsupported": plan.get("unsupported") or [],
        }
        for task, item in zip(plan.get("tasks") or [], results):
            if "dry_run" in task:
                task["dry_run"] = {
                    "ok": item.get("ok"),
                    "dry_run_available": item.get("dry_run_available"),
                    "bbox_mil": item.get("observed_bbox_mil"),
                    "contours": item.get("contours"),
                    "min_feature_mil": item.get("min_feature_mil"),
                    "dfm_warning": item.get("dfm_warning"),
                }
        # dry-run 结果回写进 batch_plan.json，执行前的那份计划就带证据了
        self._write_json("batch_plan.json", plan)
        self.logger.event(
            "eda", "dry_run",
            status="ok" if report["ok"] else "error",
            tasks=len(results), warnings=len(report["warnings"]),
        )
        return report

    def _dry_run_silk(self, task: dict, warnings: list[str]) -> dict[str, Any]:
        argv = [*[str(a) for a in task.get("argv") or []], "--dry-run"]
        if len(argv) <= 1:
            return {
                "task_id": task.get("task_id"),
                "action": task.get("action"),
                "ok": False,
                "dry_run_available": True,
                "reason": "task 没有 argv，无法 dry-run",
            }
        result = self.cli(argv)
        if not result.ok:
            warnings.append(f"{task['task_id']}: dry-run 失败：{result.error_message}")
            return {
                "task_id": task["task_id"],
                "action": task["action"],
                "ok": False,
                "dry_run_available": True,
                "reason": result.error_message,
                "argv": result.argv,
                "stdout": _clip(result.stdout),
                "stderr": _clip(result.stderr),
            }
        doc = result.payload
        bbox = doc.get("bbox") or {}
        observed = [
            float(bbox.get("minX", 0.0)),
            float(bbox.get("minY", 0.0)),
            float(bbox.get("maxX", 0.0)),
            float(bbox.get("maxY", 0.0)),
        ]
        expected = (task.get("expected") or {}).get("bbox_mil") or []
        diff = [round(observed[i] - expected[i], 3) for i in range(4)] if len(expected) == 4 else None
        tolerance = 0.05  # mil，CLI 内部按 3 位小数处理
        bbox_ok = bool(diff) and all(abs(d) <= max(tolerance, abs(v) * 1e-5) for d, v in zip(diff, expected))
        dfm = doc.get("dfmWarning")
        if dfm:
            warnings.append(f"{task['task_id']}: {dfm}")
        min_feature = doc.get("minFeature")
        if isinstance(min_feature, (int, float)) and float(min_feature) < JLCPCB_SILK_MIN_MIL:
            warnings.append(
                f"{task['task_id']}: min-feature {min_feature} mil 低于嘉立创丝印下限 {JLCPCB_SILK_MIN_MIL} mil"
            )
        return {
            "task_id": task["task_id"],
            "action": task["action"],
            "ok": bbox_ok,
            "dry_run_available": True,
            "observed_bbox_mil": [round(v, 3) for v in observed],
            "expected_bbox_mil": expected,
            "bbox_diff_mil": diff,
            "contours": doc.get("contours"),
            "vertices": doc.get("vertices"),
            "min_feature_mil": min_feature,
            "dfm_warning": dfm,
            "layer": doc.get("layer"),
            "mirror": doc.get("mirror"),
            "width_mil": doc.get("width"),
            "height_mil": doc.get("height"),
            "bbox_ok": bbox_ok,
            "argv": result.argv,
        }

    def _dry_run_copper(self, task: dict, plan: dict, warnings: list[str]) -> dict[str, Any]:
        """fill.create 没有 dry-run：做几何自检并如实标 dry_run_available=false。"""
        points = task.get("points_mil") or (task.get("payload") or {}).get("points") or []
        problems: list[str] = []
        if len(points) < 3:
            problems.append(f"点数 {len(points)} < 3，无法构成多边形")
        area = polygon_area(points) if len(points) >= 3 else 0.0
        if area <= 0:
            problems.append("多边形面积为 0")
        board = plan.get("board") or {}
        board_w = float(board.get("width_mil") or mm_to_mil(self.config.board.width_mm))
        board_h = float(board.get("height_mil") or mm_to_mil(self.config.board.height_mm))
        frame_mil = board.get("frame_mil") or [0.0, 0.0, board_w, board_h]
        board_area = board_w * board_h
        ratio = (area / board_area) if board_area else 0.0
        force_large = ratio > 0.25
        if force_large:
            warnings.append(
                f"{task['task_id']}: 单块填充占板面积 {ratio:.1%} > 25%，"
                "CLI 的 --force-large 守护会拦下；执行时需显式加 --force-large（已写进 argv 提示）"
            )
        bbox = polygon_bbox(points) if points else []
        inside = True
        if bbox:
            inside = self._inside_frame(bbox, frame_mil)
            if not inside:
                problems.append(f"多边形超出板面：bbox={bbox} frame={frame_mil}")
        # Windows 命令行长度上限：--points 全写在 argv 里，点太多一定失败
        length = argv_length([str(a) for a in task.get("argv") or []] + ["--dry-run"])
        if length > MAX_ARGV_CHARS:
            problems.append(
                f"命令行长度约 {length} 字符，超过 Windows 上限 {MAX_ARGV_CHARS}："
                f"该轮廓有 {len(points)} 个顶点，需简化轮廓或拆分（fill.create 没有文件输入）"
            )
        # 超过 25% 板面积时 CLI 会拦，需要显式 --force-large；这里顺手补进 argv 备执行
        if force_large and "--force-large" not in (task.get("argv") or []):
            task["argv"] = [*(task.get("argv") or []), "--force-large"]
            needs = task.setdefault("needs", [])
            if "force_large" not in needs:
                needs.append("force_large")
        return {
            "task_id": task["task_id"],
            "action": task["action"],
            "ok": not problems,
            "dry_run_available": False,
            "reason": "pcb.fill.create 没有 dry-run 通道（action 定义里没有 dryRun 参数），"
                      "这里只做本地几何自检",
            "points": len(points),
            "area_mil2": area,
            "area_ratio": ratio,
            "force_large": force_large,
            "bbox_mil": [round(v, 3) for v in bbox],
            "inside_board": inside,
            "problems": problems,
        }

    # ---- 执行 ----

    def execute(self, plan: dict) -> dict[str, Any]:
        """逐 task 执行。

        规则（方案 §18.3）：

        1. ``config.eda.dry_run_required`` 为真时，任何 task 没有通过的 dry-run 就整体拒绝执行；
        2. 任何一个 task 失败 → 立刻停止，后续 task 标 ``skipped_after_failure``；
        3. 已完成的 task 记录保留，**不重试**。
        """
        tasks: list[dict[str, Any]] = list(plan.get("tasks") or [])
        whitelist_errors: list[str] = []
        for task in tasks:
            try:
                self._assert_action_allowed(str(task.get("action")))
            except EdaError as exc:
                whitelist_errors.append(f"{task.get('task_id')}: {exc}")
        if whitelist_errors:
            raise EdaError("计划里有不允许执行的 action，整批拒绝执行：\n" + "\n".join(whitelist_errors),
                           detail={"errors": whitelist_errors})

        if self.config.eda.dry_run_required:
            missing = [
                str(t.get("task_id"))
                for t in tasks
                if not (isinstance(t.get("dry_run"), dict) and t["dry_run"].get("ok"))
            ]
            if missing:
                raise EdaError(
                    "config.eda.dry_run_required = true，但这些 task 没有通过的 dry-run："
                    f"{missing}。先跑 dry_run() 并让全部 task 通过。",
                    detail={"tasks": missing},
                )

        results: list[dict[str, Any]] = []
        stopped_at: str | None = None
        for index, task in enumerate(tasks):
            task_id = str(task.get("task_id"))
            if stopped_at is not None:
                task["status"] = "skipped_after_failure"
                results.append(
                    {"task_id": task_id, "action": task.get("action"), "status": "skipped_after_failure",
                     "reason": f"前序任务 {stopped_at} 失败，按方案 §18.3 立即停止后续写操作"}
                )
                continue
            task["status"] = "running"
            argv = [str(a) for a in task.get("argv") or []]
            if not argv:
                task["status"] = "failed"
                stopped_at = task_id
                results.append({"task_id": task_id, "action": task.get("action"), "status": "failed",
                                "reason": "task 没有 argv"})
                self.logger.error("eda", "execute", task=task_id, reason="task 没有 argv")
                continue
            timeout = float(task.get("timeout_s") or self.timeout)
            length = argv_length([str(self.bin_path), *self._global_flags(), *argv])
            if length > MAX_ARGV_CHARS:
                reason = (
                    f"命令行长度约 {length} 字符，超过 Windows 上限 {MAX_ARGV_CHARS}，"
                    "不执行（fill.create 只能把点写在 --points 里，需先简化轮廓）"
                )
                task["status"] = "failed"
                stopped_at = task_id
                task["error"] = {"code": "ARGV_TOO_LONG", "message": reason, "argv_len": length}
                results.append({"task_id": task_id, "action": task.get("action"),
                                "status": "failed", "error": task["error"]})
                self.logger.error("eda", "execute", task=task_id, reason=reason)
                continue
            result = self.cli(argv, timeout=timeout)
            if result.ok:
                task["status"] = "done"
                task["result"] = {
                    "primitive_id": _first_of(result.payload, ("primitiveId", "primitive_id", "id")),
                    "bbox": result.payload.get("bbox"),
                    "contours": result.payload.get("contours"),
                    "json": result.payload or None,
                }
                results.append(
                    {"task_id": task_id, "action": task.get("action"), "status": "done",
                     "result": task["result"], "elapsed_s": round(result.elapsed_s, 3)}
                )
                self.logger.event("eda", "execute", status="ok", task=task_id,
                                 task_action=task.get("action"), primitive_id=task["result"]["primitive_id"])
            else:
                task["status"] = "failed"
                stopped_at = task_id
                task["error"] = {
                    "code": result.error_code,
                    "message": result.error_message,
                    "returncode": result.code,
                    "argv": result.argv,
                }
                results.append(
                    {"task_id": task_id, "action": task.get("action"), "status": "failed",
                     "error": task["error"], "elapsed_s": round(result.elapsed_s, 3)}
                )
                self.logger.error(
                    "eda", "execute",
                    task=task_id, task_action=task.get("action"),
                    error_code=result.error_code, message=result.error_message,
                    returncode=result.code,
                    note="已停止后续写操作；不自动重试，需人工核对当前 PCB 状态",
                )

        report = {
            "execution_version": "1.0",
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "ok": stopped_at is None,
            "stopped_at": stopped_at,
            "target": plan.get("target"),
            "tasks": results,
            "plan_tasks": [
                {
                    "task_id": t.get("task_id"),
                    "layer": t.get("layer"),
                    "manufacturing_target": t.get("manufacturing_target"),
                    "action": t.get("action"),
                    "status": t.get("status"),
                    "result": t.get("result"),
                    "error": t.get("error"),
                }
                for t in tasks
            ],
            "unsupported": plan.get("unsupported") or [],
            "manual_actions": self._manual_actions(),
            "calls": len(self.calls),
        }
        self._write_json("execution_log.json", {**report, "cli_calls": self.calls})
        return report

    # ---- 保存 / 重载 / 回读 / 验证 ----

    def save(self) -> dict[str, Any]:
        """``pcb.save``：PCB 编辑在内存里，必须显式保存。"""
        result = self.cli(["pcb", "save"], timeout=180)
        ok = result.ok
        self.logger.event("eda", "save", status="ok" if ok else "error",
                          returncode=result.code, message=result.error_message[:200])
        return {"ok": ok, "argv": result.argv, "json": result.payload or None,
                "message": result.error_message}

    def reload(self) -> dict[str, Any]:
        """``easyeda doc reload``：保存 + 关闭 + 重开（刷新 per-doc 引擎状态）。"""
        args = ["doc", "reload"]
        if self.document:
            args.append(self.document)
        result = self.cli(args, timeout=180)
        ok = result.ok
        self.logger.event("eda", "reload", status="ok" if ok else "error",
                          document=self.document or "(active)", returncode=result.code,
                          message=result.error_message[:200])
        return {"ok": ok, "argv": result.argv, "json": result.payload or None,
                "message": result.error_message}

    def readback(self) -> dict[str, Any]:
        """能读到什么就读什么，并把读不到的**如实列出来**。

        丝印图形（``eda.pcb_PrimitiveImage``）没有 typed 读接口：
        ``pcb.silk.list`` 只列文字，``pcb.image.list`` 只列 DOCUMENT 层参考图。
        """
        probes: dict[str, dict[str, Any]] = {}

        # (key, 说明, argv, timeout)
        # 有 CLI 子命令的走子命令；只有 typed action 的走 `easyeda call`。
        plan: list[tuple[str, str, list[str], float]] = [
            ("outline", "cli", ["pcb", "outline-get"], 120),
            ("pcb_docs", "cli", ["pcb", "docs"], 120),
            ("layers", "cli", ["pcb", "layers"], 120),
            ("image_list", "cli", ["pcb", "image", "list"], 120),
            ("pour_list", "cli", ["pcb", "pour-list"], 120),
            # 丝印只能读文字；CLI 没有 `pcb silk list` 子命令，只能调 typed action
            ("silk_list", "typed_action", ["call", "pcb.silk.list"], 120),
            # 填充要 bbox 只能走 typed action 的 includeBBox（CLI 的 fill list 没有这个开关）
            ("fill_list", "typed_action",
             ["call", "pcb.fill.list", "--payload", '{"includeBBox": true}'], 180),
            ("check", "cli", ["pcb", "check"], 300),
        ]
        for key, channel, args, timeout in plan:
            result = self.cli(args, timeout=timeout)
            probes[key] = {
                "ok": result.ok,
                "channel": channel,
                "json": result.payload or None,
                "error_code": result.error_code,
                "message": result.error_message if not result.ok else "",
                "argv": result.argv,
            }
        if self.out_dir is not None:
            dump_path = self.out_dir / "pcb-dump.json"
            result = self.cli(["pcb", "dump", "--include-copper", "--out", str(dump_path)], timeout=300)
            probes["dump"] = {
                "ok": result.ok,
                "channel": "cli",
                "json": result.payload or None,
                "path": str(dump_path) if dump_path.exists() else None,
                "error_code": result.error_code,
                "message": result.error_message if not result.ok else "",
                "argv": result.argv,
            }

        readable = [k for k, v in probes.items() if v["ok"]]
        unavailable = [k for k, v in probes.items() if not v["ok"]]
        report = {
            "readback_version": "1.0",
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "ok": bool(readable) and not unavailable,
            "probes": probes,
            "readable": readable,
            "unavailable": unavailable,
            "silk_artwork_readable": False,
            "notes": [
                "pcb.silk.list 只返回文字（texts[]），不包含 silk-import-svg 产生的 pcb_PrimitiveImage 图形。",
                "pcb.image.list 只读 DOCUMENT 层 13 的参考图（pcb_PrimitiveObject），"
                "action 描述明确写 'Does not enumerate polygon images'。",
                "SDK 有 eda.pcb_PrimitiveImage.get/getAll，但 v1.20.0 没有包装成 typed action，"
                "而本项目禁止 JS 注入 → 丝印图形只能靠导入返回值 + save/reload + 出图比对做间接验证。",
                "pcb dump --include-copper 里的 silk 段是否包含该图形，需实机确认（见 EDA-FINDINGS §6 C4）。",
            ],
        }
        self.logger.event("eda", "readback", status="ok" if report["ok"] else "warn",
                          readable=readable, unavailable=unavailable)
        return report

    def verify(self, plan: dict, readback: dict) -> dict[str, Any]:
        """比对预期与实际。能证明的写进 ``verified``，证不了的写进 ``unverified``。"""
        verified: list[dict[str, Any]] = []
        unverified: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        probes = readback.get("probes") or {}

        fill_doc = (probes.get("fill_list") or {}).get("json") or {}
        fills = fill_doc.get("fills") if isinstance(fill_doc, dict) else None
        if fills is None and isinstance(fill_doc, dict):
            fills = (fill_doc.get("result") or {}).get("fills") if isinstance(fill_doc.get("result"), dict) else None
        fills = fills or []

        for task in plan.get("tasks") or []:
            task_id = task.get("task_id")
            action = str(task.get("action"))
            expected = task.get("expected") or {}
            if action == "pcb.silk.import_svg":
                got = task.get("result") or {}
                bbox = expected.get("bbox_mil")
                if got.get("primitive_id") and got.get("bbox"):
                    verified.append(
                        {
                            "task_id": task_id,
                            "layer": task.get("layer"),
                            "what": "导入返回值（primitiveId + bbox）",
                            "primitive_id": got["primitive_id"],
                            "bbox": got["bbox"],
                            "expected_bbox_mil": bbox,
                            "evidence": "pcb.silk.import_svg 的返回；access.verification = save-reload",
                        }
                    )
                else:
                    unverified.append(
                        {
                            "task_id": task_id,
                            "layer": task.get("layer"),
                            "what": "丝印图形回读",
                            "reason": "没有可用的 primitiveId/bbox 返回值；且 v1.20.0 没有读取 silk 图形的 typed action",
                        }
                    )
                unverified.append(
                    {
                        "task_id": task_id,
                        "layer": task.get("layer"),
                        "what": "丝印图形的持久化与几何一致性",
                        "reason": "pcb.silk.list 只列文字；需人工用 pcb snapshot 出图或升级 easyeda-agent 后复核",
                        "suggest": "easyeda pcb snapshot --fit-mode board 后与预览图叠加比对",
                    }
                )
                continue
            if action in ("pcb.fill.create", "pcb.pour.create"):
                expected_bbox = expected.get("bbox_mil")
                hit = None
                for item in fills:
                    if not isinstance(item, dict):
                        continue
                    item_bbox = item.get("bbox")
                    if item_bbox and expected_bbox and _bbox_close(item_bbox, expected_bbox, 2.0):
                        hit = item
                        break
                if hit is not None:
                    verified.append(
                        {
                            "task_id": task_id,
                            "layer": task.get("layer"),
                            "what": "铜填充（pcb.fill.list 命中）",
                            "primitive_id": hit.get("primitiveId"),
                            "bbox": hit.get("bbox"),
                            "expected_bbox_mil": expected_bbox,
                        }
                    )
                elif not probes.get("fill_list", {}).get("ok"):
                    unverified.append(
                        {
                            "task_id": task_id,
                            "layer": task.get("layer"),
                            "what": "铜填充回读",
                            "reason": f"pcb.fill.list 不可用：{probes.get('fill_list', {}).get('message')}",
                        }
                    )
                else:
                    failed.append(
                        {
                            "task_id": task_id,
                            "layer": task.get("layer"),
                            "what": "铜填充回读",
                            "reason": "pcb.fill.list 里找不到与预期 bbox 匹配的填充（容差 2 mil）",
                            "expected_bbox_mil": expected_bbox,
                            "observed_count": len(fills),
                        }
                    )
                continue
            unverified.append(
                {"task_id": task_id, "action": action, "what": "验证", "reason": "没有定义该 action 的验证规则"}
            )

        report = {
            "verification_version": "1.0",
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "ok": not failed and not unverified,
            "verified": verified,
            "unverified": unverified,
            "failed": failed,
            "readback_summary": {
                "readable": readback.get("readable"),
                "unavailable": readback.get("unavailable"),
                "silk_artwork_readable": readback.get("silk_artwork_readable"),
            },
            "manual_actions": self._manual_actions(),
        }
        self._write_json("verification.json", report)
        self.logger.event("eda", "verify",
                          status="ok" if report["ok"] else "warn",
                          verified=len(verified), unverified=len(unverified), failed=len(failed))
        return report

    # ---- 落盘 ----

    def _write_json(self, name: str, payload: dict[str, Any]) -> Path | None:
        if self.out_dir is None:
            return None
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        self.logger.event("eda", "write", status="ok", path=str(path))
        return path

    def execution_log(self) -> dict[str, Any]:
        """由内存里的 CLI 调用记录重建 execution_log.json 的内容。"""
        events = [e for e in getattr(self.logger, "events", []) if e.get("stage") == "eda"]
        return {
            "rebuilt_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "cli_calls": self.calls,
            "events": events,
        }


# --------------------------------------------------------------------------
# 模块内小工具
# --------------------------------------------------------------------------

def _split_fields(inputs: Sequence[Any]) -> tuple[list[str], list[str]]:
    """把 ``["x (mil, required — artwork top-left)", "layer optional (3|4)"]``
    拆成 ``(required, optional)`` 两个字段名列表。"""
    required: list[str] = []
    optional: list[str] = []
    for raw in inputs:
        text = str(raw).strip()
        if not text:
            continue
        name = re.split(r"[\s(（]", text, maxsplit=1)[0]
        low = text.lower()
        if "optional" in low or "可选" in low:
            optional.append(name)
        elif "required" in low or "必填" in low:
            required.append(name)
        else:
            required.append(name)
    return required, optional


def _resolve_layer_file(base_dir: Path, raw: Any) -> Path | None:
    if not raw:
        return None
    path = Path(str(raw))
    return path if path.is_absolute() else (Path(base_dir) / path)


def _frame_from_outline(doc: Any) -> list[float] | None:
    """从 ``pcb.outline-get`` 的结果里抠出 ``[minX, minY, maxX, maxY]``（mil）。"""
    if not isinstance(doc, dict):
        return None
    payload = _unwrap(doc)
    if not isinstance(payload, dict):
        return None
    for key in ("bbox", "bounds", "extent", "renderedBBox"):
        value = payload.get(key)
        frame = _bbox_of(value)
        if frame:
            return frame
    # 有些实现给 width/height + origin
    frame = _bbox_of(payload)
    if frame:
        return frame
    return None


def _bbox_of(value: Any) -> list[float] | None:
    if isinstance(value, dict):
        keys = {k.lower(): k for k in value}
        wanted = (("minx", "miny", "maxx", "maxy"), ("x1", "y1", "x2", "y2"))
        for group in wanted:
            if all(k in keys for k in group):
                try:
                    nums = [float(value[keys[k]]) for k in group]
                except (TypeError, ValueError):
                    continue
                return [min(nums[0], nums[2]), min(nums[1], nums[3]),
                        max(nums[0], nums[2]), max(nums[1], nums[3])]
        if all(k in keys for k in ("x", "y", "width", "height")):
            try:
                x = float(value[keys["x"]])
                y = float(value[keys["y"]])
                w = float(value[keys["width"]])
                h = float(value[keys["height"]])
            except (TypeError, ValueError):
                return None
            return [min(x, x + w), min(y, y + h), max(x, x + w), max(y, y + h)]
    if isinstance(value, (list, tuple)) and len(value) >= 4:
        try:
            nums = [float(v) for v in value[:4]]
        except (TypeError, ValueError):
            return None
        return [min(nums[0], nums[2]), min(nums[1], nums[3]),
                max(nums[0], nums[2]), max(nums[1], nums[3])]
    return None


def _first_of(doc: Any, keys: Sequence[str]) -> Any:
    if isinstance(doc, dict):
        for key in keys:
            if key in doc:
                return doc[key]
    return None


def _bbox_close(a: Any, b: Any, tolerance: float) -> bool:
    frame_a = _bbox_of(a)
    frame_b = _bbox_of(b)
    if not frame_a or not frame_b:
        return False
    return all(abs(x - y) <= tolerance for x, y in zip(frame_a, frame_b))


def _dedup(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = str(item)
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out
