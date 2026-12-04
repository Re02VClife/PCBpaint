"""``pcb_art.color_quantize`` 的测试。

覆盖重点（对应任务书）：
* 精确 4 色图 -> 每类像素数完全正确、无 -1；
* 噪声/抗锯齿 -> ``ambiguous_pixels > 0``，边界多数票后碎片数显著下降；
* Lab 与 RGB 距离在同一构造用例上给出**不同**结论（证明真的用了 Lab）；
* 确定性、参数校验、RGBA 背景、尺寸策略（不裁剪）。

碎片数的口径：把标签图按类拆成二值图，逐类数 8 连通块，再把 ``-1`` 单独算一类
一起加总——``-1`` 的孤立斑点本身也是碎片，不数它等于把问题藏起来。
"""

from __future__ import annotations

import numpy as np
import cv2
import pytest
from PIL import Image

from pcb_art.color_quantize import (
    QuantizeResult,
    boundary_majority_fill,
    palette_to_lab,
    quantize_file,
    quantize_lab,
    render_quantized,
    srgb_to_lab,
)
from pcb_art.errors import PipelineError

#: 与 ``config.yaml`` 的 palette 完全一致（顺带验证 hex 解析路径）。
PALETTE = {
    "white": "#F5F3ED",
    "red_purple": "#A34A82",
    "black_purple": "#292333",
    "gold": "#D9A43B",
}
PALETTE_RGB = {
    "white": (245, 243, 237),
    "red_purple": (163, 74, 130),
    "black_purple": (41, 35, 51),
    "gold": (217, 164, 59),
}
#: 排序后的键名顺序 = ``QuantizeResult.index_to_name`` 的顺序。
ORDER = sorted(PALETTE)
PX_PER_MM_300DPI = 300.0 / 25.4


def fragments(labels: np.ndarray) -> int:
    """统计整张标签图的连通块总数（含 ``-1`` 类，8 连通）。"""

    def count(mask: np.ndarray) -> int:
        if not mask.any():
            return 0
        n, _ = cv2.connectedComponents(mask.astype(np.uint8), connectivity=8)
        return int(n - 1)

    return sum(count(labels == value) for value in range(-1, int(labels.max()) + 1))


def four_quadrants(height: int = 140, width: int = 180) -> np.ndarray:
    """左上 black_purple / 右上 gold / 左下 white / 右下 red_purple 的四象限图。"""
    img = np.zeros((height, width, 3), np.uint8)
    img[:, : width // 2] = PALETTE_RGB["white"]
    img[:, width // 2 :] = PALETTE_RGB["red_purple"]
    img[: height // 2, : width // 2] = PALETTE_RGB["black_purple"]
    img[: height // 2, width // 2 :] = PALETTE_RGB["gold"]
    return img


# --------------------------------------------------------------------------- #
# 1. 精确四色
# --------------------------------------------------------------------------- #


def test_exact_palette_counts_and_no_ambiguous() -> None:
    img = four_quadrants()
    result = quantize_lab(img, PALETTE)

    assert result.index_to_name == ["black_purple", "gold", "red_purple", "white"]
    assert result.ambiguous_pixels == 0
    assert int((result.labels == -1).sum()) == 0

    # 每个象限的像素数必须精确
    counts = {name: int((result.labels == index).sum()) for index, name in enumerate(result.index_to_name)}
    assert counts["black_purple"] == 70 * 90
    assert counts["gold"] == 70 * 90
    assert counts["white"] == 70 * 90
    assert counts["red_purple"] == 70 * 90
    assert sum(counts.values()) == img.shape[0] * img.shape[1]


def test_exact_palette_confidence_is_one_and_color_map_roundtrips() -> None:
    img = four_quadrants()
    result = quantize_lab(img, PALETTE)

    # 精确色 -> 距离 0 -> 贴近度 1、分离度 1
    assert np.allclose(result.confidence, 1.0, atol=1e-6)
    assert result.labels.dtype == np.int16
    assert result.confidence.dtype == np.float32
    assert result.color_map.dtype == np.uint8
    assert result.color_map.shape == img.shape
    assert np.array_equal(result.color_map, img)


# --------------------------------------------------------------------------- #
# 2. Lab 的正确性：与 RGB 距离给出不同结论
# --------------------------------------------------------------------------- #


def test_lab_uses_true_cielab_not_cv2_uint8_scale() -> None:
    """cv2 的 8 位 Lab 是缩放版（L*2.55、a/b+128），这里必须是真 CIELAB。"""
    lab = srgb_to_lab(np.array([[[255, 0, 0], [255, 255, 255], [0, 0, 0]]], np.uint8))
    assert np.allclose(lab[0, 0], (53.241, 80.094, 67.203), atol=0.05)  # sRGB 红
    assert np.allclose(lab[0, 1], (100.0, 0.0, 0.0), atol=0.05)  # 白
    assert np.allclose(lab[0, 2], (0.0, 0.0, 0.0), atol=0.05)  # 黑
    # 若误用 8 位分支，红会是 (136, 208, 195)，白会是 (255, 128, 128)
    assert not np.allclose(lab[0, 0], (136.0, 208.0, 195.0), atol=1.0)


def test_lab_and_rgb_distance_disagree_on_constructed_colour() -> None:
    """灰绿色 (175,181,170)：Lab 判给 white，RGB 欧氏判给 red_purple（且远超阈值）。

    Lab 距离 23.20 -> 明确归 white；RGB 距离 114.86（到 red_purple 比到 white
    的 114.6 还近一点点）-> 在同样的 max_distance=45 下会被判成 -1。两种距离给出
    完全不同的结论，这就是「必须用 Lab」的直接证据。
    """
    colour = (175, 181, 170)
    img = np.full((8, 8, 3), colour, np.uint8)

    result = quantize_lab(img, PALETTE)
    name = result.index_to_name[int(result.labels[0, 0])]
    assert name == "white"
    assert result.ambiguous_pixels == 0

    # 同一像素在 RGB 欧氏距离下的最近色与距离
    pixel = np.array(colour, np.float32)
    palette = np.array([PALETTE_RGB[k] for k in ORDER], np.float32)
    rgb_dists = np.linalg.norm(palette - pixel, axis=1)
    assert ORDER[int(rgb_dists.argmin())] == "red_purple"
    assert rgb_dists.min() > 45.0
    # 而 Lab 下的结论是 white，且远离阈值
    palette_lab = srgb_to_lab(palette.reshape(1, -1, 3)).reshape(-1, 3)
    pixel_lab = srgb_to_lab(np.array([[colour]], np.uint8)).reshape(3)
    lab_dists = np.linalg.norm(palette_lab - pixel_lab, axis=1)
    assert ORDER[int(lab_dists.argmin())] == "white"
    assert lab_dists.min() < 30.0


# --------------------------------------------------------------------------- #
# 3. 抗锯齿与阈值
# --------------------------------------------------------------------------- #


def _gold_black_gradient_band(height: int = 60, width: int = 90) -> np.ndarray:
    """gold <-> black_purple 的线性渐变（本调色板下 ΔE76 最远的色对）。"""
    img = np.zeros((height, width, 3), np.float32)
    lo = np.array(PALETTE_RGB["black_purple"], np.float32)
    hi = np.array(PALETTE_RGB["gold"], np.float32)
    ts = np.linspace(0.0, 1.0, width)[None, :, None]
    img[:] = lo * (1.0 - ts) + hi * ts
    return np.clip(np.round(img), 0, 255).astype(np.uint8)


def _gold_black_seam(height: int = 60, width: int = 60) -> np.ndarray:
    """左黑紫右金，中间一列是精确 50% 混合（ΔE76 = 44.18，最坏情况的抗锯齿像素）。"""
    img = np.zeros((height, width, 3), np.uint8)
    img[:, : width // 2] = PALETTE_RGB["black_purple"]
    img[:, width // 2 :] = PALETTE_RGB["gold"]
    blend = (np.array(PALETTE_RGB["black_purple"]) + np.array(PALETTE_RGB["gold"])) // 2
    img[:, width // 2 - 1] = blend
    return img


def test_antialias_blend_is_not_ambiguous_at_default_threshold() -> None:
    """默认 45 恰好覆盖「两色调色板色 50% 混合」的最坏情况（44.18）。"""
    img = _gold_black_gradient_band()
    result = quantize_lab(img, PALETTE)
    assert result.ambiguous_pixels == 0
    assert int((result.labels == -1).sum()) == 0
    # 渐变两端必须落在正确的色上
    assert result.index_to_name[int(result.labels[0, 0])] == "black_purple"
    assert result.index_to_name[int(result.labels[0, -1])] == "gold"
    # 中点两色打平 -> 置信度接近于 0（说明「勉强归类」被标出来了）
    assert result.confidence[0, img.shape[1] // 2] < 0.2


def test_tighter_threshold_makes_blend_ambiguous_then_vote_fills() -> None:
    """把阈值压到 40（< 44.18）：50% 混合的那一列变 -1，多数票能把它补回去。"""
    img = _gold_black_seam()
    loose = quantize_lab(img, PALETTE)
    raw = quantize_lab(img, PALETTE, max_distance=40.0, boundary_majority=False)
    voted = quantize_lab(img, PALETTE, max_distance=40.0, boundary_majority=True)

    height = img.shape[0]
    assert raw.ambiguous_pixels >= height  # 至少那一列（逐步取整，可能是两列）
    assert int((raw.labels == -1).sum()) == raw.ambiguous_pixels
    # 投票把整条缝补平，一个 -1 都不剩
    assert int((voted.labels == -1).sum()) == 0
    assert voted.ambiguous_pixels == raw.ambiguous_pixels  # 统计的是填充前的量
    # 补出来的像素只能取自两侧的邻居色；与宽松阈值下的分类几乎一致
    # （50% 混合点本身两色打平，宽松阈值下按索引取黑紫，投票平票也取黑紫，
    #  但取整后的混合值可能略偏，允许极少数像素不同）
    seam = img.shape[1] // 2 - 1
    allowed = {voted.index_to_name.index("black_purple"), voted.index_to_name.index("gold")}
    assert set(np.unique(voted.labels[:, seam]).tolist()) <= allowed
    assert float((voted.labels == loose.labels).mean()) > 0.95
    assert fragments(voted.labels) <= fragments(raw.labels)


def test_gradient_band_peak_confidence_drops_at_tie() -> None:
    """渐变中段两色打平：仍被归类，但置信度必须掉下去（把「勉强归类」标出来）。"""
    img = _gold_black_gradient_band()
    result = quantize_lab(img, PALETTE)
    mid = img.shape[1] // 2
    assert result.confidence[:, mid].mean() < 0.2
    assert result.confidence[:, 0].mean() > 0.9
    assert result.confidence[:, -1].mean() > 0.9


# --------------------------------------------------------------------------- #
# 4. 椒盐噪声：多数票显著减少碎片
# --------------------------------------------------------------------------- #


OFF_PALETTE = [(0, 255, 0), (0, 0, 255), (0, 255, 255), (255, 0, 255), (255, 0, 0)]


def _speckled(seed: int = 5, ratio: float = 0.03) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """四象限图 + 稀疏色板外斑点（模拟 AI 图的杂色/压缩噪点）。

    Returns:
        ``(clean, noisy, ys, xs)``，``ys/xs`` 是斑点坐标。
    """
    rng = np.random.default_rng(seed)
    clean = four_quadrants()
    noisy = clean.copy()
    height, width = clean.shape[:2]
    total = int(ratio * height * width)
    ys = rng.integers(2, height - 2, total)
    xs = rng.integers(2, width - 2, total)
    colours = np.array(OFF_PALETTE, np.uint8)[rng.integers(0, len(OFF_PALETTE), total)]
    noisy[ys, xs] = colours
    return clean, noisy, ys, xs


def test_specks_are_ambiguous_and_boundary_vote_collapses_fragments() -> None:
    clean, noisy, ys, xs = _speckled()

    raw = quantize_lab(noisy, PALETTE, boundary_majority=False)
    voted = quantize_lab(noisy, PALETTE, boundary_majority=True)
    reference = quantize_lab(clean, PALETTE)

    assert raw.ambiguous_pixels > 300
    assert int((raw.labels == -1).sum()) == raw.ambiguous_pixels
    frags_raw = fragments(raw.labels)
    frags_voted = fragments(voted.labels)
    assert frags_raw > 500
    # 碎片数显著下降（实测 674 -> 4，这里留足余量）
    assert frags_voted <= frags_raw * 0.1
    # 斑点全被周围色吸收，结果与「本来就是干净的图」完全一致
    assert int((voted.labels == -1).sum()) == 0
    assert np.array_equal(voted.labels, reference.labels)
    # 投票不制造假置信度：补出来的斑点最多 0.5；原样的精确色仍是 1.0
    assert float(voted.confidence[ys, xs].max()) <= 0.5000002
    assert float(voted.confidence.max()) > 0.99


def test_far_from_palette_region_stays_unclassified_without_neighbours() -> None:
    """整张图都是色板外颜色：没有可投票的邻居，-1 必须原样保留。"""
    img = np.full((32, 32, 3), (0, 200, 0), np.uint8)  # 饱和绿，离四个色都很远
    result = quantize_lab(img, PALETTE)
    assert result.ambiguous_pixels == 32 * 32
    assert int((result.labels == -1).sum()) == 32 * 32
    assert np.allclose(result.confidence, 0.0)


# --------------------------------------------------------------------------- #
# 5. 确定性与调色板处理
# --------------------------------------------------------------------------- #


def test_deterministic_and_palette_order_independent() -> None:
    _, noisy, _, _ = _speckled()
    first = quantize_lab(noisy, PALETTE)
    second = quantize_lab(noisy, PALETTE)
    assert np.array_equal(first.labels, second.labels)
    assert np.array_equal(first.confidence, second.confidence)
    assert np.array_equal(first.color_map, second.color_map)

    # 换一个 dict 顺序：索引含义不变（键名排序），标签与颜色完全一致
    shuffled = dict(reversed(list(PALETTE.items())))
    third = quantize_lab(noisy, shuffled)
    assert third.index_to_name == first.index_to_name
    assert np.array_equal(third.labels, first.labels)
    assert np.array_equal(third.color_map, first.color_map)


def test_hex_strings_equal_rgb_tuples() -> None:
    img = four_quadrants()
    from_hex = quantize_lab(img, PALETTE)
    from_rgb = quantize_lab(img, PALETTE_RGB)
    assert np.array_equal(from_hex.labels, from_rgb.labels)
    names, rgb, lab = palette_to_lab(PALETTE)
    assert names == ORDER
    assert rgb[ORDER.index("gold")].tolist() == [217, 164, 59]
    assert lab.shape == (4, 3)


def test_single_colour_palette_works() -> None:
    img = np.full((6, 6, 3), (245, 243, 237), np.uint8)
    result = quantize_lab(img, {"white": "#F5F3ED"})
    assert result.index_to_name == ["white"]
    assert np.all(result.labels == 0)
    assert np.allclose(result.confidence, 1.0)


# --------------------------------------------------------------------------- #
# 6. 渲染
# --------------------------------------------------------------------------- #


def test_render_quantized_paints_unclassified_with_background() -> None:
    img = np.zeros((8, 8, 3), np.uint8)
    img[:4] = PALETTE_RGB["white"]
    img[4:] = (0, 200, 0)  # 色板外
    result = quantize_lab(img, PALETTE, boundary_majority=False)
    assert result.ambiguous_pixels == 32

    rendered = render_quantized(result, background=(255, 0, 0))
    assert isinstance(rendered, Image.Image)
    assert rendered.mode == "RGB"
    assert rendered.size == (8, 8)
    array = np.asarray(rendered)
    assert np.all(array[:4] == np.array(PALETTE_RGB["white"], np.uint8))
    assert np.all(array[4:] == np.array([255, 0, 0], np.uint8))

    default = np.asarray(render_quantized(result))
    assert np.all(default[4:] == 255)


def test_render_quantized_rejects_mismatched_color_map() -> None:
    result = quantize_lab(four_quadrants(20, 20), PALETTE)
    broken = QuantizeResult(
        labels=result.labels,
        index_to_name=result.index_to_name,
        confidence=result.confidence,
        ambiguous_pixels=result.ambiguous_pixels,
        color_map=result.color_map[:-1],
    )
    with pytest.raises(PipelineError, match="不匹配"):
        render_quantized(broken)


# --------------------------------------------------------------------------- #
# 7. 参数校验
# --------------------------------------------------------------------------- #


def test_empty_palette_raises() -> None:
    with pytest.raises(PipelineError, match="调色板为空"):
        quantize_lab(np.zeros((4, 4, 3), np.uint8), {})


def test_bad_shape_raises() -> None:
    with pytest.raises(PipelineError, match=r"\(H,W,3\)"):
        quantize_lab(np.zeros((4, 4), np.uint8), PALETTE)
    with pytest.raises(PipelineError, match="为空"):
        quantize_lab(np.zeros((0, 4, 3), np.uint8), PALETTE)
    with pytest.raises(PipelineError, match="布尔"):
        quantize_lab(np.zeros((4, 4, 3), bool), PALETTE)


def test_bad_palette_entry_raises() -> None:
    with pytest.raises(PipelineError, match="RRGGBB"):
        quantize_lab(np.zeros((4, 4, 3), np.uint8), {"x": "#FFF"})
    with pytest.raises(PipelineError, match="0..255"):
        quantize_lab(np.zeros((4, 4, 3), np.uint8), {"x": (300, 0, 0)})


@pytest.mark.parametrize("value", [0.0, -1.0, float("nan"), float("inf")])
def test_bad_max_distance_raises(value: float) -> None:
    with pytest.raises(PipelineError, match="max_distance"):
        quantize_lab(np.zeros((4, 4, 3), np.uint8), PALETTE, max_distance=value)


def test_boundary_window_validation_and_even_rounding() -> None:
    img = four_quadrants(40, 40)
    with pytest.raises(PipelineError, match="boundary_window"):
        quantize_lab(img, PALETTE, boundary_window=0)
    # 偶数窗口向上取奇，不报错
    result = quantize_lab(img, PALETTE, boundary_window=4)
    assert result.labels.shape == (40, 40)
    assert np.array_equal(result.labels, quantize_lab(img, PALETTE, boundary_window=5).labels)


def test_boundary_majority_fill_standalone() -> None:
    labels = np.zeros((5, 5), np.int16)
    labels[2, 2] = -1
    filled, conf = boundary_majority_fill(labels, window=3)
    assert filled[2, 2] == 0
    assert 0.0 < conf[2, 2] <= 0.5
    # 全是 -1 时没人可投票，保持原样
    stuck, conf_stuck = boundary_majority_fill(np.full((3, 3), -1, np.int16), window=3)
    assert np.all(stuck == -1)
    assert np.all(conf_stuck == 0.0)


def test_nonfinite_float_input_is_sanitised() -> None:
    img = np.full((4, 4, 3), 0.5, np.float32)  # 0..1 量纲，视为中灰
    img[0, 0, 0] = np.nan
    result = quantize_lab(img, PALETTE)
    assert result.labels.shape == (4, 4)
    assert np.isfinite(result.confidence).all()


# --------------------------------------------------------------------------- #
# 8. quantize_file：RGBA 与尺寸策略
# --------------------------------------------------------------------------- #


def test_quantize_file_rgba_alpha_is_background(tmp_path) -> None:
    height, width = 40, 60
    data = np.zeros((height, width, 4), np.uint8)
    data[..., 3] = 255
    data[: height // 2, :, :3] = PALETTE_RGB["white"]
    data[height // 2 :, :, :3] = PALETTE_RGB["red_purple"]
    # 右下角 10x10 全透明
    data[-10:, -10:, 3] = 0
    data[-10:, -10:, :3] = (0, 200, 0)  # 透明区里的颜色不该参与匹配
    path = tmp_path / "rgba.png"
    Image.fromarray(data, mode="RGBA").save(path)

    result = quantize_file(path, PALETTE)
    assert result.labels.shape == (height, width)
    assert np.all(result.labels[-10:, -10:] == -1)
    # 背景不算「不确定」
    assert result.ambiguous_pixels == 0
    assert np.all(result.confidence[-10:, -10:] == 0.0)
    # 其余区域仍按颜色正确归类
    assert result.index_to_name[int(result.labels[0, 0])] == "white"
    assert result.index_to_name[int(result.labels[-1, 0])] == "red_purple"


def test_quantize_file_does_not_crop_or_resample(tmp_path) -> None:
    """尺寸策略：不裁剪、不缩放。板子比例校验是 pipeline 的事。"""
    data = np.zeros((50, 200, 3), np.uint8)  # 4:1，与 54x86mm 完全不符
    data[:25] = PALETTE_RGB["gold"]
    data[25:] = PALETTE_RGB["black_purple"]
    path = tmp_path / "wide.png"
    Image.fromarray(data, mode="RGB").save(path)

    result = quantize_file(path, PALETTE)
    assert result.labels.shape == (50, 200)
    assert result.color_map.shape == (50, 200, 3)
    assert result.ambiguous_pixels == 0


def test_quantize_file_missing_raises(tmp_path) -> None:
    with pytest.raises(PipelineError, match="不存在"):
        quantize_file(tmp_path / "nope.png", PALETTE)


def test_quantize_file_unknown_kwarg_raises(tmp_path) -> None:
    path = tmp_path / "plain.png"
    Image.fromarray(np.zeros((8, 8, 3), np.uint8), mode="RGB").save(path)
    with pytest.raises(PipelineError, match="未知参数"):
        quantize_file(path, PALETTE, zoom=2)


def test_result_is_dataclass_instance() -> None:
    result = quantize_lab(four_quadrants(20, 20), PALETTE)
    assert isinstance(result, QuantizeResult)
    assert result.labels.shape == (20, 20)
    assert len(result.index_to_name) == 4
