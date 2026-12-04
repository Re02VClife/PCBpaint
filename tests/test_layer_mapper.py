"""`pcb_art.layer_mapper` 的测试。

覆盖四件容易出事的地方：

1. **缩放**：布尔蒙版必须最近邻，任何插值都会在二值化后"凭空加边"；
2. **互斥**：white/gold/red_purple 三层两两 AND 必须为空；
3. **合并**：``top_copper == gold | red_purple``，且丝印与铜**不互相挖空**；
4. **一致性检查**：制造层被误改时必须报出来，不能静默放过。
"""

from __future__ import annotations

import numpy as np
import pytest

from pcb_art import layer_specs
from pcb_art.config import Config
from pcb_art.errors import PipelineError
from pcb_art.layer_mapper import (
    OVERLAP_PRIORITY,
    LayerMasks,
    build_layer_masks,
    check_consistency,
    enforce_negative_space,
    merge_manufacturing,
    resize_labels,
    resize_mask,
    resize_mask_u8,
)

#: 测试用合成标签图尺寸（竖版，与 54×86mm 板子比例接近）
SRC_HW = (900, 450)
#: 板型画布 638×1016 (高, 宽)
BOARD_HW = (1016, 638)
NAMES = ["white", "gold", "red_purple", "black_purple"]


# --------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------


def make_labels(h: int = SRC_HW[0], w: int = SRC_HW[1]) -> np.ndarray:
    """四等分的合成标签图：四条横带，每色一条（正好能数像素）。"""
    labels = np.zeros((h, w), dtype=np.int16)
    q = h // 4
    labels[q : 2 * q, :] = 1
    labels[2 * q : 3 * q, :] = 2
    labels[3 * q :, :] = 3
    return labels


def make_visual(h: int = 40, w: int = 40) -> dict[str, np.ndarray]:
    """四层互不重叠的视觉蒙版（小块，便于构造重叠）。"""
    white = np.zeros((h, w), dtype=bool)
    gold = np.zeros((h, w), dtype=bool)
    red = np.zeros((h, w), dtype=bool)
    black = np.ones((h, w), dtype=bool)
    white[2:10, 2:10] = True
    gold[12:20, 12:20] = True
    red[22:30, 22:30] = True
    black = ~(white | gold | red)
    return {"white": white, "gold": gold, "red_purple": red, "black_purple": black}


@pytest.fixture(scope="module")
def cfg() -> Config:
    return Config.load()


# --------------------------------------------------------------------------
# 1. 建蒙版：像素数与输入分类数一致
# --------------------------------------------------------------------------


def test_pixel_counts_match_input_classes(cfg: Config) -> None:
    labels = make_labels()
    masks = build_layer_masks(
        labels, NAMES, config=cfg, imagenet_px=SRC_HW, target_px=SRC_HW,
    )
    assert isinstance(masks, LayerMasks)
    assert set(masks.visual) == set(layer_specs.VISUAL_ORDER)
    for idx, name in enumerate(NAMES):
        expected = int(np.count_nonzero(labels == idx))
        assert int(masks.visual[name].sum()) == expected, name
    # 四层加起来必须是整张画布（四色量化是完整划分）
    total = sum(int(m.sum()) for m in masks.visual.values())
    assert total == labels.size
    assert set(masks.manufacturing) == set(layer_specs.MANUFACTURING_SPECS)


def test_manufacturing_layers_are_bool_and_same_shape(cfg: Config) -> None:
    masks = build_layer_masks(make_labels(), NAMES, config=cfg,
                              imagenet_px=SRC_HW, target_px=SRC_HW)
    for key, mask in {**masks.visual, **masks.manufacturing}.items():
        assert mask.dtype == np.bool_, key
        assert mask.shape == SRC_HW, key


def test_notes_describe_scaling(cfg: Config) -> None:
    masks = build_layer_masks(make_labels(), NAMES, config=cfg,
                              imagenet_px=SRC_HW, target_px=BOARD_HW)
    assert "scale" in masks.notes
    assert "最近邻" in masks.notes["scale"]
    assert "manufacturing" in masks.notes


def test_target_size_defaults_to_board(cfg: Config) -> None:
    """不给 target_px 时按板型画布建蒙版；画布像素数由 config 的 dpi 决定。"""
    expected = (cfg.board.height_px, cfg.board.width_px)
    masks = build_layer_masks(make_labels(), NAMES, config=cfg, imagenet_px=SRC_HW)
    for mask in masks.visual.values():
        assert mask.shape == expected


def test_target_px_accepts_both_orders(cfg: Config) -> None:
    """(高,宽) 与 (宽,高) 两种写法都要收，且结果必须是同一个朝向。

    消歧依赖板型画布尺寸（layer_mapper._as_hw 拿 config 的板子像素数做参照），
    所以这里必须用 cfg 的实际值，不能写死 300dpi 下的 638×1016——
    config.yaml 把 dpi 改到 500 之后写死的数字就对不上了。
    """
    labels = make_labels()
    h, w = cfg.board.height_px, cfg.board.width_px
    a = build_layer_masks(labels, NAMES, config=cfg, target_px=(h, w))
    b = build_layer_masks(labels, NAMES, config=cfg, target_px=(w, h))
    for key in layer_specs.VISUAL_ORDER:
        assert a.visual[key].shape == (h, w)
        assert b.visual[key].shape == (h, w)
        assert np.array_equal(a.visual[key], b.visual[key])


def test_unclassified_pixels_go_to_negative_space(cfg: Config) -> None:
    labels = make_labels()
    labels[:20, :20] = -1
    masks = build_layer_masks(labels, NAMES, config=cfg, target_px=SRC_HW)
    assert masks.visual["black_purple"][:20, :20].all()
    assert "unclassified" in masks.notes
    assert "负空间" in masks.notes["unclassified"]
    total = sum(int(m.sum()) for m in masks.visual.values())
    assert total == labels.size


def test_unknown_class_name_is_reported_and_absorbed(cfg: Config) -> None:
    labels = make_labels()
    labels[:10, :10] = 4
    masks = build_layer_masks(labels, NAMES + ["magenta"], config=cfg, target_px=SRC_HW)
    assert "unknown_classes" in masks.notes
    assert "magenta" in masks.notes["unknown_classes"]
    assert masks.visual["black_purple"][:10, :10].all()
    assert sum(int(m.sum()) for m in masks.visual.values()) == labels.size


def test_layer_name_accepts_product_name(cfg: Config) -> None:
    """index_to_name 允许直接给产物名（gold_exposed_copper），不只是调色板键。"""
    labels = make_labels()
    names = ["white_silkscreen", "gold_exposed_copper", "purple_top_art",
             "dark_purple_negative"]
    masks = build_layer_masks(labels, names, config=cfg, target_px=SRC_HW)
    for idx, key in enumerate(NAMES):
        assert int(masks.visual[key].sum()) == int(np.count_nonzero(labels == idx))


def test_missing_class_yields_empty_layer_with_note(cfg: Config) -> None:
    """某个颜色在标签里完全没出现 → 空蒙版 + 说明（不能崩）。"""
    labels = make_labels()
    labels[labels == 0] = 2  # 干掉 white
    masks = build_layer_masks(labels, NAMES, config=cfg, target_px=SRC_HW)
    assert not masks.visual["white"].any()
    assert "empty_layers" in masks.notes
    assert "white" in masks.notes["empty_layers"]
    assert check_consistency(masks.visual, masks.manufacturing) == []


@pytest.mark.parametrize("value", [-1, 0, 1, 2, 3])
def test_uniform_input_does_not_crash(cfg: Config, value: int) -> None:
    """全黑 / 全白 / 单色输入：不崩，且分区仍然完整。"""
    labels = np.full((120, 80), value, dtype=np.int16)
    masks = build_layer_masks(labels, NAMES, config=cfg, target_px=(120, 80))
    assert sum(int(m.sum()) for m in masks.visual.values()) == labels.size
    assert isinstance(masks.notes, dict)


def test_all_negative_input_produces_no_manufacturing_geometry(cfg: Config) -> None:
    """整图都是负空间：制造层全空，一致性检查应当明确报错而不是放过。"""
    labels = np.full((60, 40), -1, dtype=np.int16)
    masks = build_layer_masks(labels, NAMES, config=cfg, target_px=(60, 40))
    assert masks.visual["black_purple"].all()
    assert not masks.manufacturing["top_copper"].any()
    assert not masks.manufacturing["top_silkscreen"].any()
    problems = check_consistency(masks.visual, masks.manufacturing)
    assert any("都是空的" in p for p in problems)


def test_bad_labels_raise() -> None:
    with pytest.raises(PipelineError):
        build_layer_masks(np.zeros((4, 4, 3), dtype=np.int16), NAMES)
    with pytest.raises(PipelineError):
        build_layer_masks(np.zeros((4, 4), dtype=np.float32), NAMES)


# --------------------------------------------------------------------------
# 2. 缩放：最近邻、硬边、无中间值
# --------------------------------------------------------------------------


@pytest.mark.parametrize("target_hw", [(1016, 638), (450, 900), (225, 300)])
def test_resize_mask_u8_has_only_binary_values(target_hw: tuple[int, int]) -> None:
    """缩放后只允许 0 / 255；出现中间值就是插值了（布尔蒙版禁止）。"""
    src = make_labels()
    mask = src == 0
    out = resize_mask_u8(mask, target_hw)
    assert out.shape == target_hw
    assert out.dtype == np.uint8
    assert set(np.unique(out)) <= {0, 255}
    assert np.array_equal(resize_mask(mask, target_hw), out > 127)


def test_bilinear_would_create_grey_edges_counterexample() -> None:
    """反例：同一条斜线用双线性缩放会立刻出现 0<v<255 的灰边。

    这些灰边在二值化后就是"沿着所有边缘凭空多出来的一圈像素"，
    所以 layer_mapper 只能用 INTER_NEAREST。
    """
    import cv2

    src = np.zeros((450, 450), dtype=bool)
    for i in range(450):
        src[i, i] = True
        src[i, min(i + 1, 449)] = True
    u8 = np.where(src, np.uint8(255), np.uint8(0))
    linear = cv2.resize(u8, (638, 638), interpolation=cv2.INTER_LINEAR)
    mids = linear[(linear > 0) & (linear < 255)]
    assert mids.size > 0, "构造失败：双线性没有产生灰边"
    # 最近邻版本一个中间值都没有
    nearest = resize_mask_u8(src, (638, 638))
    assert set(np.unique(nearest)) == {0, 255}


def test_bilinear_threshold_adds_pixels() -> None:
    """灰边二值化后会真的多出像素（不是理论担忧）。"""
    import cv2

    h = w = 300
    yy, xx = np.mgrid[0:h, 0:w]
    src = (yy - xx) ** 2 < 20  # 细斜带
    u8 = np.where(src, np.uint8(255), np.uint8(0))
    linear = cv2.resize(u8, (437, 437), interpolation=cv2.INTER_LINEAR) > 127
    nearest = np.array(resize_mask(src, (437, 437)))
    assert not np.array_equal(linear, nearest), "两者相同则反例不成立"


def test_resize_labels_preserves_category_set() -> None:
    """最近邻缩放不允许造出新的标签值（双线性/面积会造出不存在的类别）。"""
    labels = make_labels()
    up = resize_labels(labels, BOARD_HW)
    down = resize_labels(labels, (225, 300))
    assert set(np.unique(up)) == set(np.unique(labels))
    assert set(np.unique(down)) == set(np.unique(labels))
    assert up.shape == BOARD_HW
    assert down.shape == (225, 300)


def test_resize_labels_rejects_float() -> None:
    with pytest.raises(PipelineError):
        resize_labels(np.zeros((10, 10), dtype=np.float32), (20, 20))


def test_scaled_masks_keep_hard_edges(cfg: Config) -> None:
    """整条链路缩放后，每层蒙版仍然只有 0/255（无灰边）。"""
    labels = make_labels()
    masks = build_layer_masks(labels, NAMES, config=cfg, target_px=BOARD_HW)
    for key, mask in masks.visual.items():
        u8 = np.where(mask, np.uint8(255), np.uint8(0))
        assert set(np.unique(u8)) <= {0, 255}, key
        assert mask.dtype == np.bool_, key


# --------------------------------------------------------------------------
# 3. 三层互斥（enforce_negative_space）
# --------------------------------------------------------------------------


def test_three_layers_are_mutually_exclusive() -> None:
    visual = make_visual()
    # 故意造重叠：white 与 gold、gold 与 red、三者全撞
    visual["white"][12:14, 12:14] = True
    visual["gold"][12:14, 12:14] = True
    visual["gold"][22:24, 22:24] = True
    visual["red_purple"][22:24, 22:24] = True
    visual["white"][22:23, 22:23] = True
    visual["black_purple"][2:3, 2:3] = True

    fixed = enforce_negative_space(visual)
    for a in OVERLAP_PRIORITY:
        for b in OVERLAP_PRIORITY:
            if a >= b:
                continue
            overlap = int(np.count_nonzero(fixed[a] & fixed[b]))
            assert overlap == 0, f"{a} 与 {b} 仍重叠 {overlap} 像素"
    for key in OVERLAP_PRIORITY:
        assert not (fixed[key] & fixed["black_purple"]).any()
    assert set(fixed) >= set(layer_specs.VISUAL_ORDER)


def test_priority_order_silk_beats_gold_beats_red() -> None:
    """重叠像素按 丝印 > 金 > 紫 裁决（高优先级保留）。"""
    visual = make_visual()
    visual["white"][25:28, 25:28] = True
    visual["gold"][25:28, 25:28] = True
    visual["red_purple"][25:28, 25:28] = True
    fixed = enforce_negative_space(visual)
    assert fixed["white"][25:28, 25:28].all(), "丝印应保留"
    assert not fixed["gold"][25:28, 25:28].any(), "金应让出给丝印"
    assert not fixed["red_purple"][25:28, 25:28].any()


def test_gold_beats_red_purple_when_no_silk() -> None:
    visual = make_visual()
    visual["gold"][30:33, 30:33] = True
    visual["red_purple"][30:33, 30:33] = True
    fixed = enforce_negative_space(visual)
    assert fixed["gold"][30:33, 30:33].all()
    assert not fixed["red_purple"][30:33, 30:33].any()


def test_black_purple_is_restricted_to_complement() -> None:
    """负空间是补集语义：被三层认领的像素必须从负空间里去掉。"""
    visual = make_visual()
    visual["black_purple"][2:10, 2:10] = True  # 与 white 撞
    fixed = enforce_negative_space(visual)
    assert not fixed["black_purple"][2:10, 2:10].any()
    assert fixed["white"][2:10, 2:10].all()


def test_enforce_is_idempotent() -> None:
    visual = make_visual()
    visual["white"][25:28, 25:28] = True
    visual["gold"][25:28, 25:28] = True
    once = enforce_negative_space(visual)
    twice = enforce_negative_space(once)
    for key in once:
        assert np.array_equal(once[key], twice[key]), key


def test_enforce_does_not_modify_input() -> None:
    visual = make_visual()
    visual["white"][12:14, 12:14] = True
    visual["gold"][12:14, 12:14] = True
    snapshot = {k: v.copy() for k, v in visual.items()}
    fixed = enforce_negative_space(visual)
    for key, before in snapshot.items():
        assert np.array_equal(visual[key], before), f"输入 {key} 被就地改写"
    assert fixed is not visual


def test_enforce_adds_missing_layers_as_empty() -> None:
    """pipeline 会按 VISUAL_ORDER 逐个取键，缺键必须补空而不是 KeyError。"""
    fixed = enforce_negative_space({"white": np.ones((8, 8), dtype=bool)})
    assert set(layer_specs.VISUAL_ORDER) <= set(fixed)
    assert fixed["gold"].sum() == 0
    assert fixed["black_purple"].sum() == 0


def test_enforce_rejects_mismatched_shapes() -> None:
    with pytest.raises(PipelineError):
        enforce_negative_space({
            "white": np.zeros((10, 10), dtype=bool),
            "gold": np.zeros((10, 12), dtype=bool),
        })


# --------------------------------------------------------------------------
# 4. 制造层合并
# --------------------------------------------------------------------------


def test_manufacturing_keys_match_specs() -> None:
    mfg = merge_manufacturing(make_visual())
    assert set(mfg) == set(layer_specs.MANUFACTURING_SPECS)
    assert all(m.dtype == np.bool_ for m in mfg.values())


def test_top_copper_equals_gold_or_red() -> None:
    visual = enforce_negative_space(make_visual())
    mfg = merge_manufacturing(visual)
    assert np.array_equal(mfg["top_copper"], visual["gold"] | visual["red_purple"])


def test_top_silkscreen_equals_white() -> None:
    visual = enforce_negative_space(make_visual())
    mfg = merge_manufacturing(visual)
    assert np.array_equal(mfg["top_silkscreen"], visual["white"])


def test_silk_and_copper_do_not_subtract_each_other() -> None:
    """丝印盖在铜上是正常工艺：重叠像素必须同时留在两层里。"""
    visual = make_visual()
    visual["white"][12:16, 12:16] = True
    visual["gold"][12:16, 12:16] = True
    fixed = enforce_negative_space(visual)  # 视觉层互斥：white 保留
    mfg = merge_manufacturing(fixed)
    seat = np.zeros_like(fixed["white"])
    seat[12:16, 12:16] = True
    assert (mfg["top_silkscreen"] & seat).any()
    # 同位置的铜若来自其他像素，也应保留（这里 gold 让出去了，故只验不互挖）
    copper = fixed["gold"] | fixed["red_purple"]
    assert np.array_equal(mfg["top_copper"], copper), "铜层不得被丝印挖空"


def test_merge_raises_on_missing_source() -> None:
    visual = make_visual()
    del visual["red_purple"]
    with pytest.raises(PipelineError):
        merge_manufacturing(visual)


# --------------------------------------------------------------------------
# 5. 一致性检查
# --------------------------------------------------------------------------


def test_consistency_ok(cfg: Config) -> None:
    masks = build_layer_masks(make_labels(), NAMES, config=cfg, target_px=BOARD_HW)
    assert check_consistency(masks.visual, masks.manufacturing) == []


def test_consistency_detects_tampered_copper(cfg: Config) -> None:
    """把 top_copper 偷偷加一条线 → 必须报出"不等于 gold ∪ red_purple"。"""
    masks = build_layer_masks(make_labels(), NAMES, config=cfg, target_px=BOARD_HW)
    mfg = {k: v.copy() for k, v in masks.manufacturing.items()}
    mfg["top_copper"][0:3, :] = True
    problems = check_consistency(masks.visual, mfg)
    assert problems
    assert any("top_copper" in p and "gold ∪ red_purple" in p for p in problems)


def test_consistency_detects_tampered_silkscreen(cfg: Config) -> None:
    masks = build_layer_masks(make_labels(), NAMES, config=cfg, target_px=BOARD_HW)
    mfg = {k: v.copy() for k, v in masks.manufacturing.items()}
    mfg["top_silkscreen"] = np.zeros_like(mfg["top_silkscreen"])
    problems = check_consistency(masks.visual, mfg)
    assert any("top_silkscreen" in p for p in problems)


def test_consistency_detects_missing_and_extra_layers(cfg: Config) -> None:
    masks = build_layer_masks(make_labels(), NAMES, config=cfg, target_px=BOARD_HW)
    missing = dict(masks.manufacturing)
    del missing["top_copper"]
    assert any("制造层缺少" in p for p in check_consistency(masks.visual, missing))

    extra = dict(masks.manufacturing)
    extra["purple_top_art"] = masks.visual["red_purple"].copy()
    assert any("多出" in p for p in check_consistency(masks.visual, extra))


def test_consistency_detects_overlap(cfg: Config) -> None:
    masks = build_layer_masks(make_labels(), NAMES, config=cfg, target_px=BOARD_HW)
    visual = {k: v.copy() for k, v in masks.visual.items()}
    visual["gold"] |= visual["white"]
    visual["red_purple"] |= visual["gold"]
    problems = check_consistency(visual, merge_manufacturing(visual))
    assert any("重叠" in p for p in problems)


def test_consistency_detects_non_bool_dtype(cfg: Config) -> None:
    masks = build_layer_masks(make_labels(), NAMES, config=cfg, target_px=BOARD_HW)
    visual = {k: v.astype(np.uint8) for k, v in masks.visual.items()}
    problems = check_consistency(visual, masks.manufacturing)
    assert any("dtype" in p for p in problems)


def test_consistency_detects_shape_mismatch(cfg: Config) -> None:
    masks = build_layer_masks(make_labels(), NAMES, config=cfg, target_px=BOARD_HW)
    mfg = dict(masks.manufacturing)
    mfg["top_copper"] = np.zeros((8, 8), dtype=bool)
    problems = check_consistency(masks.visual, mfg)
    assert any("尺寸" in p for p in problems)


def test_consistency_detects_negative_space_overlap(cfg: Config) -> None:
    masks = build_layer_masks(make_labels(), NAMES, config=cfg, target_px=BOARD_HW)
    visual = {k: v.copy() for k, v in masks.visual.items()}
    visual["black_purple"] |= visual["white"]
    problems = check_consistency(visual, masks.manufacturing)
    assert any("负空间" in p for p in problems)


# --------------------------------------------------------------------------
# 6. 端到端：450×900 合成图 → 四层 + 两制造层
# --------------------------------------------------------------------------


def test_end_to_end_counts_and_manufacturing(cfg: Config) -> None:
    labels = make_labels()  # 450×900
    masks = build_layer_masks(
        labels, NAMES, config=cfg, imagenet_px=SRC_HW, target_px=BOARD_HW,
    )
    # 缩放后：四层仍然是完整划分，且尺寸等于板型画布
    total = sum(int(m.sum()) for m in masks.visual.values())
    assert total == BOARD_HW[0] * BOARD_HW[1]
    assert np.array_equal(
        masks.manufacturing["top_copper"],
        masks.visual["gold"] | masks.visual["red_purple"],
    )
    assert np.array_equal(masks.manufacturing["top_silkscreen"], masks.visual["white"])
    assert check_consistency(masks.visual, masks.manufacturing) == []
    # 铜层与丝印层可以有重叠（丝印盖铜），但这里合成图是四条横带，天然不重叠
    assert not (masks.manufacturing["top_copper"] & masks.manufacturing["top_silkscreen"]).any()
