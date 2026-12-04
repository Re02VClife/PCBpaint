"""ComfyUI 客户端：上传参考图、提交工作流、等结果、下载图片。

只依赖 `requests`（+ 可选 Pillow，用来读参考图尺寸）。所有 HTTP 失败都翻译成
:mod:`pcb_art.errors` 里的具体异常，调用方不需要认识 requests：

===============  ==========================================================
ComfyUnavailable 服务没起 / 端口不通 / 超时连不上
WorkflowError    工作流文件不是 API 格式、缺节点、映射写错、/prompt 拒绝
ComfyError       生成超时、执行报错、没有输出图、下载失败
===============  ==========================================================

每张落盘图片旁边会写一份 ``<图片文件名>.json`` 元数据（提示词 / seed / 工作流 /
参考图 / prompt_id / 耗时 / 原始 history 片段），便于事后追溯「这张图到底怎么来的」。
"""

from __future__ import annotations

import copy
import json
import math
import secrets
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

import requests

from .config import Config
from .errors import ComfyError, ComfyUnavailable, WorkflowError
from .log import Logger

#: 找输出图时认的节点类型（按优先级）。
OUTPUT_CLASS_TYPES: tuple[str, ...] = ("SaveImage", "PreviewImage")

#: 参考图分辨率控件允许的范围（Qwen-Image-2.1 的 resolution 是 32 的倍数）。
RESOLUTION_MIN = 512
RESOLUTION_MAX = 2048
RESOLUTION_STEP = 32

#: 轮询期间连续多少次在「历史 + 队列」里都找不到任务就判定任务丢了。
MISSING_TOLERANCE = 3


@dataclass
class GenerationResult:
    """一次生成的结果。``image`` / ``meta_path`` 都是绝对路径。"""

    prompt_id: str
    image: Path
    seed: int
    prompt: str
    workflow: str
    elapsed_s: float
    references: list[Path] = field(default_factory=list)
    history: dict = field(default_factory=dict)
    meta_path: Path = Path()

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt_id": self.prompt_id,
            "image": str(self.image),
            "seed": self.seed,
            "prompt": self.prompt,
            "workflow": self.workflow,
            "elapsed_s": round(self.elapsed_s, 3),
            "references": [str(p) for p in self.references],
            "meta_path": str(self.meta_path),
        }


# ---------------------------------------------------------------------------
# 工作流文件与节点映射（纯函数，方便离线测试）
# ---------------------------------------------------------------------------


def load_workflow(path: Path) -> dict:
    """读 API 格式工作流。前端格式、缺字段、空文件都会被拦下并说明。"""
    p = Path(path)
    if not p.exists():
        raise WorkflowError(f"工作流文件不存在：{p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise WorkflowError(f"工作流不是合法 JSON：{p}（{exc}）") from exc
    if not isinstance(data, dict) or not data:
        raise WorkflowError(f"工作流顶层必须是非空对象：{p}")
    if "nodes" in data and "links" in data:
        raise WorkflowError(
            f"{p.name} 是前端格式（有 nodes/links），不是 API 格式；"
            "请先运行 scripts/frontend_to_api.py 转换"
        )
    for node_id, node in data.items():
        if not isinstance(node, dict) or "class_type" not in node or "inputs" not in node:
            raise WorkflowError(
                f"{p.name} 里的 {node_id!r} 不是 API 格式节点（缺 class_type 或 inputs）；"
                "API 格式应为 {node_id: {'class_type': ..., 'inputs': {...}}}"
            )
    return data


def _node(workflow: dict, node_id: str, *, role: str) -> dict:
    node = workflow.get(str(node_id))
    if not isinstance(node, dict):
        raise WorkflowError(f"节点映射错误：{role} 指向的节点 {node_id!r} 不在工作流里")
    if not isinstance(node.get("inputs"), dict):
        raise WorkflowError(f"节点映射错误：{role} 指向的节点 {node_id!r} 没有 inputs")
    return node


def _pick_input(node: dict, preferred: str, fallbacks: Iterable[str], *, role: str, node_id: str) -> str:
    """在节点上找一个可写的输入名：先看映射指定的，再看常见名字。"""
    inputs = node.get("inputs") or {}
    for name in (preferred, *fallbacks):
        if name and name in inputs:
            return name
    raise WorkflowError(
        f"节点映射错误：{role} 指向的节点 {node_id!r} 上没有可写输入"
        f"（找过 {preferred} / {list(fallbacks)}，实际有 {sorted(inputs)}）"
    )


def _drop_node(workflow: dict, node_id: str) -> list[str]:
    """删掉一个节点，并把它在别处的连线一起摘掉。返回被摘掉的 ``目标节点.输入名``。"""
    workflow.pop(str(node_id), None)
    removed: list[str] = []
    for target_id, node in workflow.items():
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for name, value in list(inputs.items()):
            if isinstance(value, list) and len(value) == 2 and str(value[0]) == str(node_id):
                inputs.pop(name)
                removed.append(f"{target_id}.{name}")
    return removed


def apply_node_mapping(
    workflow: dict,
    mapping: dict,
    *,
    prompt: str,
    seed: int,
    image_refs: Sequence[str],
    max_pixels: int | None,
) -> dict:
    """把提示词 / seed / 参考图 / 目标像素数注入 API 工作流，返回新字典（不改入参）。

    * ``prompt``      -> ``mapping["prompt_node"]``（默认写入 ``value`` 输入）
    * ``seed``        -> ``mapping["seed_node"]`` 的 ``noise_seed``；顺手剔除
      ``control_after_generate`` 这类只在界面上存在的参数
    * ``image_refs``  -> 依次写给 ``mapping["image_input_nodes"]``，用不完的 LoadImage
      节点会被摘掉（连带清掉指向它的连线），所以单参考图不会残留上一张猫图
    * ``max_pixels``  -> ``mapping["resolution_node"]`` 的 ``resolution``，
      ≈ ``sqrt(max_pixels)``，按 32 对齐并夹到 [512, 2048]
    """
    if not isinstance(workflow, dict) or not workflow:
        raise WorkflowError("工作流为空，无法注入参数")
    if not isinstance(mapping, dict) or not mapping:
        raise WorkflowError("节点映射为空（workflows/node_mapping.json）")
    if not isinstance(prompt, str):
        raise WorkflowError(f"prompt 必须是字符串，收到 {type(prompt).__name__}")

    result = copy.deepcopy(workflow)

    # ---- 提示词 ----
    prompt_node_id = str(mapping.get("prompt_node") or "")
    if not prompt_node_id:
        raise WorkflowError("节点映射缺少 prompt_node")
    prompt_node = _node(result, prompt_node_id, role="prompt_node")
    prompt_input = _pick_input(
        prompt_node,
        str(mapping.get("prompt_input") or ""),
        ("value", "text", "prompt", "string"),
        role="prompt_node",
        node_id=prompt_node_id,
    )
    prompt_node["inputs"][prompt_input] = prompt

    # ---- seed ----
    seed_node_id = str(mapping.get("seed_node") or "")
    seed_value = int(seed) % (2**63)
    if seed_node_id:
        seed_node = _node(result, seed_node_id, role="seed_node")
        seed_input = _pick_input(
            seed_node,
            str(mapping.get("seed_input") or ""),
            ("noise_seed", "seed"),
            role="seed_node",
            node_id=seed_node_id,
        )
        seed_node["inputs"][seed_input] = seed_value
        # 前端参数不能混进 API 图：后端会当成未知输入拒绝整个工作流。
        seed_node["inputs"].pop("control_after_generate", None)
        seed_node["inputs"].pop("randomize", None)

    # ---- 参考图 ----
    image_nodes = [str(x) for x in (mapping.get("image_input_nodes") or [])]
    refs = [str(r) for r in (image_refs or []) if str(r)]
    if len(refs) > len(image_nodes):
        raise WorkflowError(
            f"参考图有 {len(refs)} 张，但工作流只有 {len(image_nodes)} 个图片输入节点"
            f"（{image_nodes}）；请减少参考图或换成带更多 LoadImage 的工作流"
        )
    image_input = str(mapping.get("image_input") or "image")
    for index, node_id in enumerate(image_nodes):
        node = _node(result, node_id, role=f"image_input_nodes[{index}]")
        if index < len(refs):
            node["inputs"][image_input] = refs[index]
    for unused in image_nodes[len(refs) :]:
        _drop_node(result, unused)

    # ---- 目标像素数 ----
    if max_pixels:
        resolution_node_id = str(mapping.get("resolution_node") or "")
        if resolution_node_id and resolution_node_id in result:
            inputs = result[resolution_node_id].setdefault("inputs", {})
            if "resolution" in inputs:
                inputs["resolution"] = resolution_for_pixels(int(max_pixels))

    return result


def resolution_for_pixels(max_pixels: int) -> int:
    """把「目标总像素」换算成 Qwen-Image-2.1 的 resolution（32 对齐、带夹取）。"""
    if max_pixels <= 0:
        raise WorkflowError(f"max_pixels 必须为正数，收到 {max_pixels}")
    side = math.sqrt(float(max_pixels))
    steps = round(side / RESOLUTION_STEP)
    value = max(1, steps) * RESOLUTION_STEP
    return int(max(RESOLUTION_MIN, min(RESOLUTION_MAX, value)))


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------


class ComfyClient:
    """ComfyUI HTTP 客户端。线程安全性：requests.Session 在单线程里用即可。"""

    def __init__(self, config: Config, logger: Logger) -> None:
        self.config = config
        self.logger = logger
        self.base_url = str(config.comfy.base_url).rstrip("/")
        self.timeout = float(config.comfy.timeout)
        self.poll_interval = float(config.comfy.poll_interval)
        self.session = requests.Session()

    # ---- 基础设施 ----

    def _url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def _request(self, method: str, path: str, *, timeout: float | None = None, **kwargs: Any):
        """发一个请求；连不上就抛 ComfyUnavailable。"""
        url = self._url(path)
        try:
            return self.session.request(
                method, url, timeout=self.timeout if timeout is None else timeout, **kwargs
            )
        except requests.exceptions.RequestException as exc:
            raise ComfyUnavailable(f"连不上 ComfyUI（{self.base_url}）：{exc}") from exc

    def _json(self, method: str, path: str, *, timeout: float | None = None, **kwargs: Any) -> Any:
        resp = self._request(method, path, timeout=timeout, **kwargs)
        if resp.status_code >= 400:
            raise ComfyError(
                f"ComfyUI {method} {path} 返回 {resp.status_code}：{_short(resp.text)}"
            )
        try:
            return resp.json()
        except ValueError as exc:
            raise ComfyError(f"ComfyUI {method} {path} 返回的不是 JSON：{_short(resp.text)}") from exc

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> "ComfyClient":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ---- 接口 ----

    def health(self) -> dict:
        """探活。不可达抛 ComfyUnavailable。"""
        try:
            stats = self._json("GET", "/system_stats", timeout=10.0)
        except ComfyError as exc:
            # 服务在但报错，也算不可用——上层只关心「能不能用」。
            raise ComfyUnavailable(f"ComfyUI 健康检查失败：{exc}") from exc
        self.logger.event(
            "comfy", "health", version=(stats.get("system") or {}).get("comfyui_version", "?")
        )
        return stats if isinstance(stats, dict) else {"raw": stats}

    def upload_image(self, path: Path, *, subfolder: str = "pcb_art") -> str:
        """上传参考图，返回可以直接写进 ``LoadImage.image`` 的引用（``subfolder/name``）。"""
        p = Path(path)
        if not p.exists():
            raise ComfyError(f"参考图不存在：{p}")
        if not p.is_file():
            raise ComfyError(f"参考图不是文件：{p}")
        mime = _guess_mime(p)
        with p.open("rb") as handle:
            files = {"image": (p.name, handle, mime)}
            data = {"subfolder": subfolder, "overwrite": "true", "type": "input"}
            resp = self._request("POST", "/upload/image", files=files, data=data, timeout=120.0)
        if resp.status_code >= 400:
            raise ComfyError(f"上传参考图失败（{p.name}）：HTTP {resp.status_code} {_short(resp.text)}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ComfyError(f"上传参考图返回的不是 JSON：{_short(resp.text)}") from exc
        name = str(payload.get("name") or p.name)
        response_subfolder = str(payload.get("subfolder") or subfolder or "").strip("/")
        ref = f"{response_subfolder}/{name}" if response_subfolder else name
        self.logger.event("comfy", "upload", file=str(p), ref=ref)
        return ref

    def submit(self, workflow: dict, *, client_id: str | None = None) -> str:
        """提交工作流，返回 prompt_id。工作流被拒时把 ComfyUI 的 node_errors 原文带出来。"""
        if not isinstance(workflow, dict) or not workflow:
            raise WorkflowError("提交的工作流为空")
        body = {"prompt": workflow, "client_id": client_id or uuid.uuid4().hex}
        resp = self._request("POST", "/prompt", json=body, timeout=60.0)
        if resp.status_code >= 400:
            raise WorkflowError(_format_prompt_error(resp))
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ComfyError(f"/prompt 返回的不是 JSON：{_short(resp.text)}") from exc
        prompt_id = str(payload.get("prompt_id") or "")
        if not prompt_id:
            raise ComfyError(f"/prompt 没有返回 prompt_id：{_short(json.dumps(payload, ensure_ascii=False))}")
        self.logger.event("comfy", "submit", prompt_id=prompt_id, nodes=len(workflow))
        return prompt_id

    def wait(self, prompt_id: str, *, timeout: float | None = None) -> dict:
        """轮询 /history 直到这个 prompt 出结果；超时抛 ComfyError。"""
        limit = self.timeout if timeout is None else float(timeout)
        deadline = time.monotonic() + limit
        missing = 0
        while True:
            # 单次 HTTP 超时不能太短：采样期间服务端可能整块阻塞在 GPU 上，
            # 30s 会在 Qwen-Image（实测单张 56~115s）执行到一半时假报"连不上"。
            # 真正的总超时由上面的 deadline 控制，这里只防"完全卡死"。
            history = self._json("GET", f"/history/{prompt_id}", timeout=180.0)
            entry = history.get(prompt_id) if isinstance(history, dict) else None
            if isinstance(entry, dict) and entry:
                status = entry.get("status") or {}
                if str(status.get("status_str")) == "error":
                    raise ComfyError(
                        f"ComfyUI 执行 {prompt_id} 失败：{_format_execution_error(status)}"
                    )
                if status.get("completed") is False and status.get("status_str") not in {"success", None}:
                    pass  # 还在跑，继续等
                elif entry.get("outputs") or status.get("completed"):
                    self.logger.event("comfy", "wait", prompt_id=prompt_id, outputs=len(entry.get("outputs") or {}))
                    return entry
            elif isinstance(history, dict):
                # 历史里没有：可能还在排队，也可能任务丢了（服务重启过）。
                missing += 1
                if missing >= MISSING_TOLERANCE and not self._in_queue(prompt_id):
                    raise ComfyError(
                        f"prompt {prompt_id} 既不在历史里也不在队列里，任务可能已丢失"
                        "（ComfyUI 重启过？）"
                    )
            if time.monotonic() >= deadline:
                raise ComfyError(f"等待 {prompt_id} 超时（{limit:.0f} 秒）")
            time.sleep(max(0.2, self.poll_interval))

    def _in_queue(self, prompt_id: str) -> bool:
        try:
            queue = self._json("GET", "/queue", timeout=15.0)
        except (ComfyError, ComfyUnavailable):
            return True  # 查不到队列不算「丢了」，别误报
        for key in ("queue_running", "queue_pending"):
            for item in queue.get(key) or []:
                if isinstance(item, (list, tuple)) and len(item) > 1 and str(item[1]) == prompt_id:
                    return True
        return False

    def download(self, image_ref: dict, dest: Path) -> Path:
        """按 history 里的图片引用下载到 dest。"""
        if not isinstance(image_ref, dict) or not image_ref.get("filename"):
            raise ComfyError(f"输出图片引用不合法：{image_ref!r}")
        params = {
            "filename": image_ref.get("filename"),
            "subfolder": image_ref.get("subfolder", ""),
            "type": image_ref.get("type", "output"),
        }
        resp = self._request("GET", "/view", params=params, timeout=120.0)
        if resp.status_code >= 400:
            raise ComfyError(
                f"下载图片失败（{image_ref.get('filename')}）：HTTP {resp.status_code} {_short(resp.text)}"
            )
        payload = resp.content
        if not payload:
            raise ComfyError(f"下载到的图片是空的：{image_ref.get('filename')}")
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        self.logger.event("comfy", "download", file=str(target), bytes=len(payload))
        return target

    # ---- 主流程 ----

    def load_mapping(self) -> dict:
        path = Path(self.config.comfy.node_mapping)
        if not path.exists():
            raise WorkflowError(f"节点映射文件不存在：{path}")
        try:
            mapping = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise WorkflowError(f"节点映射不是合法 JSON：{path}（{exc}）") from exc
        if not isinstance(mapping, dict) or not mapping:
            raise WorkflowError(f"节点映射必须是对象：{path}")
        return mapping

    def workflow_path(self, mode: str) -> Path:
        if mode == "edit":
            return Path(self.config.comfy.edit_workflow)
        if mode == "finalize":
            return Path(self.config.comfy.finalize_workflow)
        raise ComfyError(f"mode 只支持 'edit' / 'finalize'，收到 {mode!r}")

    def generate(
        self,
        *,
        prompt: str,
        seed: int | None = None,
        reference_images: Sequence[Path] = (),
        dest: Path,
        mode: str = "edit",
        max_pixels: int | None = None,
    ) -> GenerationResult:
        """跑一次完整生成：上传 -> 注入 -> 提交 -> 等待 -> 下载 -> 写元数据。"""
        started = time.monotonic()
        workflow_path = self.workflow_path(mode)
        workflow = load_workflow(workflow_path)
        mapping = self.load_mapping()

        seed_value = int(seed) if seed is not None else secrets.randbelow(2**63)
        refs = [Path(p) for p in (reference_images or [])]
        if not refs:
            # edit 工作流靠参考图 1 定构图与宽高比；没有参考图时出图尺寸会失真。
            self.logger.warn("comfy", "generate_without_reference", mode=mode,
                             hint="没有参考图，出图尺寸将无法跟随原图比例")
        pixels = int(max_pixels) if max_pixels else (
            int(self.config.image.final_max_pixels)
            if mode == "finalize"
            else int(self.config.image.preview_max_pixels)
        )

        uploaded = [self.upload_image(p) for p in refs]
        resolved = apply_node_mapping(
            workflow,
            mapping,
            prompt=prompt,
            seed=seed_value,
            image_refs=uploaded,
            max_pixels=pixels,
        )
        self._apply_canvas_size(resolved, mapping, refs, pixels)

        prompt_id = self.submit(resolved)
        history = self.wait(prompt_id)
        image_ref = self._pick_output_image(history, mapping)
        image_path = self.download(image_ref, Path(dest)).resolve()
        elapsed = time.monotonic() - started

        result = GenerationResult(
            prompt_id=prompt_id,
            image=image_path,
            seed=seed_value,
            prompt=prompt,
            workflow=workflow_path.name,
            elapsed_s=elapsed,
            references=[p.resolve() for p in refs],
            history={
                "outputs": history.get("outputs") or {},
                "status": history.get("status") or {},
            },
            meta_path=meta_path_for(image_path),
        )
        _write_meta(result, extra={
            "mode": mode,
            "max_pixels": pixels,
            "comfy_base_url": self.base_url,
            "loaded_workflow": str(workflow_path),
            "node_mapping": str(Path(self.config.comfy.node_mapping)),
            "image_ref": image_ref,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        })
        self.logger.event(
            "comfy", "generate", status="ok", prompt_id=prompt_id, image=str(result.image),
            seed=seed_value, elapsed_s=round(elapsed, 2), pixels=pixels,
        )
        return result

    def _apply_canvas_size(
        self, workflow: dict, mapping: dict, refs: Sequence[Path], max_pixels: int
    ) -> None:
        """按参考图 1 的宽高比写 EmptyLatentImage 的 width/height（预留给 Custom output size）。"""
        width_node = str(mapping.get("width_node") or "")
        height_node = str(mapping.get("height_node") or "")
        if not width_node or not refs:
            return
        size = _image_size(refs[0])
        if size is None:
            return
        src_w, src_h = size
        if src_w <= 0 or src_h <= 0:
            return
        scale = math.sqrt(max_pixels / float(src_w * src_h))
        width = max(64, int(round(src_w * scale / 32.0)) * 32)
        height = max(64, int(round(src_h * scale / 32.0)) * 32)
        for node_id, value in ((width_node, width), (height_node, height)):
            node = workflow.get(node_id)
            if not isinstance(node, dict):
                continue
            inputs = node.setdefault("inputs", {})
            name = "width" if node_id == width_node else "height"
            if name in inputs:
                inputs[name] = value

    def _pick_output_image(self, history: dict, mapping: dict) -> dict:
        """从 history.outputs 里挑一张图（优先节点映射指定的输出节点）。"""
        outputs = history.get("outputs") or {}
        if not isinstance(outputs, dict):
            raise ComfyError("history.outputs 不是对象，无法定位输出图片")

        preferred = str(mapping.get("output_node") or "")
        ordered: list[tuple[str, dict]] = []
        if preferred and isinstance(outputs.get(preferred), dict):
            ordered.append((preferred, outputs[preferred]))
        for node_id, payload in outputs.items():
            if str(node_id) != preferred and isinstance(payload, dict):
                ordered.append((str(node_id), payload))

        for node_id, payload in ordered:
            images = payload.get("images")
            if isinstance(images, list) and images and isinstance(images[0], dict):
                image = images[0]
                if image.get("filename"):
                    return image
        raise ComfyError(
            "工作流跑完了但没有输出图片（outputs 里没有 SaveImage/PreviewImage 的 images[0]）"
            f"：{_short(json.dumps(outputs, ensure_ascii=False))}"
        )


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------


def meta_path_for(image: Path) -> Path:
    """图片旁边的元数据路径：``a.png`` -> ``a.png.json``。"""
    p = Path(image)
    return p.with_name(p.name + ".json")


def _write_meta(result: GenerationResult, extra: dict) -> Path:
    payload = result.to_dict()
    # 原始 history 片段（outputs + status）一并落盘，出问题时不用重跑就能查。
    payload["history"] = result.history
    payload.update(extra)
    path = result.meta_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _guess_mime(path: Path) -> str:
    suffix = path.suffix.lower()
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".bmp": "image/bmp",
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
    }.get(suffix, "application/octet-stream")


def _image_size(path: Path) -> tuple[int, int] | None:
    """读图片宽高；Pillow 缺失或读失败时返回 None（不阻断生成）。"""
    try:
        from PIL import Image  # 局部导入：没有 Pillow 时其余功能仍可用
    except ImportError:  # pragma: no cover - Pillow 是项目依赖
        return None
    try:
        with Image.open(path) as img:
            return int(img.width), int(img.height)
    except OSError:
        return None


def _short(text: Any, limit: int = 400) -> str:
    s = str(text)
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _format_prompt_error(resp: requests.Response) -> str:
    """把 /prompt 的 400 响应翻译成人能读的句子（原文同样保留）。"""
    head = f"ComfyUI 拒绝了工作流（HTTP {resp.status_code}）"
    try:
        payload = resp.json()
    except ValueError:
        return f"{head}：{_short(resp.text)}"
    if not isinstance(payload, dict):
        return f"{head}：{_short(resp.text)}"

    lines: list[str] = []
    error = payload.get("error")
    if isinstance(error, dict):
        message = error.get("message") or error.get("type") or ""
        details = error.get("details") or ""
        lines.append(f"{message} {details}".strip())
    elif error:
        lines.append(str(error))

    node_errors = payload.get("node_errors") or {}
    if isinstance(node_errors, dict):
        for node_id, info in node_errors.items():
            if not isinstance(info, dict):
                continue
            class_type = info.get("class_type", "?")
            for item in info.get("errors") or []:
                if not isinstance(item, dict):
                    continue
                message = item.get("message") or ""
                details = item.get("details") or ""
                lines.append(f"节点 {node_id}（{class_type}）：{message} {details}".strip())
    body = "；".join(x for x in lines if x) or _short(resp.text)
    return f"{head}：{body}"


def _format_execution_error(status: dict) -> str:
    parts: list[str] = []
    for item in status.get("messages") or []:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        kind, payload = item
        if kind in {"execution_error", "execution_interrupted"} and isinstance(payload, dict):
            node = payload.get("node_id", "?")
            class_type = payload.get("node_type", "?")
            message = payload.get("exception_message") or payload.get("exception_type") or kind
            parts.append(f"节点 {node}（{class_type}）：{str(message).strip()}")
    return "；".join(parts) or _short(json.dumps(status, ensure_ascii=False))
