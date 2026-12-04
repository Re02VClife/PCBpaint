"""workflows/ 资产测试：文件存在、是合法 API 格式、node_mapping 的 ID 真的在图层里。

不起 ComfyUI：全部是读文件 + 结构断言。
如果本机有 ``tmp/object_info.json``（转换时缓存下来的 object_info），额外做一遍
「输入名 / 必填项」的严格校验；没有就跳过那条，不阻塞离线环境。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
WF = ROOT / "workflows"
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import frontend_to_api as f2a  # noqa: E402

EDIT = WF / "qwen_image_edit_api.json"
FINALIZE = WF / "qwen_image_finalize_api.json"
MAPPING = WF / "node_mapping.json"
VARIANTS = WF / "workflow_variants.json"
OBJECT_INFO_CACHE = ROOT / "tmp" / "object_info.json"

OUTPUT_CLASSES = {"SaveImage", "PreviewImage"}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def edit() -> dict:
    return _load(EDIT)


@pytest.fixture(scope="module")
def finalize() -> dict:
    return _load(FINALIZE)


@pytest.fixture(scope="module")
def mapping() -> dict:
    return _load(MAPPING)


# ---------------------------------------------------------------------------
# 文件与格式
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", [EDIT, FINALIZE, MAPPING, VARIANTS])
def test_workflow_files_exist(path: Path) -> None:
    assert path.is_file(), f"缺少 {path}"
    assert path.stat().st_size > 0


def test_edit_is_api_format_not_frontend(edit: dict) -> None:
    assert "nodes" not in edit and "links" not in edit, "这是前端格式，不是 API 格式"
    assert len(edit) >= 20
    for node_id, node in edit.items():
        assert isinstance(node_id, str) and node_id.isdigit(), f"节点 id {node_id!r} 应该是数字字符串"
        assert isinstance(node, dict)
        assert "class_type" in node and isinstance(node["class_type"], str)
        assert "inputs" in node and isinstance(node["inputs"], dict)


def test_finalize_is_api_format(finalize: dict) -> None:
    assert "nodes" not in finalize and "links" not in finalize
    assert len(finalize) == len(_load(EDIT))


def test_all_links_point_to_existing_nodes(edit: dict, finalize: dict) -> None:
    for workflow, name in ((edit, "edit"), (finalize, "finalize")):
        for node_id, node in workflow.items():
            for input_name, value in (node.get("inputs") or {}).items():
                if isinstance(value, list):
                    assert len(value) == 2, f"{name} 节点 {node_id} 的 {input_name} 连线格式不对"
                    assert value[0] in workflow, (
                        f"{name} 节点 {node_id} 的 {input_name} 指向不存在的节点 {value[0]}"
                    )


def test_no_frontend_only_nodes(edit: dict) -> None:
    types = {node["class_type"] for node in edit.values()}
    assert not (types & {"Note", "MarkdownNote", "Reroute", "PrimitiveNode"})


def test_no_control_after_generate(edit: dict, finalize: dict) -> None:
    for workflow in (edit, finalize):
        for node_id, node in workflow.items():
            assert "control_after_generate" not in (node.get("inputs") or {}), (
                f"节点 {node_id} 混进了前端专用参数 control_after_generate"
            )


# ---------------------------------------------------------------------------
# node_mapping
# ---------------------------------------------------------------------------


def test_mapping_has_contract_keys(mapping: dict) -> None:
    for key in ("prompt_node", "seed_node", "image_input_nodes", "output_node", "width_node", "height_node"):
        assert key in mapping, f"node_mapping 缺少契约要求的键 {key}"
    assert isinstance(mapping["image_input_nodes"], list) and mapping["image_input_nodes"]
    assert isinstance(mapping["notes"], str) and mapping["notes"].strip()


def test_mapping_ids_exist_in_workflows(mapping: dict, edit: dict, finalize: dict) -> None:
    single_keys = ("prompt_node", "seed_node", "output_node", "width_node", "height_node")
    for workflow, name in ((edit, "edit"), (finalize, "finalize")):
        for key in single_keys:
            node_id = str(mapping[key])
            assert node_id in workflow, f"{name}: node_mapping.{key}={node_id} 不在工作流里"
        for node_id in mapping["image_input_nodes"]:
            assert str(node_id) in workflow, f"{name}: image_input_nodes 里的 {node_id} 不在工作流里"
    if mapping.get("resolution_node"):
        assert str(mapping["resolution_node"]) in edit


def test_mapping_semantics(mapping: dict, edit: dict) -> None:
    prompt_node = edit[str(mapping["prompt_node"])]
    assert prompt_node["class_type"] == "PrimitiveStringMultiline"
    assert "value" in prompt_node["inputs"], "提示词节点必须有 value 输入"

    seed_node = edit[str(mapping["seed_node"])]
    assert seed_node["class_type"] == "RandomNoise"
    assert "noise_seed" in seed_node["inputs"]

    output_node = edit[str(mapping["output_node"])]
    assert output_node["class_type"] in OUTPUT_CLASSES
    assert "images" in output_node["inputs"]

    width_node = edit[str(mapping["width_node"])]
    assert "width" in width_node["inputs"] and "height" in width_node["inputs"]

    images = [edit[str(x)] for x in mapping["image_input_nodes"]]
    assert all(node["class_type"] == "LoadImage" for node in images)
    # 顺序有意义：第一张决定构图与宽高比
    assert [int(x) for x in mapping["image_input_nodes"]] == sorted(int(x) for x in mapping["image_input_nodes"])


def test_mapping_resolution_node_controls_encoder(mapping: dict, edit: dict) -> None:
    node = edit[str(mapping["resolution_node"])]
    assert node["class_type"] == "TextEncodeQwenImage21"
    assert isinstance(node["inputs"]["resolution"], int)
    assert "images.image_1" in node["inputs"], "编码器必须接着 image 1"


# ---------------------------------------------------------------------------
# 业务约束：Enhance prompt / Custom output size 必须是关的
# ---------------------------------------------------------------------------


def _primitive_boolean(workflow: dict, keyword: str) -> list[tuple[str, dict]]:
    found = []
    for node_id, node in workflow.items():
        if node.get("class_type") != "PrimitiveBoolean":
            continue
        title = str((node.get("_meta") or {}).get("title") or "").lower()
        if keyword.lower() in title:
            found.append((node_id, node))
    return found


def test_enhance_prompt_is_off(edit: dict) -> None:
    nodes = _primitive_boolean(edit, "enhance")
    assert nodes, "找不到 Enhance prompt 开关节点"
    for node_id, node in nodes:
        assert node["inputs"]["value"] is False, (
            f"节点 {node_id} 打开了 Enhance prompt：Qwen3-VL 重写器会改写 PCB 提示词"
        )


def test_custom_output_size_is_off(edit: dict) -> None:
    nodes = _primitive_boolean(edit, "custom output size")
    assert nodes, "找不到 Custom output size 开关节点"
    for node_id, node in nodes:
        assert node["inputs"]["value"] is False, (
            f"节点 {node_id} 打开了 Custom output size：出图应跟随参考图 1 的尺寸"
        )


# ---------------------------------------------------------------------------
# edit / finalize 的差异
# ---------------------------------------------------------------------------


def test_finalize_diff_is_only_resolution_and_prefix(edit: dict, finalize: dict, mapping: dict) -> None:
    diff = {node_id for node_id in edit if edit[node_id]["inputs"] != finalize[node_id]["inputs"]}
    assert diff == {str(mapping["resolution_node"]), str(mapping["output_node"])}, (
        f"edit 与 finalize 应该只有分辨率与输出前缀不同，实际差异节点：{sorted(diff)}"
    )
    assert finalize[str(mapping["resolution_node"])]["inputs"]["resolution"] > (
        edit[str(mapping["resolution_node"])]["inputs"]["resolution"]
    )
    assert finalize[str(mapping["output_node"])]["inputs"]["filename_prefix"] != (
        edit[str(mapping["output_node"])]["inputs"]["filename_prefix"]
    )


def test_variant_diff_is_documented_inside_files(edit: dict, finalize: dict, mapping: dict) -> None:
    """差异说明必须写在文件里（节点 _meta.description，实测 ComfyUI 会接受）。"""
    res_node = str(mapping["resolution_node"])
    for workflow, name in ((edit, "edit"), (finalize, "finalize")):
        described = {
            node_id
            for node_id, node in workflow.items()
            if isinstance((node.get("_meta") or {}).get("description"), str)
            and (node.get("_meta") or {}).get("description").strip()
        }
        assert described == {res_node, str(mapping["output_node"])}, (
            f"{name} 的差异说明应只写在输出节点与分辨率节点上，实际：{sorted(described)}"
        )
    edit_text = edit[str(mapping["output_node"])]["_meta"]["description"]
    finalize_text = finalize[str(mapping["output_node"])]["_meta"]["description"]
    assert "qwen_image_finalize_api.json" in edit_text
    assert "resolution=1536" in finalize_text
    assert "qwen_image_edit_api.json" in finalize_text


def test_variants_doc_matches_files(edit: dict, finalize: dict) -> None:
    doc = _load(VARIANTS)
    entries = {str(item["节点"]): item for item in doc["differences"]}
    assert entries["18"]["edit"] == edit["18"]["inputs"]["resolution"]
    assert entries["18"]["finalize"] == finalize["18"]["inputs"]["resolution"]
    assert entries["25"]["edit"] == edit["25"]["inputs"]["filename_prefix"]
    assert entries["25"]["finalize"] == finalize["25"]["inputs"]["filename_prefix"]


# ---------------------------------------------------------------------------
# 可选：有 object_info 缓存时做严格校验
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not OBJECT_INFO_CACHE.exists(), reason="没有 tmp/object_info.json 缓存，跳过严格校验")
def test_api_against_cached_object_info(edit: dict, finalize: dict) -> None:
    object_info = _load(OBJECT_INFO_CACHE)
    for workflow, name in ((edit, "edit"), (finalize, "finalize")):
        problems = f2a.validate_api(workflow, object_info, strict=False)
        assert not problems, f"{name} 工作流校验失败：\n" + "\n".join(problems)
