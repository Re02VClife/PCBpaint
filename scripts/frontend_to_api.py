"""把 ComfyUI 前端格式工作流转换成 API 格式（可重复运行）。

前端格式（UI 里 ``Save`` 出来的 JSON）::

    {"nodes": [{"id": 6, "type": "PrimitiveStringMultiline",
                "widgets_values": ["..."], "inputs": [...], "outputs": [...]}, ...],
     "links": [[link_id, 源节点id, 源槽位, 目标节点id, 目标槽位, 类型], ...]}

API 格式（``POST /prompt`` 的 body 里 ``prompt`` 字段需要的结构）::

    {"6": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "..."}},
     "18": {"class_type": "TextEncodeQwenImage21",
            "inputs": {"clip": ["4", 0], "images.image_1": ["26", 0], "resolution": 1024}}}

转换靠 ``GET /object_info`` 做三件事：

1. **确认节点类型存在**：每个 ``class_type`` 都必须在 object_info 里，否则直接报错。
2. **按顺序把 ``widgets_values`` 映射成输入名**：object_info 的
   ``input_order.required`` 然后 ``input_order.optional`` 就是这个节点上控件的顺序。
   只有「控件型」输入才吃一个值（见 :func:`is_widget_spec`），纯连线输入（MODEL/IMAGE/
   LATENT…）不占位；``forceInput`` / ``socketless`` 的输入也不算控件。
3. **把 ``links`` 转成 ``[源节点id, 槽位]``**：目标输入名直接用前端节点 ``inputs[].name``
   —— 它就是后端认的键名（动态输入在这里已经是 ``images.image_1`` 这种扁平名）。

纯前端节点（Note / MarkdownNote / Reroute / PrimitiveNode）不会进 API 图：
Note 直接丢弃，Reroute 穿透，PrimitiveNode 的值直接写进被连的输入。

用法::

    # 联网取 object_info 并转换（顺带缓存一份供离线复用）
    python scripts/frontend_to_api.py \
        --frontend "E:/comfyui/ComfyUI/user/default/workflows/Qwen-Image-2.1 极速6步-图像编辑.json" \
        --out workflows/qwen_image_edit_api.json \
        --finalize-out workflows/qwen_image_finalize_api.json \
        --mapping-out workflows/node_mapping.json \
        --cache-object-info tmp/object_info.json

    # 离线：直接用缓存
    python scripts/frontend_to_api.py --frontend ... --out ... \
        --object-info tmp/object_info.json

    # 只校验已有 API 工作流
    python scripts/frontend_to_api.py --check workflows/qwen_image_edit_api.json \
        --object-info tmp/object_info.json

退出码：0 = 成功且自校验通过；1 = 转换/校验失败（原因打在 stderr，中文）。
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Sequence

# ---------------------------------------------------------------------------
# 常量：靠 object_info 的声明判断「这个输入是不是控件」
# ---------------------------------------------------------------------------

# ComfyUI 里带控件（有可编辑值）的基础类型。
WIDGET_TYPES: frozenset[str] = frozenset({"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"})

# 动态输入类型：父输入本身不是值，真正的键是 `父名.子名`。
DYNAMIC_TYPES: frozenset[str] = frozenset(
    {
        "COMFY_AUTOGROW_V3",
        "COMFY_DYNAMICCOMBO_V3",
        "COMFY_MATCHTYPE_V3",
        "COMFY_DYNAMICSLOT_V3",
        "COMFY_DYNAMICGROUP_V3",
    }
)

# 只有界面意义、后端不接受的输入类型。
SOCKETLESS_TYPES: frozenset[str] = frozenset({"RESOLUTION_PREVIEW"})

# 纯前端节点：不进 API 图。None = 丢弃，Reroute = 穿透，PrimitiveNode = 取值。
DROPPED_TYPES: frozenset[str] = frozenset({"Note", "MarkdownNote"})
REROUTE_TYPE = "Reroute"
PRIMITIVE_TYPE = "PrimitiveNode"

# 输出图片的节点类型，用于找 output_node。
OUTPUT_TYPES: tuple[str, ...] = ("SaveImage", "PreviewImage")

# 前端节点 mode：0=正常，2=静音，4=旁路。
MODE_MUTED = 2
MODE_BYPASS = 4

DEFAULT_BASE_URL = "http://127.0.0.1:8188"


class ConversionError(RuntimeError):
    """转换或自校验失败。消息是给人读的中文完整句子。"""

    def __init__(self, message: str, *, problems: Sequence[str] = ()) -> None:
        self.problems = list(problems)
        detail = "\n".join(f"  - {p}" for p in self.problems)
        super().__init__(message + (f"\n{detail}" if detail else ""))


# ---------------------------------------------------------------------------
# object_info
# ---------------------------------------------------------------------------


def fetch_object_info(base_url: str = DEFAULT_BASE_URL, *, timeout: float = 60.0) -> dict:
    """从运行中的 ComfyUI 取 object_info。"""
    url = base_url.rstrip("/") + "/object_info"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
        raise ConversionError(f"取不到 {url}：ComfyUI 可能没在运行（{exc}）") from exc
    except json.JSONDecodeError as exc:
        raise ConversionError(f"{url} 返回的不是合法 JSON：{exc}") from exc


def load_object_info(path: Path) -> dict:
    """读离线缓存的 object_info。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConversionError(f"object_info 缓存文件不存在：{path}") from exc
    except json.JSONDecodeError as exc:
        raise ConversionError(f"object_info 缓存不是合法 JSON：{path}（{exc}）") from exc
    if not isinstance(data, dict) or not data:
        raise ConversionError(f"object_info 缓存顶层必须是非空对象：{path}")
    return data


# ---------------------------------------------------------------------------
# 输入分类
# ---------------------------------------------------------------------------


def _input_groups(info: dict) -> list[tuple[str, str, Any]]:
    """按「必填在前、选填在后」的顺序展开 (分组, 输入名, 规格)。"""
    declared = info.get("input") or {}
    order = info.get("input_order") or {}
    out: list[tuple[str, str, Any]] = []
    for group in ("required", "optional"):
        names = order.get(group)
        if not names:
            names = list((declared.get(group) or {}).keys())
        for name in names:
            spec = (declared.get(group) or {}).get(name)
            if spec is None:
                continue
            out.append((group, name, spec))
    return out


def _spec_type_and_opts(spec: Any) -> tuple[Any, dict]:
    if isinstance(spec, (list, tuple)):
        io_type = spec[0] if len(spec) > 0 else None
        opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
        return io_type, opts
    return spec, {}


def is_widget_spec(spec: Any) -> bool:
    """这个输入在界面上是不是一个控件（会占一个 widgets_values 槽位）。"""
    io_type, opts = _spec_type_and_opts(spec)
    if isinstance(io_type, list):  # 老式 combo：直接给候选值列表
        return True
    if not isinstance(io_type, str):
        return False
    if io_type in SOCKETLESS_TYPES:
        return False
    if opts.get("socketless"):
        return False
    # forceInput：虽然类型是 STRING/INT，但界面上强制当连线插口用。
    if opts.get("forceInput"):
        return False
    if io_type in DYNAMIC_TYPES:
        # DYNAMICCOMBO 的下拉本身是一个控件；AUTOGROW/MATCHTYPE 是纯插口容器。
        return io_type == "COMFY_DYNAMICCOMBO_V3"
    return io_type in WIDGET_TYPES


def widget_names(info: dict) -> list[str]:
    """按前端控件顺序列出输入名（不含动态子输入、不含纯连线输入）。"""
    return [name for _group, name, spec in _input_groups(info) if is_widget_spec(spec)]


def is_socketless_spec(spec: Any) -> bool:
    """界面专用输入（例如 ResolutionSelector 的 preview）：后端完全不接受。"""
    io_type, opts = _spec_type_and_opts(spec)
    if isinstance(io_type, list) or not isinstance(io_type, str):
        return False
    return io_type in SOCKETLESS_TYPES or bool(opts.get("socketless"))


def socketless_names(info: dict) -> set[str]:
    return {name for _group, name, spec in _input_groups(info) if is_socketless_spec(spec)}


def socket_names(info: dict) -> list[str]:
    """纯连线输入名（含动态输入的父名，不含界面专用输入）。"""
    return [
        name
        for _group, name, spec in _input_groups(info)
        if not is_widget_spec(spec) and not is_socketless_spec(spec)
    ]


def dynamic_children(info: dict) -> dict[str, list[str]]:
    """动态输入 -> 子输入全名列表（``images`` -> ``images.image_1`` …）。"""
    out: dict[str, list[str]] = {}
    for _group, name, spec in _input_groups(info):
        io_type, opts = _spec_type_and_opts(spec)
        if not isinstance(io_type, str) or io_type not in DYNAMIC_TYPES:
            continue
        names: list[str] = []
        if io_type == "COMFY_AUTOGROW_V3":
            template = (opts.get("template") or {}) or {}
            if template.get("names"):
                names = list(template["names"])
            elif template.get("prefix"):
                names = [f"{template['prefix']}{i}" for i in range(int(template.get("max", 1)))]
        elif io_type == "COMFY_DYNAMICCOMBO_V3":
            for option in opts.get("options") or []:
                for group in ("required", "optional"):
                    for child, child_spec in (option.get("inputs") or {}).get(group, {}).items():
                        names.append(child)
                        _ = child_spec
        elif io_type == "COMFY_DYNAMICSLOT_V3":
            for group in ("required", "optional"):
                for child in (opts.get("inputs") or {}).get(group, {}):
                    names.append(child)
        if names:
            out[name] = [f"{name}.{child}" for child in names]
    return out


def allowed_input_names(info: dict) -> set[str]:
    """该节点类型允许出现的所有 API 输入名。"""
    names = set(widget_names(info)) | set(socket_names(info))
    for children in dynamic_children(info).values():
        names |= set(children)
    return names


def required_input_names(info: dict) -> list[str]:
    """必填的 API 输入名（动态输入按 min 展开）。"""
    out: list[str] = []
    for group, name, spec in _input_groups(info):
        if group != "required":
            continue
        io_type, opts = _spec_type_and_opts(spec)
        if not isinstance(io_type, str):
            out.append(name)  # 老式 combo 列表，必填
            continue
        if io_type == "COMFY_AUTOGROW_V3":
            template = (opts.get("template") or {}) or {}
            minimum = int(template.get("min", 1 if io_type == "COMFY_AUTOGROW_V3" else 0))
            base = template.get("names") or [
                f"{template.get('prefix', '')}{i}" for i in range(int(template.get("max", 1)))
            ]
            out.extend(f"{name}.{child}" for child in base[:minimum])
            continue
        if io_type in DYNAMIC_TYPES:  # 动态 combo/matchtype 只要求父值
            out.append(name)
            continue
        out.append(name)
    return out


# ---------------------------------------------------------------------------
# 前端图遍历
# ---------------------------------------------------------------------------


def _link_parts(link: Any) -> tuple[int, int, int, int, int] | None:
    """统一 link 的两种写法（数组 / 对象）。"""
    if isinstance(link, (list, tuple)) and len(link) >= 5:
        return int(link[0]), int(link[1]), int(link[2]), int(link[3]), int(link[4])
    if isinstance(link, dict):
        try:
            return (
                int(link["id"]),
                int(link["origin_id"]),
                int(link["origin_slot"]),
                int(link["target_id"]),
                int(link["target_slot"]),
            )
        except (KeyError, TypeError, ValueError):
            return None
    return None


class _FrontendGraph:
    """前端图索引：节点表 + link 表 + 穿透解析。"""

    def __init__(self, frontend: dict) -> None:
        self.raw = frontend
        nodes = frontend.get("nodes")
        if not isinstance(nodes, list):
            raise ConversionError("前端工作流缺少 nodes 数组，不是 ComfyUI 前端格式")
        self.nodes: dict[str, dict] = {}
        for node in nodes:
            if not isinstance(node, dict) or "id" not in node:
                continue
            self.nodes[str(node["id"])] = node
        self.links: dict[int, tuple[int, int, int, int, int]] = {}
        for link in frontend.get("links") or []:
            parts = _link_parts(link)
            if parts is not None:
                self.links[parts[0]] = parts

    def node(self, node_id: str) -> dict | None:
        return self.nodes.get(str(node_id))

    def output_type(self, node_id: str, slot: int) -> str | None:
        node = self.node(node_id)
        if node is None:
            return None
        outputs = node.get("outputs") or []
        if 0 <= slot < len(outputs):
            return outputs[slot].get("type")
        return None

    def input_link(self, node_id: str, input_name: str) -> int | None:
        node = self.node(node_id)
        if node is None:
            return None
        for slot in node.get("inputs") or []:
            if slot.get("name") == input_name and slot.get("link") is not None:
                return int(slot["link"])
        return None

    def resolve(self, link_id: int | None, *, _seen: frozenset[int] = frozenset()) -> tuple[str, Any]:
        """把一条 link 解析成 ('link', (源节点id, 槽位)) 或 ('value', 字面值)。

        Reroute 穿透；PrimitiveNode 取它的控件值；静音节点视为不可用。
        """
        if link_id is None:
            return "missing", None
        if link_id in _seen:
            raise ConversionError(f"link {link_id} 出现环（Reroute/旁路穿透时自我引用）")
        seen = _seen | {link_id}
        parts = self.links.get(int(link_id))
        if parts is None:
            return "missing", None
        _lid, origin_id, origin_slot, _target_id, _target_slot = parts
        node = self.node(origin_id)
        if node is None:
            raise ConversionError(f"link {link_id} 指向不存在的源节点 {origin_id}")
        node_type = node.get("type")
        mode = int(node.get("mode") or 0)

        if node_type == PRIMITIVE_TYPE:
            values = node.get("widgets_values")
            if isinstance(values, list) and values:
                return "value", values[0]
            raise ConversionError(f"PrimitiveNode {origin_id} 没有 widgets_values，取不到值")

        if node_type == REROUTE_TYPE:
            slots = node.get("inputs") or []
            upstream = next((s.get("link") for s in slots if s.get("link") is not None), None)
            if upstream is None:
                raise ConversionError(f"Reroute {origin_id} 没有上游连线，无法穿透")
            return self.resolve(int(upstream), _seen=seen)

        if mode == MODE_MUTED:
            return "missing", None

        if mode == MODE_BYPASS:
            wanted = self.output_type(origin_id, origin_slot)
            passthrough = None
            for slot in node.get("inputs") or []:
                if slot.get("link") is None:
                    continue
                if wanted is not None and slot.get("type") != wanted:
                    continue
                passthrough = slot.get("link")
                break
            if passthrough is None:
                return "missing", None
            return self.resolve(int(passthrough), _seen=seen)

        return "link", (str(origin_id), int(origin_slot))


# ---------------------------------------------------------------------------
# 转换
# ---------------------------------------------------------------------------


def _assign_widgets(node: dict, info: dict, inputs: dict, notes: list[str]) -> None:
    """把 widgets_values 按 object_info 的控件顺序写进 inputs。"""
    values = node.get("widgets_values")
    names = widget_names(info)
    node_id = node.get("id")

    if values is None:
        return
    if isinstance(values, dict):
        allowed = allowed_input_names(info)
        for key, value in values.items():
            if key in allowed:
                inputs[key] = value
            else:
                notes.append(f"节点 {node_id}: 忽略未知控件键 {key!r}")
        return
    if not isinstance(values, list):
        raise ConversionError(f"节点 {node_id} 的 widgets_values 既不是数组也不是对象")

    for index, name in enumerate(names):
        if index < len(values):
            inputs[name] = values[index]

    extra = values[len(names) :]
    if extra:
        # RandomNoise 的 control_after_generate、LoadImage 的上传按钮都会留在这里，
        # 它们只是界面状态，后端不接受，丢掉即可。
        notes.append(
            f"节点 {node_id}（{node.get('type')}）丢弃 {len(extra)} 个界面专用值："
            f"{json.dumps(extra, ensure_ascii=False)[:80]}"
        )


def _cross_check_widgets(node: dict, info: dict, problems: list[str]) -> None:
    """object_info 的控件顺序必须和前端节点记录的顺序一致，否则位置映射会错位。"""
    slots = node.get("inputs")
    if not isinstance(slots, list) or not slots:
        return
    allowed = allowed_input_names(info)
    front = [s.get("name") for s in slots if s.get("widget") and s.get("name") in allowed]
    # 去重保序（动态子输入可能重复出现在 allowed 里）
    seen: set[str] = set()
    front = [n for n in front if n and not (n in seen or seen.add(n))]
    back = widget_names(info)
    if front != back:
        problems.append(
            f"节点 {node.get('id')}（{node.get('type')}）控件顺序与 object_info 不一致："
            f"前端 {front} / object_info {back}"
        )


def convert_frontend_to_api(
    frontend: dict,
    object_info: dict,
    *,
    strict: bool = True,
) -> tuple[dict, list[str]]:
    """前端工作流 -> API 工作流。返回 (api, 诊断信息)。

    strict=True 时，任何问题都抛 :class:`ConversionError`；否则只收集诊断。
    """
    graph = _FrontendGraph(frontend)
    problems: list[str] = []
    notes: list[str] = []
    api: dict[str, dict] = {}

    for node_id, node in graph.nodes.items():
        node_type = node.get("type")
        mode = int(node.get("mode") or 0)

        if node_type in DROPPED_TYPES or node_type in (REROUTE_TYPE, PRIMITIVE_TYPE):
            continue
        if mode == MODE_MUTED:
            notes.append(f"节点 {node_id}（{node_type}）被静音，已跳过")
            continue

        info = object_info.get(node_type)
        if info is None:
            problems.append(
                f"节点 {node_id} 的类型 {node_type!r} 不在 /object_info 里"
                "（自定义节点没装好，或工作流来自别的 ComfyUI）"
            )
            continue

        inputs: dict[str, Any] = {}
        try:
            _assign_widgets(node, info, inputs, notes)
            _cross_check_widgets(node, info, problems)
            # 连线覆盖控件值：后端以 [源节点, 槽位] 为准。
            for slot in node.get("inputs") or []:
                name = slot.get("name")
                link_id = slot.get("link")
                if link_id is None or not name:
                    continue
                allowed = allowed_input_names(info)
                if name not in allowed:
                    if name in socketless_names(info):
                        notes.append(
                            f"节点 {node_id}（{node_type}）跳过界面专用输入 {name!r}"
                        )
                    else:
                        notes.append(
                            f"节点 {node_id}（{node_type}）忽略 object_info 里没有的输入 {name!r}"
                        )
                    continue
                kind, payload = graph.resolve(int(link_id))
                if kind == "link":
                    inputs[name] = [payload[0], payload[1]]
                elif kind == "value":
                    inputs[name] = payload
                else:
                    # 上游被静音/旁路后没有可用值：能不给就不给，必填的会在校验里报出来。
                    notes.append(f"节点 {node_id} 的输入 {name!r} 上游不可用，已略过")
        except ConversionError as exc:
            problems.append(f"节点 {node_id}（{node_type}）转换失败：{exc}")
            continue

        api[str(node_id)] = {
            "class_type": node_type,
            "inputs": inputs,
            "_meta": {"title": node.get("title") or node_type},
        }

    # 清理：RandomNoise 之类的前端参数不该混进 API 图。
    for node_api in api.values():
        node_api["inputs"].pop("control_after_generate", None)

    problems.extend(validate_api(api, object_info, strict=False))

    if problems and strict:
        raise ConversionError(f"转换结果自校验失败（{len(problems)} 个问题）", problems=problems)
    return api, notes + problems


def validate_api(api: dict, object_info: dict, *, strict: bool = False) -> list[str]:
    """校验 API 工作流：类型存在、输入名合法、必填项齐全、连线可解析。"""
    problems: list[str] = []
    if not isinstance(api, dict) or not api:
        return ["API 工作流为空"]

    for node_id, node in api.items():
        if not isinstance(node, dict):
            problems.append(f"节点 {node_id} 不是对象")
            continue
        class_type = node.get("class_type")
        if not class_type:
            problems.append(f"节点 {node_id} 缺少 class_type")
            continue
        info = object_info.get(class_type)
        if info is None:
            problems.append(f"节点 {node_id} 的 class_type {class_type!r} 不在 /object_info 里")
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            problems.append(f"节点 {node_id}（{class_type}）缺少 inputs 对象")
            continue

        allowed = allowed_input_names(info)
        for name, value in inputs.items():
            if name not in allowed:
                problems.append(f"节点 {node_id}（{class_type}）出现未知输入 {name!r}")
                continue
            if isinstance(value, list):
                if len(value) != 2 or not isinstance(value[0], str) or not isinstance(value[1], int):
                    problems.append(
                        f"节点 {node_id}（{class_type}）的连线 {name!r} 必须是 [节点id, 槽位]，"
                        f"实际是 {value!r}"
                    )
                elif value[0] not in api:
                    problems.append(
                        f"节点 {node_id}（{class_type}）的连线 {name!r} 指向不存在的节点 {value[0]}"
                    )

        for name in required_input_names(info):
            if name not in inputs:
                problems.append(f"节点 {node_id}（{class_type}）缺少必填输入 {name!r}")

    if problems and strict:
        raise ConversionError(f"API 工作流校验失败（{len(problems)} 个问题）", problems=problems)
    return problems


# ---------------------------------------------------------------------------
# 节点映射（ID 全部从真实 API 图里走一遍得到）
# ---------------------------------------------------------------------------


def _resolve_switch(api: dict, node_id: str, input_name: str) -> str | None:
    """沿输入往上找源节点 id，遇到开关节点就按它的 switch 值选分支。"""
    node = api.get(str(node_id))
    if node is None:
        return None
    value = (node.get("inputs") or {}).get(input_name)
    if not (isinstance(value, list) and len(value) == 2):
        return None
    src_id = str(value[0])
    src = api.get(src_id)
    if src is None:
        return None
    src_inputs = src.get("inputs") or {}
    # 开关节点：同时有 switch 和 on_false/on_true。按 switch 的真假选分支继续往上。
    if "switch" in src_inputs and ("on_true" in src_inputs or "on_false" in src_inputs):
        branch = "on_true" if src_inputs.get("switch") else "on_false"
        return _resolve_switch(api, src_id, branch)
    return src_id


def _find_by_class(api: dict, class_type: str) -> list[str]:
    return [nid for nid, node in api.items() if node.get("class_type") == class_type]


def discover_node_mapping(api: dict) -> dict:
    """从真实 API 图里推断 node_mapping（不猜 ID）。"""
    problems: list[str] = []

    # 文本编码节点：prompt 是一路连线进来的，往上走（穿透开关）到真正写提示词的节点。
    encoders = [
        nid
        for nid, node in api.items()
        if "prompt" in (node.get("inputs") or {})
        and node.get("class_type", "").startswith("TextEncode")
    ]
    prompt_node = ""
    for encoder in encoders:
        if isinstance((api[encoder]["inputs"] or {}).get("prompt"), list):
            prompt_node = _resolve_switch(api, encoder, "prompt") or ""
            if prompt_node:
                break
    if not prompt_node:
        problems.append("找不到提示词节点：文本编码节点的 prompt 输入没有连线")

    # 种子节点
    seeds = _find_by_class(api, "RandomNoise") or _find_by_class(api, "KSampler")
    seed_node = seeds[0] if seeds else ""
    if not seed_node:
        problems.append("找不到种子节点（RandomNoise / KSampler）")

    # 参考图输入：按节点 id 数值升序，保证 image 1 在前
    images = sorted(_find_by_class(api, "LoadImage"), key=lambda x: int(x))
    if not images:
        problems.append("找不到参考图输入节点（LoadImage）")

    # 输出节点
    outputs = [nid for t in OUTPUT_TYPES for nid in _find_by_class(api, t)]
    output_node = outputs[0] if outputs else ""
    if not output_node:
        problems.append("找不到输出节点（SaveImage / PreviewImage）")

    # 画布尺寸节点
    width_node = height_node = ""
    for nid, node in api.items():
        inputs = node.get("inputs") or {}
        if "width" in inputs and "height" in inputs:
            width_node = height_node = nid
            break
    if not width_node:
        problems.append("找不到同时带 width/height 的画布节点")

    # 参考图分辨率节点（Qwen-Image-2.1 的 resolution 控件，决定出图总像素）
    resolution_node = ""
    for nid, node in api.items():
        if "resolution" in (node.get("inputs") or {}):
            resolution_node = nid
            break

    if problems:
        raise ConversionError("无法从 API 图推断节点映射", problems=problems)

    mapping = {
        "prompt_node": prompt_node,
        "seed_node": seed_node,
        "image_input_nodes": images,
        "output_node": output_node,
        "width_node": width_node,
        "height_node": height_node,
        # 以下两项是本项目的扩展（契约里的键保持不动，只在后面追加）
        "resolution_node": resolution_node,
        "prompt_input": "value",
        "seed_input": "noise_seed",
        "image_input": "image",
        "notes": "",
    }
    return mapping


def _mapping_notes(api: dict, mapping: dict) -> str:
    out_node = api[mapping["output_node"]]
    prefix = (out_node.get("inputs") or {}).get("filename_prefix")
    enhance = [
        nid
        for nid, node in api.items()
        if node.get("class_type") == "PrimitiveBoolean"
        and "enhance" in str((node.get("_meta") or {}).get("title", "")).lower()
    ]
    enhance_state = [
        f"{nid}={(api[nid]['inputs'] or {}).get('value')}" for nid in enhance
    ] or ["无"]
    return (
        "由 scripts/frontend_to_api.py 依据 GET /object_info 实测生成，节点 ID 全部来自真实 API 工作流。"
        f"提示词写在 {mapping['prompt_node']}（PrimitiveStringMultiline.value），"
        "经开关节点 16 直连文本编码器；Enhance prompt 开关为 "
        f"{', '.join(enhance_state)}（保持关闭，Qwen3-VL 重写器会改写 PCB 提示词）。"
        f"出图尺寸跟随 {mapping['image_input_nodes'][0]}（LoadImage image 1）的宽高比，"
        f"总像素由节点 {mapping['resolution_node']} 的 resolution 控制"
        "（≈resolution×resolution 像素）。"
        f"{mapping['width_node']}（EmptyLatentImage）的 width/height 只在"
        "\"Custom output size\"（节点 30）打开时生效，当前关闭，属预留；"
        "客户端仍按参考图宽高比写入，便于日后切换。"
        "注意：ComfyClient.generate 会用 config.image.preview_max_pixels / final_max_pixels "
        "覆盖节点 18 的 resolution（1MP → 992，2MP → 1408），文件里的 1024 / 1536 是"
        "「直接把这个 JSON 提交给 /prompt」时的默认值。"
        f"输出节点 {mapping['output_node']}（SaveImage，filename_prefix={prefix!r}）。"
        "finalize 工作流与 edit 同图，仅 resolution 与 filename_prefix 不同（见 workflows/workflow_variants.json）。"
    )


def annotate_variant(api: dict, *, variant: str, mapping: dict) -> dict:
    """把「这个文件是哪一档、和另一档差在哪」写进节点 ``_meta``。

    ComfyUI 的 ``/prompt`` 只校验 ``class_type`` / ``inputs``，``_meta`` 里的自定义字段
    会被原样接受（实测：带 description 提交仍能正常出图），所以说明可以留在文件内，
    不必只放旁挂的 workflow_variants.json。
    """
    res_node = str(mapping.get("resolution_node") or "")
    out_node = str(mapping.get("output_node") or "")
    resolution = ((api.get(res_node) or {}).get("inputs") or {}).get("resolution")
    prefix = ((api.get(out_node) or {}).get("inputs") or {}).get("filename_prefix")
    if variant == "finalize":
        text = (
            "终稿变体（高分辨率）。与 qwen_image_edit_api.json 是同一张图，"
            f"只差两处：节点 {res_node} 的 resolution={resolution}（约 2.3MP）、"
            f"节点 {out_node} 的 filename_prefix={prefix!r}。"
            "其余节点、连线、提示词注入点、seed 节点完全一致；Enhance prompt 与 "
            "Custom output size 均为关闭。"
        )
    else:
        first_image = str((mapping.get("image_input_nodes") or ["?"])[0])
        text = (
            "预览变体。出图尺寸跟随节点 "
            f"{first_image}（image 1）的宽高比，总像素由节点 {res_node} 的 "
            f"resolution={resolution} 控制（约 1MP）。"
            "终稿用 qwen_image_finalize_api.json，只提高 resolution 并换输出前缀。"
            f"提示词注入点：节点 {mapping.get('prompt_node')}（PrimitiveStringMultiline.value）；"
            f"seed：节点 {mapping.get('seed_node')}（noise_seed）。"
            "Enhance prompt 与 Custom output size 均为关闭。"
        )
    for node_id in (out_node, res_node):
        node = api.get(node_id)
        if isinstance(node, dict):
            meta = node.setdefault("_meta", {})
            meta["description"] = text
    return api


def make_finalize_variant(api: dict, mapping: dict, *, resolution: int) -> dict:
    """终稿变体：同一张图，只提高参考图分辨率（≈总像素）并换输出前缀。"""
    final = copy.deepcopy(api)
    res_node = mapping.get("resolution_node") or ""
    if res_node and res_node in final:
        inputs = final[res_node].setdefault("inputs", {})
        if "resolution" in inputs:
            inputs["resolution"] = int(resolution)
    out_node = mapping.get("output_node") or ""
    if out_node and out_node in final:
        inputs = final[out_node].setdefault("inputs", {})
        if "filename_prefix" in inputs:
            inputs["filename_prefix"] = "pcb_art/finalize"
    return annotate_variant(final, variant="finalize", mapping=mapping)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _load_json(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConversionError(f"文件不存在：{path}") from exc
    except json.JSONDecodeError as exc:
        raise ConversionError(f"不是合法 JSON：{path}（{exc}）") from exc


def _print_summary(api: dict, notes: Iterable[str]) -> None:
    print(f"API 节点 {len(api)} 个：")
    for node_id in sorted(api, key=lambda x: int(x)):
        node = api[node_id]
        title = (node.get("_meta") or {}).get("title") or ""
        links = sum(1 for v in (node.get("inputs") or {}).values() if isinstance(v, list))
        print(
            f"  {node_id:>3}  {node['class_type']:<26} 输入 {len(node['inputs']):>2} 个"
            f"（连线 {links}） {title}"
        )
    if notes:
        print("诊断：")
        for note in notes:
            print(f"  - {note}")


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="把 ComfyUI 前端工作流转换成 API 格式，并自校验",
    )
    parser.add_argument("--frontend", type=Path, help="前端格式工作流 JSON")
    parser.add_argument("--out", type=Path, help="输出 API 工作流（edit）")
    parser.add_argument("--finalize-out", type=Path, help="同时输出 finalize 变体")
    parser.add_argument("--mapping-out", type=Path, help="同时输出 node_mapping.json")
    parser.add_argument("--finalize-resolution", type=int, default=1536, help="终稿的 resolution")
    parser.add_argument("--object-info", type=Path, help="离线 object_info 缓存（给了就不联网）")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--cache-object-info", type=Path, help="把取到的 object_info 存一份")
    parser.add_argument("--check", type=Path, help="只校验已有的 API 工作流")
    parser.add_argument("--quiet", action="store_true", help="不打印逐节点摘要")
    args = parser.parse_args(argv)

    try:
        object_info = (
            load_object_info(args.object_info) if args.object_info else fetch_object_info(args.base_url)
        )
        if args.cache_object_info:
            _write_json(args.cache_object_info, object_info)
            print(f"object_info 已缓存到 {args.cache_object_info}（{len(object_info)} 个节点类型）")

        if args.check:
            api = _load_json(args.check)
            problems = validate_api(api, object_info, strict=False)
            if problems:
                raise ConversionError(f"{args.check} 校验失败", problems=problems)
            print(f"{args.check} 校验通过（{len(api)} 个节点）")
            return 0

        if not args.frontend or not args.out:
            parser.error("需要 --frontend 与 --out（或用 --check 校验已有文件）")

        frontend = _load_json(args.frontend)
        api, notes = convert_frontend_to_api(frontend, object_info, strict=True)
        mapping = discover_node_mapping(api)
        mapping["notes"] = _mapping_notes(api, mapping)
        annotate_variant(api, variant="edit", mapping=mapping)
        _write_json(args.out, api)
        print(f"已写入 {args.out}（{len(api)} 个节点）")

        if args.finalize_out:
            final = make_finalize_variant(api, mapping, resolution=args.finalize_resolution)
            problems = validate_api(final, object_info, strict=False)
            if problems:
                raise ConversionError("finalize 变体校验失败", problems=problems)
            _write_json(args.finalize_out, final)
            print(f"已写入 {args.finalize_out}（resolution={args.finalize_resolution}）")

        if args.mapping_out:
            _write_json(args.mapping_out, mapping)
            print(f"已写入 {args.mapping_out}")

        if not args.quiet:
            _print_summary(api, notes)
        return 0
    except ConversionError as exc:
        print(f"转换失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
