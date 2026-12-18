"""纯出图链路：让生图模型一次画完（含网点），不做任何量化 / 分层 / 制造检查。

背景：``pcb_paint.one`` 那条链路是"生成 → 四色量化 → 矢量 → 制造层"，
它的每一步都在为**可制造**服务（色位归并、最小线宽、孤立块清理），也因此
必然破坏画面——模型画好的连续调网点会被最近邻量化切成硬色块，再靠
``_silk_tonal`` / ``_tonal_screen`` 用程序补网点，越补越碎。

这个模块只做一件事：给模型一条"用孔版印刷语言画完整画面"的提示词，
拿到图直接落盘。不量化、不分层、不校验、不关心能不能上板。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from pcb_art.comfy_client import ComfyClient
from pcb_art.config import Config

#: 丝网印刷 / 版画语言：明暗与体积全部由**网点与排线**承担，
#: 颜色收敛到几个专色，但不限制"必须几种"。
ART_PROMPT = """把图1重绘成一张丝网印刷（screen print）/ 版画风格的艺术海报，保留原图的构图、人物姿态与整体气质。

【画法】用孔版印刷的语言表现整张画面：
- 大面积用平涂专色块，色块边界干净利落；
- 明暗、体积、柔和过渡全部用**网点（halftone dots）和排线（hatching）**表现，不要用照片级的连续渐变；
- 网点要有明显的印刷质感：圆形或六边形点阵、按 45° 排列，点的大小随明暗变化——越亮的区域点越稀、甚至留白，越暗的区域点越密，最暗处用密集排线或实心色压住；
- 头发的高光、皮肤的浅阴影、花瓣的层次，都用网点疏密来区分，而不是用渐变或柔光。

【五色】整张图（包括背景）严格只使用 5 种颜色；具体色相与搭配由你根据原图的氛围和审美自由决定，不预设、不照搬任何现成色卡。纯色块平涂，色块边界干净；不要出现照片级的丰富色彩、脏色或彩色噪点。

【质感】像手工丝网印刷或版画成品：能看到套色的干净边缘、油墨的轻微不匀、网点本身的圆点质感；整体画面要干净、利落、有印刷品的高级感，不是数字绘图的柔光效果。

【保留】原图的人物特征（五官、发型轮廓）、姿态、主体元素的位置关系，以及原图的氛围。
"""


def run_art(
    source: Path,
    out_dir: Path,
    *,
    cfg: Config,
    client: ComfyClient,
    seed: int = 20261206,
    max_pixels: int = 1_000_000,
    prompt: str | None = None,
) -> Path:
    """生成一张纯艺术稿并落盘为真 PNG（ComfyUI 返回的常是 webp 字节）。

    返回最终 PNG 路径。不会写 ``_work`` / 分层 / manifest。
    """
    source = Path(source)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = out_dir / f"{source.stem}_art.raw"
    final = out_dir / f"{source.stem}_art.png"

    client.generate(
        prompt=prompt or ART_PROMPT,
        seed=seed,
        reference_images=[source],
        dest=raw,
        mode="edit",
        max_pixels=max_pixels,
    )

    with Image.open(raw) as im:
        im.convert("RGB").save(final, "PNG")
    raw.unlink(missing_ok=True)
    return final
