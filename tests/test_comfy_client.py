"""comfy_client 与前端工作流转 API 的纯函数测试（不依赖 ComfyUI 在线）。

覆盖：
* ``load_workflow`` / ``apply_node_mapping`` / ``resolution_for_pixels`` 的行为与错误分支
* ``ComfyClient`` 的错误翻译（不可达、mode 写错、上传缺文件、/prompt 400、等待超时）
* ``scripts/frontend_to_api.py`` 的转换逻辑（控件顺序、Reroute 穿透、Note 丢弃、
  PrimitiveNode 取值、动态输入扁平键、必填校验）

唯一会碰网络的两个用例都指向 ``127.0.0.1:9``（必定拒绝连接）或用假 Response，
不依赖本机 ComfyUI 是否在跑。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import frontend_to_api as f2a  # noqa: E402  (scripts/frontend_to_api.py)
from pcb_art.comfy_client import (  # noqa: E402
    ComfyClient,
    GenerationResult,
    apply_node_mapping,
    load_workflow,
    meta_path_for,
    resolution_for_pixels,
)
from pcb_art.config import Config  # noqa: E402
from pcb_art.errors import ComfyError, ComfyUnavailable, WorkflowError  # noqa: E402
from pcb_art.log import NullLogger  # noqa: E402


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


def _workflow() -> dict:
    """一个缩小版的真实 API 图：提示词 -> 编码器（带两张参考图）-> 输出。"""
    return {
        "6": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "旧提示词"}},
        "18": {
            "class_type": "TextEncodeQwenImage21",
            "inputs": {
                "clip": ["4", 0],
                "prompt": ["6", 0],
                "negative_prompt": "",
                "resolution": 1024,
                "images.image_1": ["26", 0],
                "images.image_2": ["27", 0],
            },
        },
        "20": {"class_type": "RandomNoise", "inputs": {"noise_seed": 42, "control_after_generate": "randomize"}},
        "25": {"class_type": "SaveImage", "inputs": {"images": ["24", 0], "filename_prefix": "x"}},
        "26": {"class_type": "LoadImage", "inputs": {"image": "woman2.webp"}},
        "27": {"class_type": "LoadImage", "inputs": {"image": "cat.webp"}},
        "28": {"class_type": "BatchImagesNode", "inputs": {"images.image0": ["26", 0], "images.image1": ["27", 0]}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl"}},
    }


def _mapping() -> dict:
    return {
        "prompt_node": "6",
        "seed_node": "20",
        "image_input_nodes": ["26", "27"],
        "output_node": "25",
        "width_node": "8",
        "height_node": "8",
        "resolution_node": "18",
        "prompt_input": "value",
        "seed_input": "noise_seed",
        "image_input": "image",
    }


def _client() -> ComfyClient:
    config = Config()
    config.comfy.base_url = "http://127.0.0.1:9"
    config.comfy.poll_interval = 0.01
    config.comfy.timeout = 5.0
    return ComfyClient(config, NullLogger())


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text or json.dumps(payload or {}, ensure_ascii=False)
        self.content = self.text.encode("utf-8")

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


# ---------------------------------------------------------------------------
# load_workflow
# ---------------------------------------------------------------------------


def test_load_workflow_ok(tmp_path: Path) -> None:
    path = tmp_path / "wf.json"
    path.write_text(json.dumps(_workflow()), encoding="utf-8")
    assert load_workflow(path)["6"]["class_type"] == "PrimitiveStringMultiline"


def test_load_workflow_missing_file(tmp_path: Path) -> None:
    with pytest.raises(WorkflowError, match="不存在"):
        load_workflow(tmp_path / "nope.json")


def test_load_workflow_rejects_frontend_format(tmp_path: Path) -> None:
    path = tmp_path / "frontend.json"
    path.write_text(json.dumps({"nodes": [], "links": []}), encoding="utf-8")
    with pytest.raises(WorkflowError, match="前端格式"):
        load_workflow(path)


def test_load_workflow_rejects_non_api_node(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"1": {"class_type": "X"}}), encoding="utf-8")
    with pytest.raises(WorkflowError, match="class_type 或 inputs"):
        load_workflow(path)


def test_load_workflow_rejects_broken_json(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(WorkflowError, match="合法 JSON"):
        load_workflow(path)


# ---------------------------------------------------------------------------
# apply_node_mapping
# ---------------------------------------------------------------------------


def test_apply_node_mapping_injects_all() -> None:
    api = apply_node_mapping(
        _workflow(), _mapping(), prompt="新的 PCB 提示词", seed=123, image_refs=["pcb_art/a.png"], max_pixels=None
    )
    assert api["6"]["inputs"]["value"] == "新的 PCB 提示词"
    assert api["20"]["inputs"]["noise_seed"] == 123
    assert api["26"]["inputs"]["image"] == "pcb_art/a.png"
    # 只给一张图：节点 27 连同指向它的连线一起被摘掉
    assert "27" not in api
    assert "images.image_2" not in api["18"]["inputs"]
    assert "images.image1" not in api["28"]["inputs"]
    assert api["28"]["inputs"]["images.image0"] == ["26", 0]


def test_apply_node_mapping_keeps_both_images() -> None:
    api = apply_node_mapping(
        _workflow(), _mapping(), prompt="p", seed=1, image_refs=["a.png", "b.png"], max_pixels=None
    )
    assert api["26"]["inputs"]["image"] == "a.png"
    assert api["27"]["inputs"]["image"] == "b.png"
    assert api["18"]["inputs"]["images.image_2"] == ["27", 0]


def test_apply_node_mapping_strips_frontend_only_seed_param() -> None:
    api = apply_node_mapping(_workflow(), _mapping(), prompt="p", seed=7, image_refs=[], max_pixels=None)
    assert "control_after_generate" not in api["20"]["inputs"]
    assert api["20"]["inputs"]["noise_seed"] == 7


def test_apply_node_mapping_does_not_mutate_input() -> None:
    original = _workflow()
    snapshot = json.dumps(original, sort_keys=True)
    apply_node_mapping(original, _mapping(), prompt="p", seed=1, image_refs=["a.png"], max_pixels=500_000)
    assert json.dumps(original, sort_keys=True) == snapshot


def test_apply_node_mapping_rejects_too_many_images() -> None:
    with pytest.raises(WorkflowError, match="参考图有 3 张"):
        apply_node_mapping(_workflow(), _mapping(), prompt="p", seed=1, image_refs=["a", "b", "c"], max_pixels=None)


def test_apply_node_mapping_rejects_unknown_node() -> None:
    mapping = _mapping()
    mapping["prompt_node"] = "999"
    with pytest.raises(WorkflowError, match="prompt_node"):
        apply_node_mapping(_workflow(), mapping, prompt="p", seed=1, image_refs=[], max_pixels=None)


def test_apply_node_mapping_rejects_empty_mapping() -> None:
    with pytest.raises(WorkflowError, match="节点映射为空"):
        apply_node_mapping(_workflow(), {}, prompt="p", seed=1, image_refs=[], max_pixels=None)


def test_apply_node_mapping_rejects_bad_prompt_type() -> None:
    with pytest.raises(WorkflowError, match="prompt 必须是字符串"):
        apply_node_mapping(_workflow(), _mapping(), prompt=None, seed=1, image_refs=[], max_pixels=None)  # type: ignore[arg-type]


def test_apply_node_mapping_sets_resolution() -> None:
    api = apply_node_mapping(
        _workflow(), _mapping(), prompt="p", seed=1, image_refs=[], max_pixels=2_000_000
    )
    # sqrt(2e6) ≈ 1414 -> 32 对齐后 1408
    assert api["18"]["inputs"]["resolution"] == 1408


def test_resolution_for_pixels_bounds() -> None:
    assert resolution_for_pixels(1_000_000) == 992
    assert resolution_for_pixels(1) == 512          # 下限
    assert resolution_for_pixels(100_000_000) == 2048  # 上限


def test_resolution_for_pixels_rejects_non_positive() -> None:
    with pytest.raises(WorkflowError, match="max_pixels"):
        resolution_for_pixels(0)


# ---------------------------------------------------------------------------
# ComfyClient 的错误分支
# ---------------------------------------------------------------------------


def test_health_unreachable_raises_comfy_unavailable() -> None:
    with pytest.raises(ComfyUnavailable, match="连不上 ComfyUI"):
        _client().health()


def test_generate_rejects_unknown_mode() -> None:
    with pytest.raises(ComfyError, match="mode 只支持"):
        _client().generate(prompt="p", dest=Path("x.png"), mode="paint")


def test_upload_missing_file_raises_comfy_error(tmp_path: Path) -> None:
    with pytest.raises(ComfyError, match="参考图不存在"):
        _client().upload_image(tmp_path / "missing.png")


def test_load_mapping_missing_file(tmp_path: Path) -> None:
    config = Config()
    config.comfy.node_mapping = tmp_path / "node_mapping.json"
    with pytest.raises(WorkflowError, match="节点映射文件不存在"):
        ComfyClient(config, NullLogger()).load_mapping()


def test_submit_400_reports_node_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client()
    payload = {
        "error": {"type": "prompt_outputs_failed_validation", "message": "Prompt outputs failed validation"},
        "node_errors": {
            "18": {
                "class_type": "TextEncodeQwenImage21",
                "errors": [
                    {
                        "type": "required_input_missing",
                        "message": "Required input is missing",
                        "details": "images.image_1",
                    }
                ],
            }
        },
    }
    monkeypatch.setattr(client.session, "request", lambda *a, **k: _FakeResponse(400, payload))
    with pytest.raises(WorkflowError) as excinfo:
        client.submit({"18": {"class_type": "TextEncodeQwenImage21", "inputs": {}}})
    message = str(excinfo.value)
    assert "节点 18" in message and "images.image_1" in message


def test_wait_reports_lost_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client()
    monkeypatch.setattr(client, "_json", lambda method, path, **k: {})
    monkeypatch.setattr(client, "_in_queue", lambda prompt_id: False)
    with pytest.raises(ComfyError, match="丢失"):
        client.wait("abc", timeout=5.0)


def test_wait_returns_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client()
    entry = {"prompt_id": "abc", "outputs": {"25": {"images": [{"filename": "a.png"}]}}, "status": {"completed": True, "status_str": "success"}}
    monkeypatch.setattr(client, "_json", lambda method, path, **k: {"abc": entry})
    assert client.wait("abc", timeout=1.0)["outputs"]["25"]["images"][0]["filename"] == "a.png"


def test_wait_raises_on_execution_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client()
    entry = {
        "prompt_id": "abc",
        "outputs": {},
        "status": {
            "status_str": "error",
            "messages": [["execution_error", {"node_id": "2", "node_type": "UNETLoader", "exception_message": "CUDA out of memory"}]],
        },
    }
    monkeypatch.setattr(client, "_json", lambda method, path, **k: {"abc": entry})
    with pytest.raises(ComfyError, match="CUDA out of memory"):
        client.wait("abc", timeout=1.0)


def test_pick_output_prefers_mapped_node() -> None:
    client = _client()
    history = {
        "outputs": {
            "17": {"images": [{"filename": "preview.png"}]},
            "25": {"images": [{"filename": "saved.png", "subfolder": "viggle_turbo", "type": "output"}]},
        }
    }
    assert client._pick_output_image(history, _mapping())["filename"] == "saved.png"


def test_pick_output_falls_back_and_raises() -> None:
    client = _client()
    history = {"outputs": {"99": {"images": [{"filename": "other.png"}]}}}
    assert client._pick_output_image(history, _mapping())["filename"] == "other.png"
    with pytest.raises(ComfyError, match="没有输出图片"):
        client._pick_output_image({"outputs": {}}, _mapping())


def test_meta_path_for() -> None:
    assert meta_path_for(Path("a/b/comfy_smoke.png")) == Path("a/b/comfy_smoke.png.json")


def test_generation_result_to_dict_roundtrip(tmp_path: Path) -> None:
    result = GenerationResult(
        prompt_id="pid",
        image=tmp_path / "x.png",
        seed=5,
        prompt="p",
        workflow="wf.json",
        elapsed_s=1.23456,
        references=[tmp_path / "r.png"],
        history={},
        meta_path=tmp_path / "x.png.json",
    )
    payload = result.to_dict()
    assert payload["seed"] == 5 and payload["elapsed_s"] == 1.235
    assert payload["references"] == [str(tmp_path / "r.png")]


# ---------------------------------------------------------------------------
# 前端 -> API 转换
# ---------------------------------------------------------------------------

ENC_INFO = {
    "TextEncodeQwenImage21": {
        "input": {
            "required": {
                "clip": ["CLIP", {}],
                "prompt": ["STRING", {"multiline": True}],
                "resolution": ["INT", {"default": 1024, "min": 0, "max": 4096, "step": 32}],
                "images": [
                    "COMFY_AUTOGROW_V3",
                    {
                        "template": {
                            "input": {"required": {"image": ["IMAGE", {}]}},
                            "names": ["image_1", "image_2"],
                            "min": 0,
                        }
                    },
                ],
            },
            "optional": {"vae": ["VAE", {}]},
        },
        "input_order": {"required": ["clip", "prompt", "resolution", "images"], "optional": ["vae"]},
    },
    "CLIPLoader": {
        "input": {"required": {"clip_name": [["qwen3vl"], {}]}},
        "input_order": {"required": ["clip_name"]},
    },
    "EmptyLatentImage": {
        "input": {
            "required": {
                "width": ["INT", {"default": 1024}],
                "height": ["INT", {"default": 1024}],
                "batch_size": ["INT", {"default": 1}],
            }
        },
        "input_order": {"required": ["width", "height", "batch_size"]},
    },
    "Mismatch": {
        "input": {"required": {"a": ["INT", {}], "b": ["INT", {}]}},
        "input_order": {"required": ["a", "b"]},
    },
    "PrimitiveStringMultiline": {
        "input": {"required": {"value": ["STRING", {"multiline": True}]}},
        "input_order": {"required": ["value"]},
    },
    "LoadImage": {
        "input": {"required": {"image": [["a.png", "b.png"], {}]}},
        "input_order": {"required": ["image"]},
    },
    "RandomNoise": {
        "input": {"required": {"noise_seed": ["INT", {"control_after_generate": True}]}},
        "input_order": {"required": ["noise_seed"]},
    },
    "SaveImage": {
        "input": {"required": {"images": ["IMAGE", {}], "filename_prefix": ["STRING", {}]}},
        "input_order": {"required": ["images", "filename_prefix"]},
    },
    "ComfySwitchNode": {
        "input": {
            "required": {"switch": ["BOOLEAN", {}]},
            "optional": {
                "on_false": ["COMFY_MATCHTYPE_V3", {"lazy": True}],
                "on_true": ["COMFY_MATCHTYPE_V3", {"lazy": True}],
            },
        },
        "input_order": {"required": ["switch"], "optional": ["on_false", "on_true"]},
    },
    "ForceInputNode": {
        "input": {
            "required": {"value": ["STRING", {"forceInput": True}]},
            "optional": {"preview": ["RESOLUTION_PREVIEW", {"socketless": True}], "size": ["INT", {}]},
        },
        "input_order": {"required": ["value"], "optional": ["preview", "size"]},
    },
}


def _frontend() -> dict:
    """两张参考图 + 提示词 + 开关 + Reroute + 输出，模拟真实图的最小骨架。"""
    return {
        "nodes": [
            {
                "id": 1,
                "type": "MarkdownNote",
                "mode": 0,
                "widgets_values": ["说明文字"],
            },
            {
                "id": 4,
                "type": "CLIPLoader",
                "mode": 0,
                "widgets_values": ["qwen3vl"],
                "inputs": [{"name": "clip_name", "type": "COMBO", "widget": {"name": "clip_name"}, "link": None}],
                "outputs": [{"name": "CLIP", "type": "CLIP", "links": [8]}],
            },
            {
                "id": 8,
                "type": "EmptyLatentImage",
                "mode": 0,
                "widgets_values": [1024, 1024, 1],
                "inputs": [
                    {"name": "width", "type": "INT", "widget": {"name": "width"}, "link": None},
                    {"name": "height", "type": "INT", "widget": {"name": "height"}, "link": None},
                    {"name": "batch_size", "type": "INT", "widget": {"name": "batch_size"}, "link": None},
                ],
                "outputs": [{"name": "LATENT", "type": "LATENT", "links": []}],
            },
            {
                "id": 6,
                "type": "PrimitiveStringMultiline",
                "mode": 0,
                "title": "Prompt",
                "widgets_values": ["旧提示词"],
                "inputs": [{"name": "value", "type": "STRING", "widget": {"name": "value"}, "link": None}],
                "outputs": [{"name": "STRING", "type": "STRING", "links": [2]}],
            },
            {
                "id": 20,
                "type": "RandomNoise",
                "mode": 0,
                "widgets_values": [42, "randomize"],
                "inputs": [{"name": "noise_seed", "type": "INT", "widget": {"name": "noise_seed"}, "link": None}],
                "outputs": [{"name": "NOISE", "type": "NOISE", "links": []}],
            },
            {
                "id": 26,
                "type": "LoadImage",
                "mode": 0,
                "widgets_values": ["a.png", "image"],
                "inputs": [{"name": "image", "type": "COMBO", "widget": {"name": "image"}, "link": None}],
                "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [1]}],
            },
            {
                "id": 27,
                "type": "LoadImage",
                "mode": 0,
                "widgets_values": ["b.png", "image"],
                "inputs": [{"name": "image", "type": "COMBO", "widget": {"name": "image"}, "link": None}],
                "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [3]}],
            },
            {
                "id": 40,
                "type": "ComfySwitchNode",
                "mode": 0,
                "widgets_values": [False],
                "inputs": [
                    {"name": "on_false", "type": "*", "link": 2},
                    {"name": "on_true", "type": "*", "link": None},
                    {"name": "switch", "type": "BOOLEAN", "widget": {"name": "switch"}, "link": None},
                ],
                "outputs": [{"name": "output", "type": "*", "links": [4]}],
            },
            {
                "id": 50,
                "type": "Reroute",
                "mode": 0,
                "inputs": [{"name": "", "type": "*", "link": 4}],
                "outputs": [{"name": "", "type": "*", "links": [5]}],
            },
            {
                "id": 18,
                "type": "TextEncodeQwenImage21",
                "mode": 0,
                "widgets_values": ["", 1024],
                "inputs": [
                    {"name": "clip", "type": "CLIP", "link": 8},
                    {"name": "images.image_1", "type": "IMAGE", "link": 1},
                    {"name": "images.image_2", "type": "IMAGE", "link": 3},
                    {"name": "images.image_3", "type": "IMAGE", "link": None},
                    {"name": "prompt", "type": "STRING", "widget": {"name": "prompt"}, "link": 5},
                    {"name": "resolution", "type": "INT", "widget": {"name": "resolution"}, "link": None},
                ],
                "outputs": [{"name": "positive", "type": "CONDITIONING", "links": [6]}],
            },
            {
                "id": 25,
                "type": "SaveImage",
                "mode": 0,
                "widgets_values": ["out/x"],
                "inputs": [
                    {"name": "images", "type": "IMAGE", "link": 6},
                    {"name": "filename_prefix", "type": "STRING", "widget": {"name": "filename_prefix"}, "link": None},
                ],
                "outputs": [],
            },
        ],
        "links": [
            [1, 26, 0, 18, 1, "IMAGE"],
            [2, 6, 0, 40, 0, "STRING"],
            [3, 27, 0, 18, 2, "IMAGE"],
            [4, 40, 0, 50, 0, "STRING"],
            [5, 50, 0, 18, 4, "STRING"],
            [6, 18, 0, 25, 0, "CONDITIONING"],
            [8, 4, 0, 18, 0, "CLIP"],
        ],
    }


def test_convert_basic_structure() -> None:
    api, _notes = f2a.convert_frontend_to_api(_frontend(), ENC_INFO)
    assert set(api) == {"4", "6", "8", "18", "20", "25", "26", "27", "40"}
    assert api["6"]["class_type"] == "PrimitiveStringMultiline"
    assert api["6"]["inputs"] == {"value": "旧提示词"}
    assert api["26"]["inputs"] == {"image": "a.png"}          # 上传按钮的 "image" 被丢掉
    assert api["20"]["inputs"] == {"noise_seed": 42}          # control_after_generate 被丢掉
    assert api["18"]["inputs"]["images.image_1"] == ["26", 0]
    assert api["18"]["inputs"]["images.image_2"] == ["27", 0]
    assert "images.image_3" not in api["18"]["inputs"]
    assert api["18"]["inputs"]["resolution"] == 1024
    assert api["40"]["inputs"]["switch"] is False
    assert api["25"]["inputs"]["filename_prefix"] == "out/x"


def test_convert_reroute_passes_through() -> None:
    """Reroute 50 夹在开关和编码器之间；穿透后 prompt 应直连开关节点 40。"""
    api, _notes = f2a.convert_frontend_to_api(_frontend(), ENC_INFO)
    assert "50" not in api          # Reroute 不进 API 图
    assert api["18"]["inputs"]["prompt"] == ["40", 0]


def test_convert_drops_frontend_only_nodes() -> None:
    api, _notes = f2a.convert_frontend_to_api(_frontend(), ENC_INFO)
    assert "1" not in api  # MarkdownNote


def test_convert_primitive_node_value_and_missing_link() -> None:
    frontend = _frontend()
    # 让 RandomNoise 的 noise_seed 由 PrimitiveNode 提供
    frontend["nodes"].append({"id": 60, "type": "PrimitiveNode", "mode": 0, "widgets_values": [777]})
    for node in frontend["nodes"]:
        if node["id"] == 20:
            node["inputs"][0]["link"] = 7
    frontend["links"].append([7, 60, 0, 20, 0, "INT"])
    api, _notes = f2a.convert_frontend_to_api(frontend, ENC_INFO)
    assert api["20"]["inputs"]["noise_seed"] == 777
    assert "60" not in api


def test_convert_respects_force_input_and_socketless() -> None:
    frontend = {
        "nodes": [
            {
                "id": 1,
                "type": "ForceInputNode",
                "mode": 0,
                "widgets_values": [512],
                "inputs": [
                    {"name": "value", "type": "STRING", "link": None},
                    {"name": "preview", "type": "RESOLUTION_PREVIEW", "widget": {"name": "preview"}, "link": None},
                    {"name": "size", "type": "INT", "widget": {"name": "size"}, "link": None},
                ],
                "outputs": [],
            }
        ],
        "links": [],
    }
    # value 是 forceInput：必须由连线给，所以这里应该报缺必填
    with pytest.raises(f2a.ConversionError, match="value"):
        f2a.convert_frontend_to_api(frontend, ENC_INFO)

    frontend["links"].append([1, 99, 0, 1, 0, "STRING"])
    frontend["nodes"][0]["inputs"][0]["link"] = 1
    frontend["nodes"].append(
        {"id": 99, "type": "PrimitiveStringMultiline", "mode": 0, "widgets_values": ["s"],
         "inputs": [], "outputs": [{"name": "STRING", "type": "STRING", "links": [1]}]}
    )
    api, _notes = f2a.convert_frontend_to_api(frontend, ENC_INFO)
    assert api["1"]["inputs"] == {"value": ["99", 0], "size": 512}


def test_convert_unknown_class_raises() -> None:
    frontend = {"nodes": [{"id": 1, "type": "NoSuchNode", "mode": 0, "widgets_values": []}], "links": []}
    with pytest.raises(f2a.ConversionError, match="不在 /object_info 里"):
        f2a.convert_frontend_to_api(frontend, ENC_INFO)


def test_convert_missing_required_input_raises() -> None:
    frontend = _frontend()
    # 去掉 clip 之外还少一个必填：把 SaveImage 的 images 连线摘掉
    for node in frontend["nodes"]:
        if node["id"] == 25:
            node["inputs"][0]["link"] = None
    with pytest.raises(f2a.ConversionError, match="缺少必填输入"):
        f2a.convert_frontend_to_api(frontend, ENC_INFO)


def test_convert_widget_order_mismatch_raises() -> None:
    frontend = {
        "nodes": [
            {
                "id": 1,
                "type": "Mismatch",
                "mode": 0,
                "widgets_values": [1, 2],
                "inputs": [
                    {"name": "b", "type": "INT", "widget": {"name": "b"}, "link": None},
                    {"name": "a", "type": "INT", "widget": {"name": "a"}, "link": None},
                ],
                "outputs": [],
            }
        ],
        "links": [],
    }
    with pytest.raises(f2a.ConversionError, match="控件顺序"):
        f2a.convert_frontend_to_api(frontend, ENC_INFO)


def test_convert_link_to_missing_node_raises() -> None:
    frontend = _frontend()
    # 删掉源节点 26，但保留指向它的连线：应当报「指向不存在的源节点」
    frontend["nodes"] = [node for node in frontend["nodes"] if node["id"] != 26]
    with pytest.raises(f2a.ConversionError, match="不存在的源节点|上游不可用"):
        f2a.convert_frontend_to_api(frontend, ENC_INFO)


def test_validate_api_flags_unknown_input() -> None:
    api = {"1": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": "x", "bogus": 1}}}
    problems = f2a.validate_api(api, ENC_INFO)
    assert any("未知输入" in p for p in problems)


def test_validate_api_flags_missing_required() -> None:
    api = {"1": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"}}}
    problems = f2a.validate_api(api, ENC_INFO)
    assert any("缺少必填输入" in p for p in problems)


def test_validate_api_flags_broken_link() -> None:
    api = {"1": {"class_type": "SaveImage", "inputs": {"images": ["404", 0], "filename_prefix": "x"}}}
    problems = f2a.validate_api(api, ENC_INFO)
    assert any("不存在的节点 404" in p for p in problems)


def test_discover_node_mapping_from_api() -> None:
    api, _notes = f2a.convert_frontend_to_api(_frontend(), ENC_INFO)
    mapping = f2a.discover_node_mapping(api)
    assert mapping["prompt_node"] == "6"           # 穿过开关 40（switch=False -> on_false）
    assert mapping["seed_node"] == "20"
    assert mapping["image_input_nodes"] == ["26", "27"]
    assert mapping["output_node"] == "25"
    assert mapping["resolution_node"] == "18"


def test_switch_true_follows_on_true() -> None:
    """开关为 True 时要走 on_true 分支（这里没有连线，应报缺少提示词节点）。"""
    frontend = _frontend()
    for node in frontend["nodes"]:
        if node["id"] == 40:
            node["widgets_values"] = [True]
    api, _notes = f2a.convert_frontend_to_api(frontend, ENC_INFO)
    with pytest.raises(f2a.ConversionError, match="提示词节点"):
        f2a.discover_node_mapping(api)


def test_make_finalize_variant_only_changes_resolution_and_prefix() -> None:
    api, _notes = f2a.convert_frontend_to_api(_frontend(), ENC_INFO)
    mapping = f2a.discover_node_mapping(api)
    final = f2a.make_finalize_variant(api, mapping, resolution=1536)
    diff = {k for k in api if api[k] != final[k]}
    assert diff == {"18", "25"}
    assert final["18"]["inputs"]["resolution"] == 1536
    assert final["18"]["inputs"]["images.image_1"] == api["18"]["inputs"]["images.image_1"]
    assert final["25"]["inputs"]["filename_prefix"] == "pcb_art/finalize"
