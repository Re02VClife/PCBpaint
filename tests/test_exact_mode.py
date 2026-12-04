"""exact（原样直转）模式的测试。

背景：用户发现成板材质图比生成图丢了很多细节。定位到是**处理链多余**——
开闭运算、填孔、孤立块过滤、加粗、轮廓简化，每一步都在啃边。
生成图本来就是干净的四色，只需要"颜色分离 + 落轮廓"。

**小孤岛合并不做**：用户明确要求交给嘉立创内置程序处理。
这里只保证"不合并、不过滤、不简化"，芯片原样落到 SVG。
"""

from __future__ import annotations

from pcb_art.config import load_config
from pcb_art.pipeline import PipelineOptions


def test_exact_disables_destructive_steps() -> None:
    """exact 必须关掉加粗/降噪/内缩/纹理/网点——它们对干净四色图都是净损失。"""
    config = load_config(None)
    config.pipeline_style = "exact"
    opts = PipelineOptions.from_config(config)
    assert opts.style == "exact"
    assert opts.min_line_mm == 0.0
    assert opts.denoise_radius == 0.0
    assert opts.outline_inset_mm == 0.0
    assert opts.texture_enabled is False
    assert opts.tonal_screen is False


def test_flat_keeps_thickening_and_denoise() -> None:
    """对照组：flat 模式仍然加粗/降噪——那是它的职责，别顺手改坏。"""
    config = load_config(None)
    config.pipeline_style = "flat"
    opts = PipelineOptions.from_config(config)
    assert opts.style == "flat"
    assert opts.min_line_mm > 0
    assert opts.denoise_radius > 0


def test_no_island_merge_knob_remains() -> None:
    """小孤岛合并不再是管线的一步——**交给嘉立创内置程序处理**。

    这条测试防止有人以后又把"合并/过滤"加回 exact 模式：
    一旦加了，半调网点会被当碎片吃掉。
    """
    import pcb_art.pipeline as pipeline

    assert not hasattr(pipeline, "_merge_small_islands")
    opts = PipelineOptions.from_config(load_config(None))
    assert not hasattr(opts, "island_merge_mm2")
