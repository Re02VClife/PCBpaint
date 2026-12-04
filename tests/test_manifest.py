"""manifest 的构建、往返、schema 手写校验测试。"""

from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from pcb_art.config import Config  # noqa: E402
from pcb_art.errors import ManifestError  # noqa: E402
from pcb_art.hashing import sha256_file  # noqa: E402
from pcb_art.manifest import (  # noqa: E402
    MANIFEST_VERSION,
    build_manifest,
    manifest_sha256,
    read_manifest,
    validate_manifest,
    write_manifest,
)
from pcb_art.validators import Issue  # noqa: E402

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_PNG_SVG = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="54mm" '
    'height="86mm" viewBox="0 0 54 86">\n'
    '<path d="M 1 1 L 5 1 L 5 5 Z" fill="#FFFFFF" fill-rule="evenodd"/>\n'
    "</svg>\n"
)


def _png(path: Path, size: tuple[int, int] = (638, 1016)) -> Path:
    from PIL import Image

    Image.new("RGBA", size, (255, 255, 255, 0)).save(path)
    return path


def _svg(path: Path) -> Path:
    path.write_text(_PNG_SVG, encoding="utf-8")
    return path


def _layers(tmp_path: Path) -> list[dict]:
    art = tmp_path / "layers"
    art.mkdir(exist_ok=True)
    entries = [
        ("white", "white_silkscreen", True),
        ("gold", "gold_exposed_copper", True),
        ("red_purple", "purple_top_art", True),
        ("black_purple", "dark_purple_negative", False),
    ]
    out: list[dict] = []
    for key, name, has_svg in entries:
        png = _png(art / f"{name}.png")
        svg = _svg(art / f"{name}.svg") if has_svg else None
        out.append(
            {
                "key": key,
                "name": name,
                "png": png,
                "svg": svg,
                "stats": {"pixels": 1000, "coverage": 0.25, "fragments": 3},
            }
        )
    return out


def _build(config: Config, layers: list[dict], tmp_path: Path, **overrides) -> dict:
    image = _png(tmp_path / "approved.png")
    kwargs = dict(
        config=config,
        image=image,
        image_sha256=sha256_file(image),
        layers=layers,
        validation={
            "alignment": True,
            "dimensions": True,
            "geometry": True,
            "manufacturing_rules": True,
            "issues": [],
        },
        visual_stats={},
    )
    kwargs.update(overrides)
    return build_manifest(**kwargs)


# --------------------------------------------------------------------------
# 构建 / 往返
# --------------------------------------------------------------------------


def test_build_write_read_validate_roundtrip(tmp_path: Path) -> None:
    config = Config()
    manifest = _build(config, _layers(tmp_path), tmp_path)

    dest = tmp_path / "layers" / "layer_manifest.json"
    written = write_manifest(manifest, dest)
    assert written == dest and dest.exists()

    loaded = read_manifest(dest)
    assert loaded == manifest
    assert validate_manifest(loaded) == []

    text = dest.read_text(encoding="utf-8")
    assert text.endswith("\n")
    json.loads(text)  # 合法 JSON


def test_top_level_fields_exactly_match_schema(tmp_path: Path) -> None:
    manifest = _build(Config(), _layers(tmp_path), tmp_path)
    assert set(manifest) == {
        "version",
        "generated_at",
        "board",
        "canvas",
        "palette",
        "source",
        "layers",
        "validation",
    }
    assert "manufacturing_layers" not in manifest, (
        "schema 顶层 additionalProperties:false，不允许自定义制造层块"
    )
    assert manifest["version"] == MANIFEST_VERSION


def test_board_and_canvas_values(tmp_path: Path) -> None:
    config = Config()
    manifest = _build(config, _layers(tmp_path), tmp_path)
    assert manifest["board"] == {
        "width_mm": 54.0,
        "height_mm": 86.0,
        "dpi": 300,
        "units": "mil",
    }
    assert manifest["canvas"] == {"width_px": 638, "height_px": 1016, "origin": "top_left"}
    assert manifest["palette"] == config.palette.as_dict()


def test_generated_at_is_iso8601_utc(tmp_path: Path) -> None:
    manifest = _build(Config(), _layers(tmp_path), tmp_path)
    assert re.match(
        r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", manifest["generated_at"]
    )


def test_source_sha256_and_image(tmp_path: Path) -> None:
    config = Config()
    image = _png(tmp_path / "src.png")
    manifest = _build(
        config, _layers(tmp_path), tmp_path, image=image, image_sha256=sha256_file(image)
    )
    assert manifest["source"]["sha256"] == sha256_file(image)
    assert manifest["source"]["image"] == str(image)


# --------------------------------------------------------------------------
# 图层语义
# --------------------------------------------------------------------------


def test_layers_use_layer_specs_semantics(tmp_path: Path) -> None:
    manifest = _build(Config(), _layers(tmp_path), tmp_path)
    by_name = {layer["name"]: layer for layer in manifest["layers"]}

    assert set(by_name) == {
        "white_silkscreen",
        "gold_exposed_copper",
        "purple_top_art",
        "dark_purple_negative",
    }
    assert by_name["white_silkscreen"]["type"] == "silkscreen"
    assert by_name["white_silkscreen"]["color"] == "#F5F3ED"
    assert by_name["gold_exposed_copper"]["type"] == "copper"
    assert by_name["purple_top_art"]["type"] == "copper"
    assert by_name["dark_purple_negative"]["type"] == "negative_space"

    # 视觉层 → 制造层的合并关系必须能从 eda.target + eda.notes 读出来
    white_eda = by_name["white_silkscreen"]["eda"]
    assert white_eda["target"] == "TOP_SILKSCREEN"
    assert white_eda["action"] == "pcb.silk.import_svg"
    assert "top_silkscreen" in white_eda["notes"]

    gold_eda = by_name["gold_exposed_copper"]["eda"]
    purple_eda = by_name["purple_top_art"]["eda"]
    assert gold_eda["target"] == purple_eda["target"] == "TOP_COPPER"
    assert "top_copper" in gold_eda["notes"]
    assert "top_copper" in purple_eda["notes"]


def test_negative_space_is_never_supported(tmp_path: Path) -> None:
    manifest = _build(Config(), _layers(tmp_path), tmp_path)
    negative = [layer for layer in manifest["layers"] if layer["type"] == "negative_space"]
    assert len(negative) == 1
    layer = negative[0]
    assert layer["name"] == "dark_purple_negative"
    assert layer["svg"] is None
    assert layer["eda"]["supported"] is False
    assert layer["eda"]["action"] is None
    assert layer["eda"]["target"] is None
    assert "svg" not in layer["sha256"]
    assert "布尔" in layer["eda"]["notes"]


def test_sha256_recorded_from_real_files(tmp_path: Path) -> None:
    layers = _layers(tmp_path)
    manifest = _build(Config(), layers, tmp_path)
    for entry, layer in zip(layers, manifest["layers"]):
        assert layer["sha256"]["png"] == sha256_file(entry["png"])
        assert _SHA_RE.match(layer["sha256"]["png"])
        if entry["svg"] is not None:
            assert layer["sha256"]["svg"] == sha256_file(entry["svg"])
        assert layer["png"] == Path(entry["png"]).name
        assert layer["svg"] == (Path(entry["svg"]).name if entry["svg"] else None)


def test_build_manifest_accepts_pipeline_config_shim(tmp_path: Path) -> None:
    """pipeline 传的是只暴露 board(mm/height/dpi/units) + palette.as_dict 的 shim。

    build_manifest 不能依赖 ``config.board.width_px``（shim 没有这个 property），
    必须自己从 mm + dpi 推画布像素。
    """

    real = Config()

    class _Board:
        width_mm = real.board.width_mm
        height_mm = real.board.height_mm
        dpi = real.board.dpi
        units = "mil"

    class _Palette:
        @staticmethod
        def as_dict() -> dict[str, str]:
            return real.palette.as_dict()

    class _Shim:
        board = _Board()
        palette = _Palette()

    manifest = _build(_Shim(), _layers(tmp_path), tmp_path)  # type: ignore[arg-type]
    assert manifest["canvas"] == {"width_px": 638, "height_px": 1016, "origin": "top_left"}
    assert validate_manifest(manifest) == []


def test_build_manifest_resolves_file_names_in_project_layout(tmp_path: Path) -> None:
    """pipeline 只传 ``png.name``，文件在 ``<project>/layers/``，源图在 ``<project>/final/``。"""

    project = tmp_path / "projects" / "demo"
    final = project / "final"
    layers_dir = project / "layers"
    final.mkdir(parents=True)
    layers_dir.mkdir(parents=True)
    image = _png(final / "approved.png")

    entries: list[dict] = []
    for key, name in (
        ("white", "white_silkscreen"),
        ("gold", "gold_exposed_copper"),
        ("red_purple", "purple_top_art"),
        ("black_purple", "dark_purple_negative"),
    ):
        _png(layers_dir / f"{name}.png")
        svg = None
        if name != "dark_purple_negative":
            svg = _svg(layers_dir / f"{name}.svg")
        entries.append({"key": key, "png": f"{name}.png", "svg": svg.name if svg else None})

    manifest = _build(Config(), entries, tmp_path, image=image)
    for layer, name in zip(
        manifest["layers"],
        ("white_silkscreen", "gold_exposed_copper", "purple_top_art", "dark_purple_negative"),
    ):
        assert layer["png"] == f"{name}.png"
        assert layer["sha256"]["png"] == sha256_file(layers_dir / f"{name}.png")


def test_visual_stats_merged_into_layer_stats(tmp_path: Path) -> None:
    manifest = _build(
        Config(),
        _layers(tmp_path),
        tmp_path,
        visual_stats={"white": {"contours": 12, "vertices": 40, "min_feature_mm": 0.4}},
    )
    white = manifest["layers"][0]
    assert white["stats"]["contours"] == 12
    assert white["stats"]["vertices"] == 40
    assert white["stats"]["min_feature_mm"] == 0.4
    # entry 里原有的 stats 不能被覆盖掉
    assert white["stats"]["pixels"] == 1000


def test_validation_issue_objects_become_strings(tmp_path: Path) -> None:
    manifest = _build(
        Config(),
        _layers(tmp_path),
        tmp_path,
        validation={
            "alignment": False,
            "dimensions": True,
            "geometry": False,
            "manufacturing_rules": False,
            "issues": [Issue("error", "min_feature", "white", "太细", value=0.1, limit=0.25)],
        },
    )
    assert manifest["validation"]["alignment"] is False
    assert manifest["validation"]["geometry"] is False
    issues = manifest["validation"]["issues"]
    assert len(issues) == 1 and isinstance(issues[0], str) and "min_feature" in issues[0]


# --------------------------------------------------------------------------
# 构建期错误
# --------------------------------------------------------------------------


def test_build_rejects_missing_png_without_hash(tmp_path: Path) -> None:
    layers = _layers(tmp_path)
    layers[0]["png"] = tmp_path / "nope.png"
    with pytest.raises(ManifestError, match="不存在"):
        _build(Config(), layers, tmp_path)


def test_build_accepts_provided_sha256(tmp_path: Path) -> None:
    layers = _layers(tmp_path)
    fake = "a" * 64
    layers[0]["png"] = tmp_path / "nope.png"
    layers[0]["sha256"] = {"png": fake}
    manifest = _build(Config(), layers, tmp_path)
    assert manifest["layers"][0]["sha256"]["png"] == fake


def test_build_rejects_bad_image_sha(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="image_sha256"):
        _build(Config(), _layers(tmp_path), tmp_path, image_sha256="abc")


def test_build_rejects_empty_layers(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="layers"):
        _build(Config(), [], tmp_path)


def test_build_rejects_unknown_layer_type(tmp_path: Path) -> None:
    layers = _layers(tmp_path)
    layers[0]["type"] = "soldermask"
    with pytest.raises(ManifestError, match="type"):
        _build(Config(), layers, tmp_path)


# --------------------------------------------------------------------------
# 手写 schema 校验
# --------------------------------------------------------------------------


def _valid(tmp_path: Path) -> dict:
    return _build(Config(), _layers(tmp_path), tmp_path)


def test_validate_manifest_missing_top_fields(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    del manifest["version"]
    problems = validate_manifest(manifest)
    assert any("version" in p for p in problems)


def test_validate_manifest_missing_board(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    del manifest["board"]
    assert any("board" in p for p in validate_manifest(manifest))


def test_validate_manifest_layer_missing_eda(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    del manifest["layers"][0]["eda"]
    problems = validate_manifest(manifest)
    assert any("eda" in p for p in problems)


def test_validate_manifest_layer_missing_svg_field(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    del manifest["layers"][0]["svg"]
    assert any("svg" in p for p in validate_manifest(manifest))


def test_validate_manifest_bad_color(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    manifest["palette"]["white"] = "white"
    assert any("palette.white" in p for p in validate_manifest(manifest))

    manifest2 = _valid(tmp_path)
    manifest2["layers"][0]["color"] = "#12345"
    assert any("color" in p for p in validate_manifest(manifest2))


def test_validate_manifest_bad_sha256_length(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    manifest["layers"][0]["sha256"]["png"] = "deadbeef"
    assert any("sha256" in p for p in validate_manifest(manifest))

    manifest2 = _valid(tmp_path)
    manifest2["source"]["sha256"] = "not-a-hash"
    assert any("source.sha256" in p for p in validate_manifest(manifest2))


def test_validate_manifest_negative_supported_true_is_rejected(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    negative = next(layer for layer in manifest["layers"] if layer["type"] == "negative_space")
    negative["eda"]["supported"] = True
    problems = validate_manifest(manifest)
    assert any("negative_space" in p and "supported" in p for p in problems)


def test_validate_manifest_rejects_extra_top_level_key(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    manifest["manufacturing_layers"] = [{"target": "TOP_COPPER"}]
    problems = validate_manifest(manifest)
    assert any("manufacturing_layers" in p for p in problems)


def test_validate_manifest_rejects_extra_layer_key(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    manifest["layers"][0]["merged_into"] = "top_copper"
    assert any("merged_into" in p for p in validate_manifest(manifest))


def test_validate_manifest_type_errors(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    manifest["board"]["dpi"] = "300"
    manifest["canvas"]["width_px"] = 0
    manifest["layers"][0]["name"] = ""
    manifest["validation"]["alignment"] = "yes"
    problems = validate_manifest(manifest)
    assert any("board.dpi" in p for p in problems)
    assert any("width_px" in p for p in problems)
    assert any("name" in p for p in problems)
    assert any("validation.alignment" in p for p in problems)


def test_validate_manifest_empty_layers(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    manifest["layers"] = []
    assert any("layers" in p for p in validate_manifest(manifest))


def test_validate_manifest_empty_palette(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    manifest["palette"] = {}
    assert any("palette" in p for p in validate_manifest(manifest))


# --------------------------------------------------------------------------
# 写盘 / 读回
# --------------------------------------------------------------------------


def test_write_manifest_rejects_invalid(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    del manifest["canvas"]
    with pytest.raises(ManifestError, match="拒绝写出"):
        write_manifest(manifest, tmp_path / "out" / "layer_manifest.json")


def test_write_manifest_creates_parent_dir(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    dest = tmp_path / "deep" / "nested" / "layer_manifest.json"
    write_manifest(manifest, dest)
    assert dest.exists()


def test_read_manifest_bad_json(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ManifestError, match="JSON"):
        read_manifest(path)


def test_read_manifest_not_object(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ManifestError, match="对象"):
        read_manifest(path)


def test_read_manifest_missing(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="不存在"):
        read_manifest(tmp_path / "nope.json")


# --------------------------------------------------------------------------
# manifest_sha256
# --------------------------------------------------------------------------


def test_manifest_sha256_stable_and_sensitive(tmp_path: Path) -> None:
    manifest = _valid(tmp_path)
    first = manifest_sha256(manifest)
    assert _SHA_RE.match(first)
    assert manifest_sha256(copy.deepcopy(manifest)) == first

    changed = copy.deepcopy(manifest)
    changed["palette"]["gold"] = "#000000"
    assert manifest_sha256(changed) != first


def test_manifest_sha256_rejects_non_dict() -> None:
    with pytest.raises(ManifestError):
        manifest_sha256([])  # type: ignore[arg-type]
