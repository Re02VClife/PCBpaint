"""PCB 色号库：五种色系（蓝/红/白/黑/紫）× 五种语义色。

颜色语义（从左到右，与实物色卡一致）：

    substrate    基材：阻焊开窗但没铺铜时露出的板料（橄榄绿 FR4）
    copper       裸铜：阻焊开窗 + 有铜（沉金/喷锡）
    copper_mask  铺铜阻焊：铜上盖阻焊（有铜反光，偏亮）
    mask         阻焊：无铜区盖阻焊（垫在基材上，偏暗）
    silk         丝印：白色油墨（白板是黑油墨）

色号取样自色卡照片，与实物存在色差（拍摄光照、屏幕、阻焊厚度都会影响），
仅作近似参考；可随时用 ``python -m pcb_paint palettes set`` 改。

色号库默认落在仓库 ``palettes/pcb_colors.json``，是普通的 JSON，可直接手改。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from pcb_art.color_quantize import srgb_to_lab

DEFAULT_LIBRARY = Path(__file__).resolve().parent.parent / "palettes" / "pcb_colors.json"

#: 五个语义色字段（顺序 = 色卡从左到右）
FIELDS: tuple[str, ...] = ("substrate", "copper", "copper_mask", "mask", "silk")
FIELD_LABELS = {
    "substrate": "基材",
    "copper": "裸铜",
    "copper_mask": "铺铜阻焊",
    "mask": "阻焊",
    "silk": "丝印",
}


def _clean_hex(value: str) -> str:
    v = str(value).strip().lstrip("#").upper()
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    if len(v) != 6 or any(c not in "0123456789ABCDEF" for c in v):
        raise ValueError(f"色号必须是 #RRGGBB，收到 {value!r}")
    return f"#{v}"


#: ``exact`` 档的用色规则：平涂，不留任何中间调。
#: 配合 ``pipeline.style: exact``（只用四色分离，不开网点）。
_INK_RULE_FLAT = "全部是纯色实心块，不要渐变、不要阴影、不要高光、不要颗粒噪点。"

#: ``flat`` + ``tonal_screen`` 档的用色规则：给七档网点留出明度输入。
#:
#: 关键在最后一句——**不让模型自己画网点**。模型画的点径在 542dpi 下不可控，
#: 常常低于 5mil 最小特征（≈2.7px）被后处理吃掉，或者粗到糊成一片；而
#: ``TONAL_TIERS`` 的 ``dot_mm`` / ``pitch_mm`` 是毫米级确定值。所以分工是
#: "模型给明暗、程序给网点"，模型只要把过渡画平缓。
_INK_RULE_TONAL = (
    "允许同一种颜色内部的平缓明暗变化，但**只用在头发、衣物、翅膀、花瓣**这些有体积的部位；"
    "整张图仍然只允许这四种颜色，不要出现第五种，不要高光星点。\n"
    "不要自己画网点、点阵、排线、颗粒或噪点——网点由后期按明度统一生成，"
    "你只需要把明暗起伏画成平滑过渡，越平滑越好。\n"
    "皮肤（脸、脖子、手、胸口、腿）只能用**一种纯色**，不许有任何阴影、暗部或明暗变化，"
    "必须是一整块干净的实心色；脸和眼睛尤其不能被阴影或色斑切开。"
)


@dataclass
class PcbPalette:
    """一套 PCB 配色：5 个语义色 + 展示信息。"""

    slug: str
    label: str
    substrate: str
    copper: str
    copper_mask: str
    mask: str
    silk: str
    hint: str = ""
    source: str = "card"  # card=实物色卡；estimated=自拟近似
    note: str = ""

    def __post_init__(self) -> None:
        for name in FIELDS:
            setattr(self, name, _clean_hex(getattr(self, name)))

    def color(self, name: str) -> str:
        if name not in FIELDS:
            raise KeyError(f"未知颜色 {name!r}，可选：{', '.join(FIELDS)}")
        return getattr(self, name)

    def with_color(self, name: str, value: str) -> "PcbPalette":
        data = self.to_dict()
        data["colors"][name] = _clean_hex(value)
        return PcbPalette.from_dict(self.slug, data)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.label,
            "description": self.hint,
            "source": self.source,
            "note": self.note,
            "colors": {name: getattr(self, name) for name in FIELDS},
        }

    @classmethod
    def from_dict(cls, slug: str, data: dict[str, Any]) -> "PcbPalette":
        colors = data.get("colors") or {}
        missing = [f for f in FIELDS if f not in colors]
        if missing:
            raise ValueError(f"色系 {slug!r} 缺少颜色：{missing}")
        return cls(
            slug=slug,
            label=str(data.get("name") or data.get("label") or slug),
            substrate=colors["substrate"],
            copper=colors["copper"],
            copper_mask=colors["copper_mask"],
            mask=colors["mask"],
            silk=colors["silk"],
            hint=str(data.get("description") or data.get("hint") or ""),
            source=str(data.get("source") or "card"),
            note=str(data.get("note") or ""),
        )

    # ---- 供 pipeline 使用 -------------------------------------------------

    def quantize_map(self, *, min_separation: float = 18.0) -> dict[str, str]:
        """pipeline 的 4 个语义槽 → 色号。

        白/黑板有一个现实问题：铺铜阻焊与阻焊几乎同色（#F5F5F5 vs #FFFFFF、
        #000000 vs #111111），直接量化会随机分到两色。这里只在**量化**时
        把 copper_mask 沿明度方向拉开 min_separation，渲染仍用原色。
        """
        mask = np.array(_rgb(self.mask), dtype=np.float64) / 255.0
        copper = np.array(_rgb(self.copper_mask), dtype=np.float64) / 255.0
        lab_mask = srgb_to_lab(mask[None, None, :])[0, 0]
        lab_copper = srgb_to_lab(copper[None, None, :])[0, 0]
        delta = float(np.linalg.norm(lab_mask - lab_copper))
        copper_hex = self.copper_mask
        if delta < min_separation:
            # 目标：与 mask 的 Lab 距离 ≥ min_separation，且尽量保持原明暗关系。
            # 黑/白板要往"能拉开"的方向走——压暗到底（L=0）或提亮到顶（L=100）
            # 都拉不开，所以先算两个候选，再取离原色最近的那个。
            s = min_separation
            candidates = [float(lab_mask[0] + s), float(lab_mask[0] - s)]
            candidates = [c for c in candidates if 0.0 <= c <= 100.0]
            if not candidates:
                candidates = [0.0 if lab_copper[0] < 50 else 100.0]
            target = min(candidates, key=lambda c: abs(c - float(lab_copper[0])))
            lab_copper[0] = target
            copper_hex = _lab_to_hex(lab_copper)
        return {
            "white": self.silk,
            "red_purple": copper_hex,
            "black_purple": self.mask,
            "gold": self.copper,
        }

    def render_map(self) -> dict[str, str]:
        """渲染时使用的真实色号（不做分离修正）。"""
        return {
            "silk": self.silk,
            "copper": self.copper_mask,
            "gold": self.copper,
            "base": self.mask,
            "substrate": self.substrate,
        }

    # ---- 提示词 -----------------------------------------------------------

    def prompt(self, *, allow_tonal: bool = False) -> str:
        """给 Qwen 的四色平涂提示词。

        ``allow_tonal=True`` 换成「给网点留中间调」的写法，供 ``flat`` 档 +
        ``tonal_screen`` 使用：允许同一种颜色内部的平缓明暗，但**禁止模型自己
        画网点/排线**。理由是点径不可控——542dpi 下 5mil 只有约 2.7px，模型画的
        点常常落在"会被后处理吃掉"或"糊成一片"的两端；而 ``TONAL_TIERS`` 的
        ``dot_mm`` / ``pitch_mm`` 是毫米级的确定值，直接对应制造能力。

        所以分工是：模型画明暗起伏，流水线把明度转成网点。
        """
        ink = _INK_RULE_TONAL if allow_tonal else _INK_RULE_FLAT
        if self._is_light_board():
            return f"""把图1重绘成一张嘉立创 PCB 丝印艺术海报，严格四色平涂、复古丝网印刷风格。
{self.hint}

【颜色】整张图只允许四种颜色，不许出现第五种：
{self.silk}（丝印油墨，最深，用于轮廓线与细节）、
{self.mask}（板底，纯白）、
{self.copper_mask}（铺铜阻焊，浅灰白，主体色）、
{self.copper}（裸铜，暖金色点缀）。
{ink}

【线条必须粗】这是要印在电路板上的丝印图，最细的线不能细于画面宽度的百分之一。
所有主体轮廓都用很粗的近黑线条。头发画成整块色块，不要一丝丝的细线。

【配色关系】主体（皮肤、衣服、头发的大块）用{self.copper_mask}，至少占画面三成；
近黑只用于轮廓、眼睛、阴影细节，占一到两成；
{self.mask}只用于背景与暗部，至少占画面一成五，不要大面积铺开。

【背景】人物背后的背景必须用{self.mask}纯白板底，至少占画面一成五。

【构图】严格保留原图的构图、人物数量与姿态，满构图不要留白边框。
整幅画面从上到下都要撑满，不要出现大片空白的天空、地面或背景。
绝对不要画电路板走线、导线、焊盘、过孔、网格、网点、噪点、纹理；背景只能是干净的纯色块。

【保留】参考图里人物的发型剪影、姿态、主要服饰特征和构图关系。
不要画边框、水印、多余文字。
"""
        tint = self.copper_mask
        return f"""把图1重绘成一张嘉立创 PCB 丝印艺术海报，严格四色平涂、复古丝网印刷风格。
{self.hint}

【颜色】整张图只允许四种颜色，不许出现第五种：
{self.silk}（丝印油墨，最亮）、
{self.mask}（板底，最暗）、
{tint}（铺铜阻焊，主体色）、
{self.copper}（裸铜，金属点缀）。
{ink}

【四色比例】{tint}至少占画面三成（人物与大面积色块用它）；
{self.silk}只用于皮肤、眼白、高光、浅色衣物，占一到三成，背景与大面积衣物不要用白；
{self.mask}只做板底与暗部，不超过四成；{self.copper}用于装饰、配件、高光，占半成到一成。

【背景】人物背后的背景必须用{self.mask}纯色板底，至少占画面一成五；
背景不要用{tint}或{self.silk}，否则人物会和背景糊成一片。

【皮肤】人物的皮肤（脸、手、腿）、眼白、牙齿必须用{self.silk}，不要染成其他颜色。

【线条必须粗】这是要印在电路板上的丝印图，最细的线不能细于画面宽度的百分之一。
所有主体轮廓都用很粗的{self.mask}线条。头发画成整块色块，不要一丝丝的细线；
不要画发丝、睫毛、衣纹这类细线。

【金色】{self.copper}只用于小配件、首饰、鞋包、高光，最多占画面一成，
不要金色边框，不要大面积金色花纹。

【构图】严格保留原图的构图、人物数量与姿态，满构图不要留白边框。
整幅画面从上到下都要撑满，不要出现大片空白的天空、地面或背景。
绝对不要画电路板走线、导线、焊盘、过孔、网格、网点、噪点、纹理；背景只能是干净的纯色块。

【保留】参考图里人物的发型剪影、姿态、主要服饰特征和构图关系。
不要画边框、水印、多余文字。
"""

    def _is_light_board(self) -> bool:
        lab = srgb_to_lab(np.array(_rgb(self.mask), dtype=np.float64)[None, None, :] / 255.0)[0, 0]
        return float(lab[0]) > 75.0


def _rgb(hexv: str) -> tuple[int, int, int]:
    v = hexv.lstrip("#")
    return (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16))


def _lab_to_hex(lab: np.ndarray) -> str:
    """Lab → sRGB（逆变换，够用的近似）。"""
    L = float(lab[0])
    fy = (L + 16.0) / 116.0
    fx = fy + float(lab[1]) / 500.0
    fz = fy - float(lab[2]) / 200.0

    def finv(t: float) -> float:
        return t ** 3 if t ** 3 > 0.008856 else (t - 16.0 / 116.0) / 7.787

    x = finv(fx) * 0.95047
    y = finv(fy)
    z = finv(fz) * 1.08883
    r = 3.2406 * x - 1.5372 * y - 0.4986 * z
    g = -0.9689 * x + 1.8758 * y + 0.0415 * z
    b = 0.0557 * x - 0.2040 * y + 1.0570 * z

    def gamma(v: float) -> float:
        v = max(0.0, min(1.0, v))
        return 1.055 * (v ** (1 / 2.4)) - 0.055 if v > 0.0031308 else 12.92 * v

    return "#{:02X}{:02X}{:02X}".format(
        round(gamma(r) * 255), round(gamma(g) * 255), round(gamma(b) * 255)
    )


# --------------------------------------------------------------------------
# 色号库
# --------------------------------------------------------------------------

CARD_PALETTES: dict[str, PcbPalette] = {
    "blue": PcbPalette(
        slug="blue", label="蓝阻焊",
        substrate="#AEAE67", copper="#E6BC4E", copper_mask="#0061BE", mask="#002B6B", silk="#FFFFFF",
        hint="蓝阻焊板：深蓝底 + 亮蓝铜面 + 白丝印，适合蓝发、水、天空、冷色画面。",
        source="card", note="色号取自实物色卡照片（存在色差）",
    ),
    "red": PcbPalette(
        slug="red", label="红阻焊",
        substrate="#AEAE67", copper="#E6BC4E", copper_mask="#E20306", mask="#9B0300", silk="#FFFFFF",
        hint="红阻焊板：暗红底 + 正红铜面 + 白丝印，适合热血、庆典、黑红画面。",
        source="card", note="色号取自实物色卡照片（存在色差）",
    ),
    "white": PcbPalette(
        slug="white", label="白阻焊",
        substrate="#AEAE67", copper="#E6BC4E", copper_mask="#F5F5F5", mask="#FFFFFF", silk="#000000",
        hint="白阻焊板：纯白底 + 浅灰白铜面 + 黑丝印，适合明亮、留白、极简画面。",
        source="card", note="色号取自实物色卡照片（存在色差）",
    ),
    "black": PcbPalette(
        slug="black", label="黑阻焊",
        substrate="#AEAE67", copper="#E6BC4E", copper_mask="#000000", mask="#111111", silk="#FFFFFF",
        hint="黑阻焊板：近黑底 + 纯黑铜面 + 白丝印，适合黑白、冷峻、极简画面。",
        source="card", note="色号取自实物色卡照片（存在色差）；铜面与板底几乎同色，靠丝印出形",
    ),
    "purple": PcbPalette(
        slug="purple", label="紫阻焊",
        substrate="#AEAE67", copper="#E6BC4E", copper_mask="#80095A", mask="#1A001F", silk="#FFFFFF",
        hint="紫阻焊板：深紫近黑底 + 紫红铜面 + 白丝印，适合暗色、华丽、夜景画面。",
        source="card", note="色号取自实物色卡照片（存在色差）",
    ),
}

#: 之前为单张调色自拟的近似色系（不是实物色卡），保留用于复跑旧成品。
LEGACY_PALETTES: dict[str, PcbPalette] = {
    "violet": PcbPalette("violet", "暗夜紫", "#1A1024", "#D9A43B", "#5E3A8A", "#1A1024", "#E8E6F0",
                          "暗夜紫板（自拟）：深紫阻焊 + 金色，适合夜景、舞台、梦幻。", "estimated"),
    "green": PcbPalette("green", "苔绿", "#0F2018", "#D9A43B", "#2E8B57", "#0F2018", "#F2F5E9",
                        "苔绿板（自拟）：绿色阻焊 + 金色，适合自然、户外。", "estimated"),
    "cyan": PcbPalette("cyan", "青瓷", "#102A2A", "#E0B04A", "#2AA198", "#102A2A", "#EAF6F4",
                       "青瓷板（自拟）：青绿阻焊 + 金色，适合清爽、水色。", "estimated"),
    "pink": PcbPalette("pink", "樱粉", "#3A1F2A", "#E8C05A", "#D98BA8", "#3A1F2A", "#FFF6F8",
                       "樱粉板（自拟）：粉色阻焊 + 浅金，适合甜美、少女。", "estimated"),
    "orange": PcbPalette("orange", "暖橙", "#2A1508", "#F0D080", "#D2691E", "#2A1508", "#FFF3E8",
                         "暖橙板（自拟）：橙色阻焊 + 亮金，适合暖阳、秋色。", "estimated"),
    "sand": PcbPalette("sand", "砂金", "#241608", "#F2D47A", "#B5762F", "#241608", "#FFF6E0",
                       "砂金板（自拟）：古铜金阻焊 + 亮金，适合黄昏、复古。", "estimated"),
}

#: 兼容旧版脚本里的 11 个 slug（violet/green/... 已列在上面）
LEGACY_PALETTES |= {
    "purple_legacy": PcbPalette("purple_legacy", "紫罗兰（旧）", "#292333", "#D9A43B", "#A34A82", "#292333", "#F5F3ED",
                                "旧版紫罗兰（自拟，与色卡无关）", "estimated"),
}


def default_palettes() -> dict[str, PcbPalette]:
    return {**CARD_PALETTES, **LEGACY_PALETTES}


class PaletteConflict(RuntimeError):
    """色号库 revision 不匹配（并发修改）。"""


def _now() -> str:
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")


def _atomic_write(path: Path, text: str) -> None:
    """临时文件 + 替换，避免写到一半损坏。"""
    import os
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@dataclass
class PaletteLibrary:
    """可编辑的色号库（版本化 JSON，与插件共用同一份文件）。"""

    path: Path
    palettes: dict[str, PcbPalette] = field(default_factory=default_palettes)
    revision: int = 0
    updated_at: str = ""
    migrated: bool = False

    @classmethod
    def load(cls, path: Path | str | None = None, *, create: bool = True) -> "PaletteLibrary":
        target = Path(path) if path else DEFAULT_LIBRARY
        if target.exists():
            raw = json.loads(target.read_text(encoding="utf-8"))
            lib = cls(
                path=target,
                revision=int(raw.get("revision") or 0),
                updated_at=str(raw.get("updated_at") or ""),
            )
            entries = raw.get("palettes") or []
            if isinstance(entries, list):
                for item in entries:
                    if not isinstance(item, dict):
                        continue
                    slug = str(item.get("slug") or "")
                    if slug:
                        lib.palettes[slug] = PcbPalette.from_dict(slug, item)
            else:  # 旧格式：{slug: {...}}
                for slug, item in entries.items():
                    lib.palettes[slug] = PcbPalette.from_dict(str(slug), item)
                lib.migrated = True
            if lib.migrated and create:
                lib.save()
        else:
            lib = cls(path=target)
            if create:
                lib.save()
        return lib

    def snapshot(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "revision": self.revision,
            "updated_at": self.updated_at,
            "fields": list(FIELDS),
            "field_labels": dict(FIELD_LABELS),
            "palettes": [{"slug": slug, **p.to_dict()} for slug, p in self.palettes.items()],
        }

    def save(self, *, expected_revision: int | None = None) -> None:
        if expected_revision is not None and expected_revision != self.revision:
            raise PaletteConflict(
                f"色号库已被修改（当前 revision={self.revision}，请求={expected_revision}），请刷新后重试"
            )
        self.revision += 1
        self.updated_at = _now()
        payload = {
            **self.snapshot(),
            "note": "PCB 色号库：色号取样自实物色卡照片，与实物存在色差（光照/阻焊厚度/屏幕都会影响），仅作近似参考。",
        }
        _atomic_write(self.path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        # 重读校验，确认写出的仍是合法 JSON
        json.loads(self.path.read_text(encoding="utf-8"))
        self.migrated = False

    def get(self, name: str) -> PcbPalette:
        if name in self.palettes:
            return self.palettes[name]
        for p in self.palettes.values():
            if p.label == name:
                return p
        raise KeyError(f"色号库里没有 {name!r}，可用：{', '.join(sorted(self.palettes))}")

    def set_color(self, name: str, field_name: str, value: str, *, expected_revision: int | None = None) -> PcbPalette:
        palette = self.get(name)
        if field_name not in FIELDS:
            raise KeyError(f"未知颜色字段 {field_name!r}，可选：{', '.join(FIELDS)}")
        updated = palette.with_color(field_name, value)
        self.palettes[updated.slug] = updated
        self.save(expected_revision=expected_revision)
        return updated

    def add(self, palette: PcbPalette, *, overwrite: bool = False, expected_revision: int | None = None) -> None:
        slug = palette.slug.strip()
        if not slug or not slug.replace("-", "").replace("_", "").isalnum():
            raise ValueError(f"slug 只能用字母数字和 -_：{slug!r}")
        if slug in self.palettes and not overwrite:
            raise ValueError(f"色系 {slug!r} 已存在（加 --overwrite 覆盖）")
        self.palettes[slug] = palette
        self.save(expected_revision=expected_revision)

    def remove(self, name: str, *, expected_revision: int | None = None) -> None:
        palette = self.get(name)
        del self.palettes[palette.slug]
        self.save(expected_revision=expected_revision)

    def sorted(self, *, include_estimated: bool = True) -> list[PcbPalette]:
        items = [p for p in self.palettes.values() if include_estimated or p.source == "card"]
        return sorted(items, key=lambda p: (p.source != "card", p.slug))


# --------------------------------------------------------------------------
# 色卡预览
# --------------------------------------------------------------------------

def preview_image(palettes: Iterable[PcbPalette], *, width: int = 1000, bar_h: int = 120) -> Image.Image:
    items = list(palettes)
    row_h = bar_h + 34
    canvas = Image.new("RGB", (width, row_h * len(items) + 16), (246, 246, 246))
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 14)
        font_small = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 11)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
        font_small = font
    bar_w = width // len(FIELDS)
    for r, p in enumerate(items):
        y = 8 + r * row_h
        draw.text((10, y), f"{p.slug} · {p.label}", fill=(20, 20, 20), font=font)
        for c, name in enumerate(FIELDS):
            x = c * bar_w
            draw.rectangle([x, y + 22, x + bar_w - 2, y + 22 + bar_h], fill=_rgb(p.color(name)))
            draw.text((x + 6, y + 26), f"{FIELD_LABELS[name]} {p.color(name)}",
                      fill=(0, 0, 0) if _light(p.color(name)) else (255, 255, 255), font=font_small)
    return canvas


def _light(hexv: str) -> bool:
    r, g, b = _rgb(hexv)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 140
