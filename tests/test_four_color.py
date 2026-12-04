"""四色可做性评估的测试。

这套判据的要点是**不能误伤线稿**：
线稿白底天然 90% 白，但白的明度几乎一致，属于正常构图。
真正要抓的是"白衣服 + 浅背景"——白占比高，**且白内部明度跨度大**。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from pcb_art.config import load_config
from pcb_art.four_color import BASE_PROMPT, assess_image, prompt_addendum


def _save(tmp_path: Path, arr: np.ndarray, name: str = "t.png") -> Path:
    p = tmp_path / name
    Image.fromarray(arr, mode="RGB").save(p)
    return p


def _lineart(tmp_path: Path) -> Path:
    """线稿：大片纯白 + 少量黑线。白明度几乎一致。"""
    h, w = 600, 400
    arr = np.full((h, w, 3), 250, np.uint8)
    for x in range(20, w - 20, 40):
        arr[40:h - 40, x:x + 3] = 20
    return _save(tmp_path, arr, "lineart.png")


def _washed(tmp_path: Path) -> Path:
    """白衣服 + 浅背景：整片偏亮，但明度有跨度（下半浅蓝背景、中间近白人物）。"""
    h, w = 600, 400
    arr = np.zeros((h, w, 3), np.uint8)
    # 背景：浅米黄，亮度 ~0.80
    arr[:, :] = (232, 226, 190)
    # 人物衣物：近白，亮度 ~0.96
    arr[140:520, 120:280] = (248, 247, 243)
    return _save(tmp_path, arr, "washed.png")


def _dark_bg(tmp_path: Path) -> Path:
    """深底 + 亮主体：项目的理想构图。"""
    h, w = 600, 400
    arr = np.zeros((h, w, 3), np.uint8)
    arr[:, :] = (41, 35, 51)
    arr[120:520, 110:290] = (245, 243, 237)
    arr[120:520, 110:290][:, :20] = (163, 74, 130)
    return _save(tmp_path, arr, "dark.png")


def test_lineart_is_not_flagged(tmp_path: Path) -> None:
    """90% 白的线稿不该被判成问题——这是旧"单色<=90%"判据会误杀的场景。"""
    risk = assess_image(_lineart(tmp_path), load_config(None))
    assert risk.light_frac > 0.8, "线稿确实是高白占比"
    assert risk.light_lum_spread < 0.05, "但白区内部明度几乎一致"
    assert not risk.fused_light
    assert not risk.flattened_light


def test_washed_out_image_is_flagged(tmp_path: Path) -> None:
    risk = assess_image(_washed(tmp_path), load_config(None))
    assert risk.fused_light, "白衣服压在浅背景上应当被抓到"
    assert risk.flattened_light, "浅色区没有别的颜色分层"


def test_dark_background_is_fine(tmp_path: Path) -> None:
    risk = assess_image(_dark_bg(tmp_path), load_config(None))
    assert not risk.fused_light
    assert not risk.flattened_light


def test_addendum_mentions_concrete_fixes(tmp_path: Path) -> None:
    risk = assess_image(_washed(tmp_path), load_config(None))
    text = prompt_addendum(risk)
    assert "深紫黑" in text and "背景" in text
    assert "紫红" in text, "要明确给出用来分层的第二个颜色"


def test_addendum_always_mentions_halftone_for_gradients() -> None:
    """渐变用网点是**无条件**给的条件句——由模型自己判断画面里有没有渐变。

    曾经想用统计量检测渐变，三版都不稳（平涂图 23%、生成图 77%），
    所以这条改成常驻条件句。
    """
    from pcb_art.four_color import FourColorRisk

    text = prompt_addendum(FourColorRisk(image="x"))
    assert "网点" in text and "渐变" in text
    assert "规则圆点" in text or "网点点阵" in text
    assert "随机噪点" in text, "要明确排除随机噪点"
    assert "如果没有渐变区，忽略这一条" in text


def test_base_prompt_has_addendum_slot() -> None:
    assert "{addendum}" in BASE_PROMPT
    assert "#F5F3ED" in BASE_PROMPT and "#292333" in BASE_PROMPT
