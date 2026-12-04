"""``pcb_art.mask_processor`` 的测试。

覆盖重点（对应任务书）：
* 空蒙版 / 全 True / 单像素的健壮性；
* ``min_feature_mm`` 对已知宽度矩形条的估计（0.5mm 条，误差 < 30%）与离散化偏差；
* ``kind`` 不同导致清理结果不同（丝印保笔画、铜清小岛、负空间只做轻微闭运算）；
* 全部毫米↔像素换算走 ``px_per_mm``（测试里用 300dpi = 11.811 px/mm）。
"""

from __future__ import annotations

import numpy as np
import pytest

from pcb_art.errors import PipelineError
from pcb_art.mask_processor import (
    KIND_PROFILES,
    MaskStats,
    clean_mask,
    ellipse_kernel,
    islands,
    mask_stats,
    mm_to_kernel_px,
    remove_border_touching,
)

#: 300dpi 下的像素/毫米（板子 54x86mm -> 638x1016px 用的就是这个比例）。
P = 300.0 / 25.4

#: 与 config.yaml 的 validation 段一致的名义参数。
NOMINAL = dict(min_island_mm2=0.50, opening_mm=0.25, closing_mm=0.25)


def clean(mask: np.ndarray, kind: str, **overrides) -> np.ndarray:
    params = dict(NOMINAL)
    params.update(overrides)
    return clean_mask(mask, kind=kind, px_per_mm=P, **params)


def strip_mask(width_px: int, *, height: int = 120, length: int = 160) -> np.ndarray:
    """一条水平矩形条，宽 ``width_px`` 像素、长 ``length`` 像素。"""
    mask = np.zeros((height, length + 40), bool)
    top = height // 2 - width_px // 2
    mask[top : top + width_px, 20 : 20 + length] = True
    return mask


# --------------------------------------------------------------------------- #
# 1. 空 / 全 True / 单像素
# --------------------------------------------------------------------------- #


def test_empty_mask_is_safe_for_every_kind() -> None:
    empty = np.zeros((64, 48), bool)
    for kind in ("silkscreen", "copper", "negative"):
        out = clean(empty, kind)
        assert out.dtype == np.bool_
        assert out.shape == empty.shape
        assert not out.any()

    stats = mask_stats(empty, P)
    assert isinstance(stats, MaskStats)
    assert stats.pixels == 0
    assert stats.coverage == 0.0
    assert stats.fragments == 0
    assert stats.largest_fragment == 0
    assert stats.min_feature_mm == 0.0
    assert stats.touches_border is False
    assert stats.width_px == 48
    assert stats.height_px == 64


def test_zero_sized_mask_does_not_crash() -> None:
    zero = np.zeros((0, 0), bool)
    out = clean_mask(zero, kind="copper", px_per_mm=P, **NOMINAL)
    assert out.shape == (0, 0)
    assert out.dtype == np.bool_

    stats = mask_stats(zero, P)
    assert stats.pixels == 0
    assert stats.fragments == 0
    assert stats.width_px == 0 and stats.height_px == 0
    assert islands(zero) == []
    new_mask, removed = remove_border_touching(zero, px_per_mm=P)
    assert new_mask.shape == (0, 0)
    assert removed == 0


def test_all_true_mask() -> None:
    full = np.ones((150, 200), bool)
    for kind in ("silkscreen", "copper", "negative"):
        assert clean(full, kind).all()

    stats = mask_stats(full, P)
    assert stats.pixels == 150 * 200
    assert stats.coverage == pytest.approx(1.0)
    assert stats.fragments == 1
    assert stats.largest_fragment == 150 * 200
    assert stats.touches_border is True
    # 整幅画布的内切半径来自较短边：150/2 = 75px
    assert stats.min_feature_mm == pytest.approx((2 * 75 - 1) / P, rel=0.02)


def test_single_pixel_mask() -> None:
    single = np.zeros((20, 20), bool)
    single[10, 10] = True

    stats = mask_stats(single, P)
    assert stats.pixels == 1
    assert stats.fragments == 1
    assert stats.largest_fragment == 1
    # 单像素：DT = 1 -> 2*1-1 = 1px
    assert stats.min_feature_mm == pytest.approx(1.0 / P)
    assert stats.touches_border is False

    # 铜层按名义 0.5mm² 清孤岛 -> 单像素必须被删掉；负空间不动它
    assert not clean(single, "copper").any()
    assert clean(single, "negative")[10, 10]
    assert clean(single, "silkscreen", min_island_mm2=0.0)[10, 10]

    assert len(islands(single)) == 1
    assert np.array_equal(islands(single)[0], single)


# --------------------------------------------------------------------------- #
# 2. min_feature_mm
# --------------------------------------------------------------------------- #


def test_min_feature_estimates_half_millimetre_strip() -> None:
    """0.5mm 宽的矩形条：误差必须 < 30%。"""
    width_px = int(round(0.5 * P))  # 300dpi 下 0.5mm ≈ 6px
    mask = strip_mask(width_px)
    stats = mask_stats(mask, P)
    assert stats.fragments == 1
    relative_error = abs(stats.min_feature_mm - 0.5) / 0.5
    assert relative_error < 0.30, f"估计 {stats.min_feature_mm:.3f}mm 偏差 {relative_error:.1%}"


def test_min_feature_is_exact_for_odd_width_strip() -> None:
    """px_per_mm = 10 时 5px = 0.5mm，估算必须精确。"""
    mask = strip_mask(5, height=40, length=60)
    stats = mask_stats(mask, 10.0)
    assert stats.min_feature_mm == pytest.approx(0.5)


@pytest.mark.parametrize("width_px", [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
def test_min_feature_discretisation_bias_within_one_pixel(width_px: int) -> None:
    """2*max(DT)-1 的离散化偏差不超过 1px（奇数宽度精确，偶数宽度少算 1px）。"""
    mask = strip_mask(width_px)
    estimate_px = mask_stats(mask, P).min_feature_mm * P
    assert abs(estimate_px - width_px) <= 1.0


def test_min_feature_takes_thinnest_component() -> None:
    mask = np.zeros((120, 160), bool)
    mask[10:50, 10:80] = True  # 40px 厚的大块
    mask[60:62, 10:150] = True  # 2px 细线：最小值应当来自它
    stats = mask_stats(mask, P)
    assert stats.fragments == 2
    assert stats.largest_fragment == 40 * 70
    assert stats.min_feature_mm * P == pytest.approx(1.0, abs=1.0)


# --------------------------------------------------------------------------- #
# 3. kind 差异
# --------------------------------------------------------------------------- #


def _detail_mask() -> np.ndarray:
    """大块 + 2px 细笔画 + 5x5 小块 + 1px 细线。"""
    mask = np.zeros((120, 160), bool)
    mask[20:40, 20:140] = True
    mask[60:62, 20:140] = True  # 文字笔画
    mask[80:85, 20:25] = True  # 25px 小岛
    mask[100:101, 10:150] = True  # 1px 细线
    return mask


def test_kind_changes_clean_result() -> None:
    mask = _detail_mask()
    silk = clean(mask, "silkscreen")
    copper = clean(mask, "copper")
    negative = clean(mask, "negative")

    # 丝印保 2px 笔画（opening 半径只有名义值的一半，2.95px -> 1px，跳过开运算）
    assert silk[60:62, 20:140].all()
    # 铜层按名义 opening 做开运算，2px 笔画被清掉
    assert not copper[60:62, 20:140].any()
    # 负空间完全不动几何（只可能有轻微 closing），细线/笔画/小岛都还在
    assert negative[60:62, 20:140].all()
    assert negative[80:85, 20:25].all()
    assert negative[100:101, 10:150].all()

    assert not np.array_equal(silk, copper)
    assert not np.array_equal(silk, negative)
    assert not np.array_equal(copper, negative)

    # 小岛：铜严格按 0.5mm²（≈69.7px²）清掉 25px 的小块
    assert not copper[80:85, 20:25].any()
    # 丝印按 0.75×（≈52px²）也清掉 25px
    assert not silk[80:85, 20:25].any()

    stats = {kind: mask_stats(out, P) for kind, out in
             (("silk", silk), ("copper", copper), ("negative", negative))}
    assert stats["copper"].pixels < stats["silk"].pixels


def test_negative_kind_is_identity_when_ops_are_subpixel() -> None:
    """0.25mm 名义参数在 300dpi 下折算后 opening 关闭、closing 关闭：负空间原样返回。"""
    mask = _detail_mask()
    out = clean(mask, "negative")
    assert np.array_equal(out, mask)
    assert KIND_PROFILES["negative"]["opening_scale"] == 0.0
    assert KIND_PROFILES["negative"]["island_scale"] == 0.0


def test_closing_differs_by_kind() -> None:
    """一条 1px 缺口的横条：丝印 closing 3px 能补上，铜 closing 1px 补不上。"""
    mask = np.zeros((40, 120), bool)
    mask[10:20, :] = True
    mask[10:20, 60] = False

    silk = clean(mask, "silkscreen", opening_mm=0.0)
    copper = clean(mask, "copper", opening_mm=0.0)
    assert silk[15, 60]
    assert not copper[15, 60]
    assert silk.sum() > copper.sum()


def test_opening_and_closing_disabled_by_zero() -> None:
    mask = _detail_mask()
    out = clean(mask, "copper", opening_mm=0.0, closing_mm=0.0, min_island_mm2=0.0)
    assert np.array_equal(out, mask)


def test_island_filter_units_follow_px_per_mm() -> None:
    """同样的 mm²，在更高分辨率下换算出更大的像素阈值。"""
    mask = np.zeros((200, 200), bool)
    mask[20:30, 20:30] = True  # 100px²
    # 分辨率 10px/mm：0.5mm² = 50px² -> 100px 的块保留
    assert clean_mask(
        mask, kind="copper", px_per_mm=10.0, min_island_mm2=0.5, opening_mm=0.0, closing_mm=0.0
    )[25, 25]
    # 分辨率 20px/mm：0.5mm² = 200px² -> 同一个块被删
    assert not clean_mask(
        mask, kind="copper", px_per_mm=20.0, min_island_mm2=0.5, opening_mm=0.0, closing_mm=0.0
    )[25, 25]


# --------------------------------------------------------------------------- #
# 4. 触边与删除
# --------------------------------------------------------------------------- #


def test_touches_border() -> None:
    inner = np.zeros((40, 40), bool)
    inner[10:20, 10:20] = True
    assert mask_stats(inner, P).touches_border is False

    for slice_ in (
        np.s_[:, 0],  # 左
        np.s_[:, -1],  # 右
        np.s_[0, :],  # 上
        np.s_[-1, :],  # 下
    ):
        touching = inner.copy()
        touching[slice_] = True
        assert mask_stats(touching, P).touches_border is True


def test_remove_border_touching_removes_and_counts() -> None:
    mask = np.zeros((60, 80), bool)
    mask[0:5, 0:10] = True  # 贴左上角
    mask[30:40, 40:50] = True  # 内部
    cleaned, removed = remove_border_touching(mask, px_per_mm=P)
    assert removed == 1
    assert not cleaned[0:5, 0:10].any()
    assert cleaned[30:40, 40:50].all()
    assert cleaned.sum() == 100


def test_remove_border_touching_respects_min_area() -> None:
    mask = np.zeros((60, 80), bool)
    mask[0:2, 0:2] = True  # 4px 小贴边块（0.03mm²）
    mask[0:20, 40:80] = True  # 大贴边块（800px ≈ 5.7mm²）

    # 只删小于 1mm² 的贴边块
    cleaned, removed = remove_border_touching(mask, px_per_mm=P, min_area_mm2=1.0)
    assert removed == 1
    assert not cleaned[0:2, 0:2].any()
    assert cleaned[0:20, 40:80].all()

    # 默认 0 = 不限面积，两块都删
    _, removed_all = remove_border_touching(mask, px_per_mm=P)
    assert removed_all == 2


def test_remove_border_touching_on_clean_mask_is_noop() -> None:
    mask = np.zeros((40, 40), bool)
    mask[10:20, 10:20] = True
    cleaned, removed = remove_border_touching(mask, px_per_mm=P)
    assert removed == 0
    assert np.array_equal(cleaned, mask)


# --------------------------------------------------------------------------- #
# 5. islands
# --------------------------------------------------------------------------- #


def test_islands_sorted_by_area_descending() -> None:
    mask = np.zeros((80, 100), bool)
    mask[5:15, 5:15] = True  # 100
    mask[30:35, 30:35] = True  # 25
    mask[60:63, 60:63] = True  # 9
    mask[70:71, 90:91] = True  # 1

    blocks = islands(mask)
    assert len(blocks) == 4
    areas = [int(block.sum()) for block in blocks]
    assert areas == sorted(areas, reverse=True)
    assert areas == [100, 25, 9, 1]
    for block in blocks:
        assert block.dtype == np.bool_
        assert block.shape == mask.shape
    # 各块互不相交，且并集等于原蒙版
    assert sum(areas) == int(mask.sum())
    union = np.zeros_like(mask)
    for block in blocks:
        union |= block
    assert np.array_equal(union, mask)


def test_islands_empty_and_single() -> None:
    assert islands(np.zeros((10, 10), bool)) == []
    one = np.zeros((10, 10), bool)
    one[3:6, 3:6] = True
    blocks = islands(one)
    assert len(blocks) == 1
    assert np.array_equal(blocks[0], one)


# --------------------------------------------------------------------------- #
# 6. 输入规范化与参数校验
# --------------------------------------------------------------------------- #


def test_uint8_255_is_foreground_not_background() -> None:
    """uint8 的 255 必须当成前景（用 astype(bool) 之外的口径才能不踩坑）。"""
    raw = np.zeros((30, 30), np.uint8)
    raw[10:20, 10:20] = 255
    expected = raw != 0
    out = clean(raw, "negative")
    assert out.dtype == np.bool_
    assert np.array_equal(out, expected)
    assert mask_stats(raw, P).pixels == 100


def test_float_mask_is_accepted() -> None:
    raw = np.zeros((20, 20), np.float32)
    raw[5:15, 5:15] = 1.0
    assert mask_stats(raw, P).pixels == 100
    assert clean(raw, "negative")[5:15, 5:15].all()


def test_1d_mask_raises() -> None:
    with pytest.raises(PipelineError, match=r"\(H,W\)"):
        clean_mask(np.zeros(10, bool), kind="copper", px_per_mm=P, **NOMINAL)
    with pytest.raises(PipelineError, match=r"\(H,W\)"):
        mask_stats(np.zeros((2, 2, 2), bool), P)


def test_unknown_kind_raises() -> None:
    with pytest.raises(PipelineError, match="未知的蒙版类型"):
        clean_mask(np.ones((4, 4), bool), kind="soldermask", px_per_mm=P, **NOMINAL)


def test_negative_space_alias_is_accepted() -> None:
    mask = _detail_mask()
    assert np.array_equal(clean(mask, "negative_space"), clean(mask, "negative"))


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf")])
def test_bad_px_per_mm_raises(bad: float) -> None:
    mask = np.ones((4, 4), bool)
    with pytest.raises(PipelineError, match="px_per_mm"):
        clean_mask(mask, kind="copper", px_per_mm=bad, **NOMINAL)
    with pytest.raises(PipelineError, match="px_per_mm"):
        mask_stats(mask, bad)


def test_negative_millimetres_raise() -> None:
    mask = np.ones((8, 8), bool)
    with pytest.raises(PipelineError, match="opening_mm"):
        clean_mask(
            mask, kind="copper", px_per_mm=P,
            min_island_mm2=0.5, opening_mm=-0.1, closing_mm=0.25,
        )
    with pytest.raises(PipelineError, match="min_island_mm2"):
        clean_mask(
            mask, kind="copper", px_per_mm=P,
            min_island_mm2=-1.0, opening_mm=0.25, closing_mm=0.25,
        )


def test_mm_to_kernel_px_rounding() -> None:
    assert mm_to_kernel_px(0.0, P) == 1  # 0 宽度 -> 不做运算
    assert mm_to_kernel_px(0.05, P) == 1  # 0.59px -> 1
    assert mm_to_kernel_px(0.25, P) == 3  # 2.95px -> 3
    assert mm_to_kernel_px(0.5, P) == 7  # 5.9px -> 7（向上取奇）
    assert mm_to_kernel_px(0.5, 10.0) == 5  # 5px -> 5
    kernel = ellipse_kernel(4)
    assert kernel.shape == (5, 5)  # 偶数直径向上取奇
    assert kernel.dtype == np.uint8


def test_coverage_and_largest_fragment() -> None:
    mask = np.zeros((50, 100), bool)
    mask[10:20, 10:30] = True  # 200
    mask[30:35, 50:70] = True  # 100
    stats = mask_stats(mask, P)
    assert stats.pixels == 300
    assert stats.coverage == pytest.approx(300 / 5000)
    assert stats.fragments == 2
    assert stats.largest_fragment == 200
    assert stats.width_px == 100 and stats.height_px == 50


def test_clean_mask_output_is_contiguous_bool() -> None:
    out = clean(_detail_mask(), "silkscreen")
    assert out.dtype == np.bool_
    assert out.flags["C_CONTIGUOUS"]


def test_require_non_empty_raises_only_for_empty() -> None:
    from pcb_art.errors import EmptyMaskError
    from pcb_art.mask_processor import require_non_empty

    # 非空：返回规范化 bool
    raw = np.zeros((10, 10), np.uint8)
    raw[2:5, 2:5] = 255
    out = require_non_empty(raw, layer_name="white_silkscreen")
    assert out.dtype == np.bool_ and out.sum() == 9

    # 空：抛 EmptyMaskError（clean_mask / mask_stats 本身不抛）
    for empty in (np.zeros((10, 10), bool), np.zeros((0, 0), bool)):
        with pytest.raises(EmptyMaskError) as excinfo:
            require_non_empty(empty, layer_name="gold_exposed_copper")
        assert "gold_exposed_copper" in str(excinfo.value)
    assert clean(np.zeros((8, 8), bool), "silkscreen").sum() == 0
