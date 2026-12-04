"""`pcb_art.texture` 的测试。

重点不是"函数能跑"，而是三类**工艺事故**能不能被挡住：

1. 网点越出蒙版（会污染相邻颜色区，方案 §10.5 明令禁止）；
2. 点径/间隙退化到实心（丝印糊版、铜蚀刻不均）；
3. 纹理把整层吃掉（下游会误判空层）。

全部断言都基于公开 API + dataclass 字段，不依赖内部实现细节。
"""

from __future__ import annotations

import logging
import time
from types import SimpleNamespace

import numpy as np
import pytest

from pcb_art.config import Config
from pcb_art.errors import PipelineError
from pcb_art.texture import (
    ANGLE_DEFAULT,
    MIN_GAP_MM_DEFAULT,
    TEXTURE_BY_KIND,
    TextureResult,
    apply_crosshatch,
    apply_halftone,
    apply_hatch,
    apply_lines,
    safe_apply,
    texture_for,
)

#: 300dpi 下的像素/毫米
PX_PER_MM = 300 / 25.4
#: 板型画布 (高, 宽)
BOARD_HW = (1016, 638)


# --------------------------------------------------------------------------
# 夹具（合成蒙版）
# --------------------------------------------------------------------------


def solid_mask(h: int = 300, w: int = 300) -> np.ndarray:
    """整片实心：最坏情况（不做纹理就是一块大铜/大油墨）。"""
    m = np.zeros((h, w), dtype=bool)
    m[20:-20, 20:-20] = True
    return m


def circle_mask(h: int = 300, w: int = 300) -> np.ndarray:
    """圆形：斜向轮廓，最容易暴露"越界"和"锯齿"。"""
    yy, xx = np.mgrid[0:h, 0:w]
    cy, cx, r = h / 2, w / 2, min(h, w) / 2 - 10
    return (yy - cy) ** 2 + (xx - cx) ** 2 <= r * r


def diagonal_stripes(h: int = 300, w: int = 300, period: int = 24) -> np.ndarray:
    """斜条纹：既有斜边又有细窄区域。"""
    yy, xx = np.mgrid[0:h, 0:w]
    return ((xx + yy) % period) < 7


def thin_lines(h: int = 300, w: int = 300, period: int = 8) -> np.ndarray:
    """2px 细线：全部落在保边带内 → 纹理对它无效，必须回退而不是啃掉。"""
    m = np.zeros((h, w), dtype=bool)
    m[:, ::period] = True
    m[:, 1::period] = True
    return m


def gradient_mask(h: int = 900, w: int = 450) -> np.ndarray:
    """覆盖度渐变：左半实心，右半是宽度递减的竖条（模拟"越往右越浅"）。"""
    m = np.zeros((h, w), dtype=bool)
    m[:, : w // 2] = True
    period = 32
    for x in range(w // 2, w):
        t = (x - w // 2) / float(w - w // 2)
        bar = int(round(period * (1.0 - t)))
        if bar > 0 and (x - w // 2) % period < bar:
            m[:, x] = True
    return m


ALL_MASKS = {
    "solid": solid_mask,
    "circle": circle_mask,
    "diagonal": diagonal_stripes,
    "thinlines": thin_lines,
}


# --------------------------------------------------------------------------
# 1. 纹理不得越界（含 0 / 45 / 90 三种网角）
# --------------------------------------------------------------------------


@pytest.mark.parametrize("angle", [0.0, 45.0, 90.0])
@pytest.mark.parametrize("mask_name", sorted(ALL_MASKS))
def test_halftone_never_leaves_mask(mask_name: str, angle: float) -> None:
    """网点不越界：result.mask & ~input == 0（逐像素，不许有一个漏网）。"""
    src = ALL_MASKS[mask_name]()
    res = apply_halftone(
        src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5, angle_deg=angle,
        min_dot_mm=0.25,
    )
    assert res.mask.dtype == np.bool_
    assert res.mask.shape == src.shape
    assert not (res.mask & ~src).any(), "网点越出蒙版"
    assert not res.mask.any() or np.all(src[res.mask]), "落墨处必须原属该颜色"


@pytest.mark.parametrize("angle", [0.0, 45.0, 90.0])
@pytest.mark.parametrize("mask_name", sorted(ALL_MASKS))
def test_lines_never_leaves_mask(mask_name: str, angle: float) -> None:
    src = ALL_MASKS[mask_name]()
    res = apply_lines(
        src, px_per_mm=PX_PER_MM, pitch_mm=1.2, line_mm=0.54, angle_deg=angle,
        min_line_mm=0.25,
    )
    assert res.texture_type == "lines"
    assert not (res.mask & ~src).any(), "排线越出蒙版"


@pytest.mark.parametrize("mask_name", sorted(ALL_MASKS))
def test_crosshatch_never_leaves_mask(mask_name: str) -> None:
    src = ALL_MASKS[mask_name]()
    res = apply_crosshatch(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, line_mm=0.35,
                           min_line_mm=0.25)
    assert res.texture_type == "crosshatch"
    assert not (res.mask & ~src).any(), "交叉排线越出蒙版"


def test_hatch_is_alias_of_lines() -> None:
    """apply_hatch 是"排线"这个工艺意图的别名，结果必须与 apply_lines 一致。"""
    src = solid_mask()
    a = apply_hatch(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, line_mm=0.54)
    b = apply_lines(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, line_mm=0.54)
    assert np.array_equal(a.mask, b.mask)
    assert a.texture_type == b.texture_type == "lines"


def test_default_angle_is_standard_45() -> None:
    """印刷标准网角必须是 45°。"""
    assert ANGLE_DEFAULT == 45.0
    src = solid_mask()
    a = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5)
    b = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5, angle_deg=45.0)
    assert np.array_equal(a.mask, b.mask)


def test_rotated_grid_differs_from_axis_aligned() -> None:
    """45° 网格与 0° 网格必须真的不同（否则说明角度参数没生效）。"""
    src = solid_mask()
    a = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5, angle_deg=0.0)
    b = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5, angle_deg=45.0)
    diff = int(np.count_nonzero(a.mask ^ b.mask))
    assert diff > 1000, f"不同网角的网点差异过小（{diff}），角度可能没生效"


# --------------------------------------------------------------------------
# 2. 退化与告警（点 >= 间距、间隙不足）
# --------------------------------------------------------------------------


def test_dot_mm_ge_pitch_mm_degrades_to_none(caplog: pytest.LogCaptureFixture) -> None:
    """dot >= pitch → 退化成实心：返回 none、原蒙版不动、并给出告警。"""
    src = solid_mask()
    with caplog.at_level(logging.WARNING, logger="pcb_art.texture"):
        res = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=1.2)
    assert res.texture_type == "none"
    assert np.array_equal(res.mask, src)
    assert res.dot_count == 0
    assert res.coverage_after == pytest.approx(res.coverage_before)
    assert res.notes and "实心" in "".join(res.notes)
    assert any("实心" in rec.getMessage() for rec in caplog.records), "退化成实心必须报警"


def test_dot_larger_than_pitch_degrades_to_none() -> None:
    src = solid_mask()
    res = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=0.8, dot_mm=1.0)
    assert res.texture_type == "none"
    assert np.array_equal(res.mask, src)


def test_insufficient_gap_degrades_to_none(caplog: pytest.LogCaptureFixture) -> None:
    """点 < 间距但间隙小于工艺下限（0.2mm）→ 同样会糊死，必须拒绝。"""
    assert MIN_GAP_MM_DEFAULT == pytest.approx(0.20)
    src = solid_mask()
    with caplog.at_level(logging.WARNING, logger="pcb_art.texture"):
        res = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=1.1)
    assert res.texture_type == "none"
    assert "间隙" in "".join(res.notes)
    assert any("间隙" in rec.getMessage() for rec in caplog.records)


def test_line_wider_than_pitch_degrades_to_none() -> None:
    src = solid_mask()
    assert apply_lines(src, px_per_mm=PX_PER_MM, pitch_mm=0.5, line_mm=0.5).texture_type == "none"
    assert apply_crosshatch(src, px_per_mm=PX_PER_MM, pitch_mm=0.6, line_mm=0.55).texture_type == "none"


def test_min_gap_can_be_disabled() -> None:
    """min_gap_mm=0 时不再用间隙兜底（给"就是想试小间隙"的调试场景留口子）。"""
    src = solid_mask()
    res = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=1.1, min_gap_mm=0.0)
    assert res.texture_type == "halftone"
    assert res.coverage_after > 0.5 * res.coverage_before


# --------------------------------------------------------------------------
# 3. coverage 变化在合理区间
# --------------------------------------------------------------------------


def test_halftone_duty_in_reasonable_range() -> None:
    """1.2mm 网距 / 0.5mm 点 → 占空比约 19%，实际覆盖率应落在 10%~30%。"""
    src = np.ones((600, 600), dtype=bool)
    res = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5, min_dot_mm=0.25)
    assert res.coverage_before == pytest.approx(1.0)
    assert 0.10 <= res.coverage_after <= 0.30, res.coverage_after
    assert res.coverage_expected == pytest.approx(res.coverage_after, rel=0.15)
    assert res.dot_count > 1000
    assert res.pitch_mm == pytest.approx(1.2)
    assert res.min_feature_mm == pytest.approx(0.5)


def test_lines_duty_in_reasonable_range() -> None:
    src = np.ones((600, 600), dtype=bool)
    res = apply_lines(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, line_mm=0.54, min_line_mm=0.25)
    assert 0.35 <= res.coverage_after <= 0.65, res.coverage_after
    assert res.coverage_expected == pytest.approx(res.coverage_after, rel=0.15)


def test_crosshatch_duty_higher_than_single_lines() -> None:
    """同线宽下交叉排线覆盖率必然高于单向（两组线并集）。"""
    src = np.ones((600, 600), dtype=bool)
    one = apply_lines(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, line_mm=0.35, min_line_mm=0.25)
    two = apply_crosshatch(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, line_mm=0.35, min_line_mm=0.25)
    assert two.coverage_after > one.coverage_after
    assert 0.40 <= two.coverage_after <= 0.75


def test_texture_on_gradient_reduces_coverage_monotonically() -> None:
    """渐变蒙版：纹理后覆盖率必须下降，但左半实心区仍保留可观的网纹。"""
    src = gradient_mask()
    h, w = src.shape
    left = np.zeros_like(src)
    left[:, : w // 2] = src[:, : w // 2]
    res = apply_halftone(left, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5, min_dot_mm=0.25)
    assert res.texture_type == "halftone"
    assert res.coverage_after < 0.5 * res.coverage_before
    assert res.coverage_after > 0.02
    assert res.dot_count > 200


# --------------------------------------------------------------------------
# 4. min_dot_mm / min_line_mm：抬升而不是丢弃
# --------------------------------------------------------------------------


def test_tiny_dot_is_raised_to_min_feature_not_dropped() -> None:
    """点径小于最小可制造特征时抬升到下限；绝不整层丢弃（否则下游判空层）。"""
    src = np.ones((400, 400), dtype=bool)
    res = apply_halftone(
        src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.05, min_dot_mm=0.25,
    )
    assert res.texture_type == "halftone"
    assert res.min_feature_mm == pytest.approx(0.25)
    assert res.dot_count > 100
    assert res.coverage_after > 0.01, "点被丢光了，等于整层纹理消失"
    assert any("抬高" in note for note in res.notes)


def test_tiny_line_is_raised_to_min_feature() -> None:
    src = np.ones((400, 400), dtype=bool)
    res = apply_lines(
        src, px_per_mm=PX_PER_MM, pitch_mm=1.2, line_mm=0.03, min_line_mm=0.25,
    )
    assert res.texture_type == "lines"
    assert res.min_feature_mm == pytest.approx(0.25)
    assert res.coverage_after > 0.01


def test_min_dot_still_visible_after_rasterization() -> None:
    """最小特征网点在 300dpi 下必须还能落上像素（不能因相位整颗消失）。"""
    src = np.ones((300, 300), dtype=bool)
    res = apply_halftone(
        src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.25, min_dot_mm=0.25,
    )
    assert res.dot_count > 50
    assert res.coverage_after > 0.02


# --------------------------------------------------------------------------
# 5. safe_apply 兜底
# --------------------------------------------------------------------------


def test_safe_apply_keeps_good_texture() -> None:
    src = solid_mask()
    res = safe_apply(apply_halftone, src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5,
                     min_dot_mm=0.25)
    assert res.texture_type == "halftone"
    assert not (res.mask & ~src).any()


def test_safe_apply_falls_back_when_dots_would_merge(caplog: pytest.LogCaptureFixture) -> None:
    """网点糊死场景（点很大）→ 回退为原蒙版 + none，并说明原因。"""
    src = solid_mask()
    with caplog.at_level(logging.WARNING, logger="pcb_art.texture"):
        res = safe_apply(apply_halftone, src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=1.15)
    assert res.texture_type == "none"
    assert np.array_equal(res.mask, src), "回退必须原样返回输入蒙版"
    assert res.notes and any(("回退" in n or "退回" in n or "实心" in n) for n in res.notes)


def test_safe_apply_falls_back_on_thin_details(caplog: pytest.LogCaptureFixture) -> None:
    """全是 2px 细线：纹理要么无效要么啃坏笔画 → 重试一次后回退成实心。"""
    src = thin_lines()
    with caplog.at_level(logging.WARNING, logger="pcb_art.texture"):
        res = safe_apply(apply_halftone, src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5,
                         min_dot_mm=0.25)
    assert res.texture_type == "none"
    assert np.array_equal(res.mask, src)
    assert any("回退" in n for n in res.notes)
    assert caplog.records, "回退必须留下告警"


def _result(mask: np.ndarray, *, after: float, pitch: float, expected: float) -> TextureResult:
    """构造一个 TextureResult（用于精确控制 safe_apply 的输入）。"""
    return TextureResult(
        mask=mask,
        texture_type="halftone",
        coverage_before=float(mask.mean()),
        coverage_after=after,
        dot_count=1,
        pitch_mm=pitch,
        min_feature_mm=0.5,
        coverage_expected=expected,
    )


def test_safe_apply_retries_once_and_accepts(caplog: pytest.LogCaptureFixture) -> None:
    """糊死 → 放大网距重试一次 → 第二次合格则采用，并留下说明。"""
    src = solid_mask()
    calls: list[dict] = []

    def fake(mask: np.ndarray, **kw) -> TextureResult:
        calls.append(dict(kw))
        cov = float(mask.mean())
        if len(calls) == 1:
            return _result(mask.copy(), after=cov, pitch=kw["pitch_mm"], expected=cov)  # 全实心
        return _result(mask, after=cov * 0.2, pitch=kw["pitch_mm"], expected=cov * 0.2)

    with caplog.at_level(logging.WARNING, logger="pcb_art.texture"):
        res = safe_apply(fake, src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5)

    assert len(calls) == 2, "只能重试一次"
    assert calls[1]["pitch_mm"] > calls[0]["pitch_mm"], "糊死应放大网距"
    assert res.texture_type == "halftone"
    assert any("重试" in n for n in res.notes)
    assert caplog.records


def test_safe_apply_retries_by_enlarging_feature_when_eaten() -> None:
    """网点被吃掉 → 不是放大网距，而是放大点径。"""
    src = solid_mask()
    calls: list[dict] = []

    def fake(mask: np.ndarray, **kw) -> TextureResult:
        calls.append(dict(kw))
        cov = float(mask.mean())
        if len(calls) == 1:
            return _result(mask.copy(), after=cov * 0.02, pitch=kw["pitch_mm"],
                           expected=cov * 0.2)  # 实际远低于理论 → 被吃掉
        return _result(mask, after=cov * 0.2, pitch=kw["pitch_mm"], expected=cov * 0.2)

    res = safe_apply(fake, src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5,
                     min_dot_mm=0.25)
    assert len(calls) == 2
    assert calls[1]["pitch_mm"] == pytest.approx(calls[0]["pitch_mm"]), "这类失败不该改网距"
    assert calls[1]["dot_mm"] > calls[0]["dot_mm"], "被吃掉应放大点径"
    assert res.texture_type == "halftone"


def test_safe_apply_gives_up_after_retry() -> None:
    """两次都不合格 → 回退原蒙版 + none，绝不把坏纹理放出去。"""
    src = solid_mask()
    calls: list[dict] = []

    def always_solid(mask: np.ndarray, **kw) -> TextureResult:
        calls.append(dict(kw))
        cov = float(mask.mean())
        return _result(mask.copy(), after=cov, pitch=kw["pitch_mm"], expected=cov)

    res = safe_apply(always_solid, src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5)
    assert len(calls) == 2
    assert res.texture_type == "none"
    assert np.array_equal(res.mask, src)
    assert any("回退" in n for n in res.notes)


def test_safe_apply_works_with_lines_too() -> None:
    src = solid_mask()
    res = safe_apply(apply_lines, src, px_per_mm=PX_PER_MM, pitch_mm=1.2, line_mm=0.54,
                     min_line_mm=0.25)
    assert res.texture_type == "lines"
    assert not (res.mask & ~src).any()


# --------------------------------------------------------------------------
# 6. 确定性 / 性能 / 边界输入
# --------------------------------------------------------------------------


def test_deterministic_output() -> None:
    """同样输入必须逐像素相同（含 dot_count），否则 manifest 哈希无法复现。"""
    src = circle_mask()
    a = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5, min_dot_mm=0.25)
    b = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5, min_dot_mm=0.25)
    assert np.array_equal(a.mask, b.mask)
    assert a.dot_count == b.dot_count
    assert a.coverage_after == b.coverage_after


def test_performance_638x1016_under_one_second() -> None:
    """整板画布 638×1016：三种纹理各自都要在 1 秒内完成。"""
    src = np.ones(BOARD_HW, dtype=bool)
    cases = {
        "halftone": lambda: apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2,
                                           dot_mm=0.5, min_dot_mm=0.25),
        "lines": lambda: apply_lines(src, px_per_mm=PX_PER_MM, pitch_mm=1.2,
                                     line_mm=0.54, min_line_mm=0.25),
        "crosshatch": lambda: apply_crosshatch(src, px_per_mm=PX_PER_MM, pitch_mm=1.2,
                                               line_mm=0.35, min_line_mm=0.25),
    }
    for name, call in cases.items():
        t0 = time.perf_counter()
        res = call()
        elapsed = time.perf_counter() - t0
        assert res.texture_type != "none", name
        assert elapsed < 1.0, f"{name} 用了 {elapsed:.2f}s，超过 1s"


def test_empty_mask_returns_none() -> None:
    src = np.zeros((100, 100), dtype=bool)
    res = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5)
    assert res.texture_type == "none"
    assert res.coverage_before == 0.0
    assert res.coverage_after == 0.0
    assert not res.mask.any()


def test_non_bool_mask_is_accepted() -> None:
    """容错：0/255 或 0/1 的整型蒙版按非零即真处理。"""
    src = np.zeros((200, 200), dtype=np.uint8)
    src[50:150, 50:150] = 255
    res = apply_halftone(src, px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5, min_dot_mm=0.25)
    assert res.texture_type == "halftone"
    assert res.coverage_before == pytest.approx(0.25)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"px_per_mm": 0.0, "pitch_mm": 1.2, "dot_mm": 0.5},
        {"px_per_mm": PX_PER_MM, "pitch_mm": 0.0, "dot_mm": 0.5},
        {"px_per_mm": PX_PER_MM, "pitch_mm": 1.2, "dot_mm": -0.5},
        {"px_per_mm": float("nan"), "pitch_mm": 1.2, "dot_mm": 0.5},
    ],
)
def test_bad_parameters_raise_pipeline_error(kwargs: dict) -> None:
    with pytest.raises(PipelineError):
        apply_halftone(solid_mask(), **kwargs)


def test_three_dimensional_mask_raises() -> None:
    with pytest.raises(PipelineError):
        apply_halftone(np.zeros((4, 4, 3), dtype=bool), px_per_mm=PX_PER_MM,
                       pitch_mm=1.2, dot_mm=0.5)


def test_result_dataclass_defaults() -> None:
    """TextureResult 的契约字段必须齐全（pipeline 直接按名字读）。"""
    res = apply_halftone(solid_mask(), px_per_mm=PX_PER_MM, pitch_mm=1.2, dot_mm=0.5,
                         min_dot_mm=0.25)
    assert isinstance(res, TextureResult)
    for name in ("mask", "texture_type", "coverage_before", "coverage_after",
                 "dot_count", "pitch_mm", "min_feature_mm"):
        assert hasattr(res, name), name
    assert res.texture_type in {"halftone", "lines", "crosshatch", "none"}


# --------------------------------------------------------------------------
# 7. texture_for：按 kind + config 选策略
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def cfg() -> Config:
    return Config.load()


@pytest.fixture()
def cfg_tex_on(cfg: Config) -> Config:
    """显式打开纹理的配置副本。

    仓库里的 ``config.yaml`` 默认 ``texture.enabled: false``（排线会把铜层切成
    大量细长孔洞、几何复杂度暴涨，实测定论见 config 注释），所以凡是"验证纹理
    逻辑"的测试都必须自己把它打开，不能依赖默认值。
    """
    import copy

    on = copy.deepcopy(cfg)
    on.texture.enabled = True
    on.texture.layers = ("red_purple",)
    return on


def test_texture_by_kind_mapping() -> None:
    assert TEXTURE_BY_KIND["silkscreen"] == "halftone"
    assert TEXTURE_BY_KIND["copper"] == "lines"
    assert TEXTURE_BY_KIND["negative"] == "none"


def test_texture_for_config_whitelist(cfg_tex_on: Config) -> None:
    """config.texture.layers 里的铜层走排线；不在白名单的层原样返回。"""
    src = solid_mask(1016, 638)
    res = texture_for("red_purple", src, config=cfg_tex_on, px_per_mm=PX_PER_MM)
    assert res.texture_type == "lines"
    assert res.coverage_after < res.coverage_before
    assert not (res.mask & ~src).any()

    white = texture_for("white", src, config=cfg_tex_on, px_per_mm=PX_PER_MM)
    assert white.texture_type == "none"
    assert any("白名单" in n for n in white.notes)
    assert np.array_equal(white.mask, src)


def test_texture_for_negative_space_is_skipped(cfg: Config) -> None:
    """负空间不落层，给它打网点只会让审阅图与铜层对不上。

    默认 ``config.texture.layers`` 不含 ``black_purple``，会先被白名单短路；
    这里显式把它放进白名单，才能测到 ``kind=negative`` 这条分支本身。
    """
    import copy

    on = copy.deepcopy(cfg)
    on.texture.layers = ("black_purple",)
    on.texture.enabled = True
    src = solid_mask()
    res = texture_for("black_purple", src, config=on, px_per_mm=PX_PER_MM)
    assert res.texture_type == "none"
    assert np.array_equal(res.mask, src)
    assert any("负空间" in n for n in res.notes)


def test_default_config_does_not_texture_negative_space(cfg: Config) -> None:
    """默认配置下负空间不会被纹理化（双保险：要么 enabled=false，要么不在白名单）。"""
    res = texture_for("black_purple", solid_mask(), config=cfg, px_per_mm=PX_PER_MM)
    assert res.texture_type == "none"
    assert any(("白名单" in n) or ("enabled" in n) for n in res.notes)


def test_texture_for_unknown_layer_returns_none(cfg: Config) -> None:
    src = solid_mask()
    res = texture_for("magenta", src, config=cfg, px_per_mm=PX_PER_MM)
    assert res.texture_type == "none"
    assert any("layer_specs" in n for n in res.notes)


def test_texture_for_disabled_config(cfg: Config) -> None:
    """config.texture.enabled=false → 一律不纹理（copy，避免改到全局配置）。"""
    import copy

    off = copy.deepcopy(cfg)
    off.texture.enabled = False
    res = texture_for("red_purple", solid_mask(), config=off, px_per_mm=PX_PER_MM)
    assert res.texture_type == "none"
    assert any("enabled" in n for n in res.notes)


def test_texture_for_pipeline_options_style_object() -> None:
    """pipeline.PipelineOptions 是扁平字段、没有 texture.layers：按 kind 直接选策略。"""
    options = SimpleNamespace(
        texture_enabled=True,
        halftone_pitch_mm=1.2,
        halftone_dot_mm=0.5,
        validation=SimpleNamespace(min_feature_mm=0.25, min_gap_mm=0.20),
    )
    src = solid_mask()
    white = texture_for("white", src, config=options, px_per_mm=PX_PER_MM)
    assert white.texture_type == "halftone"
    gold = texture_for("gold", src, config=options, px_per_mm=PX_PER_MM)
    assert gold.texture_type == "lines"
    black = texture_for("black_purple", src, config=options, px_per_mm=PX_PER_MM)
    assert black.texture_type == "none"


def test_texture_for_empty_mask_does_not_crash() -> None:
    options = SimpleNamespace(
        texture_enabled=True,
        halftone_pitch_mm=1.2,
        halftone_dot_mm=0.5,
        validation=SimpleNamespace(min_feature_mm=0.25, min_gap_mm=0.20),
    )
    res = texture_for("white", np.zeros((50, 50), dtype=bool), config=options,
                      px_per_mm=PX_PER_MM)
    assert res.texture_type == "none"
    assert res.coverage_before == 0.0


def test_texture_for_result_is_subset(cfg_tex_on: Config) -> None:
    """端到端：texture_for 的产物也必须是原子集（越界会污染相邻色区）。"""
    src = gradient_mask(1016, 638)
    res = texture_for("red_purple", src, config=cfg_tex_on, px_per_mm=PX_PER_MM)
    assert not (res.mask & ~src).any()
    assert res.min_feature_mm >= cfg_tex_on.validation.min_feature_mm - 1e-9
