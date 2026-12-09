"""图层语义定义（纯数据，无逻辑）。

这里定义两级图层，是整条流水线的语义基准：

**视觉层 (artwork)** —— 方案要求的四类产物，供人审阅、供 manifest 记录。
**制造层 (manufacturing)** —— 真正能落到 PCB 上的几何。

两者不是一对一。PCB 的"颜色"由**铜的有无**和**阻焊开窗**两个物理量决定，
而不是颜料：

* 白色 = 顶层丝印（有油墨）
* 金色 = 有铜 + 阻焊开窗（露铜）
* 紫色 = 有铜 + 阻焊覆盖（阻焊色由板厂决定，不是我们能画出来的颜色）
* 深紫 = 无铜（基材）

因此 ``gold_exposed_copper`` 与 ``purple_top_art`` 在制造上**同属顶层铜**，
合并成一个铜层几何；它们的视觉差异只能由阻焊开窗表达。
而 ``easyeda-agent`` v1.20.0 没有阻焊开窗（solder mask aperture）的 typed
action（见 docs/EDA-FINDINGS.md），所以"露铜/覆盖"的区分当前**不可自动实现**，
必须在 manifest 里如实标注，由人决定是否在 EDA 里手工补开窗。

把这一点写死在代码里，是为了防止"四色直接对四层"这种会烧板子的天真映射。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class LayerSpec:
    """一个视觉图层的完整定义。"""

    key: str                    # 调色板键 / 视觉键
    name: str                   # 产物文件名前缀
    kind: str                   # silkscreen | copper | negative
    color: str                  # 设计用色（不是制造色）
    role: str                   # 人读的视觉语义
    manufacturing: str | None   # 目标制造层名；None = 不落层
    layer_id: int | None        # EasyEDA 层编号
    action: str | None          # 执行用的 typed action / CLI
    supported: bool             # 当前工具链是否真能自动完成
    notes: str = ""
    #: 该视觉层参与合并到哪个制造层（多个视觉层可指向同一制造层）
    merges_into: str | None = None
    #: 形态学处理类别，交给 mask_processor.clean_mask
    morphology: str = "generic"


@dataclass(frozen=True)
class ManufacturingSpec:
    """一个制造层的定义。由若干视觉层合并而来。"""

    key: str
    target: str                 # TOP_SILKSCREEN / TOP_COPPER / ...
    layer_id: int
    action: str
    source_layers: tuple[str, ...]
    #: 每个连通块要一次调用（fill.create 一次只吃一个多边形）
    one_call_per_polygon: bool
    supported: bool
    notes: str = ""


# --------------------------------------------------------------------------
# 视觉层
# --------------------------------------------------------------------------

LAYER_SPECS: dict[str, LayerSpec] = {
    "white": LayerSpec(
        key="white",
        name="white_silkscreen",
        kind="silkscreen",
        color="#F5F3ED",
        role="白色丝印：文字、轮廓线、装饰细节",
        manufacturing="TOP_SILKSCREEN",
        layer_id=3,
        action="pcb.silk.import_svg",
        supported=True,
        merges_into="top_silkscreen",
        morphology="silkscreen",
        notes="顶层丝印。SVG 作为单个填充图形导入（eda.pcb_PrimitiveImage），"
              "even-odd 规则处理孔洞；stroke 不描边。",
    ),
    "gold": LayerSpec(
        key="gold",
        name="gold_exposed_copper",
        kind="copper",
        color="#D9A43B",
        role="金色裸铜：需要露铜的装饰与高光",
        manufacturing="TOP_COPPER",
        layer_id=1,
        action="pcb.fill.create",
        supported=True,
        merges_into="top_copper",
        morphology="copper",
        notes="露铜在物理上 = 顶层铜 + 阻焊开窗。铜几何可以自动画；"
              "阻焊开窗当前工具链无接口，本层产出的是「铜」，不含开窗。"
              "是否真的露铜需人工在 EDA 阻焊层处理或由板厂规则决定。",
    ),
    "red_purple": LayerSpec(
        key="red_purple",
        name="purple_top_art",
        kind="copper",
        color="#A34A82",
        role="紫色主体艺术区：阻焊覆盖下的铜",
        manufacturing="TOP_COPPER",
        layer_id=1,
        action="pcb.fill.create",
        supported=True,
        merges_into="top_copper",
        morphology="copper",
        notes="紫色是阻焊层的颜色（板厂选项），不是可绘制的几何。本层产出顶层铜，"
              "在阻焊覆盖下视觉上呈板子的阻焊色。",
    ),
    "black_purple": LayerSpec(
        key="black_purple",
        name="dark_purple_negative",
        kind="negative",
        color="#292333",
        role="深紫负空间：无铜区域、背景",
        manufacturing=None,
        layer_id=None,
        action=None,
        supported=False,
        merges_into=None,
        morphology="negative",
        notes="负空间不落层。它是布尔运算依据：由它反推铜层挖空与丝印留白。",
    ),
    "substrate": LayerSpec(
        key="substrate",
        name="substrate_exposed",
        kind="negative",
        color="#AEAE67",
        role="基材：阻焊开窗但未铺铜时露出的板料（橄榄绿 FR4）",
        manufacturing=None,
        layer_id=None,
        action=None,
        supported=False,
        merges_into=None,
        morphology="negative",
        notes="物理上 = 无铜 + 阻焊开窗。开窗当前工具链无接口，所以本层**只作"
              "视觉层与分层产物**，不落任何制造层；它的像素从负空间里让出来，"
              "与 black_purple 互斥。",
    ),
}

#: 视觉层输出顺序（也是 manifest.layers 的顺序）
VISUAL_ORDER: tuple[str, ...] = ("white", "gold", "red_purple", "black_purple", "substrate")


# --------------------------------------------------------------------------
# 制造层
# --------------------------------------------------------------------------

MANUFACTURING_SPECS: dict[str, ManufacturingSpec] = {
    "top_silkscreen": ManufacturingSpec(
        key="top_silkscreen",
        target="TOP_SILKSCREEN",
        layer_id=3,
        action="pcb.silk.import_svg",
        source_layers=("white",),
        one_call_per_polygon=False,
        supported=True,
        notes="整层一个 SVG、一次导入。even-odd 填充，单位 mil，"
              "坐标 (x,y) 是图形左上角。",
    ),
    "top_copper": ManufacturingSpec(
        key="top_copper",
        target="TOP_COPPER",
        layer_id=1,
        action="pcb.fill.create",
        source_layers=("gold", "red_purple"),
        one_call_per_polygon=True,
        supported=True,
        notes="金色与紫色同为「有铜」，合并后按连通块逐个 fill.create"
              "（单次只接受一个多边形）。静态铜，不 reflow。"
              "无网铜会触发 DRC netless 提示，属预期。"
              "阻焊开窗无法自动完成，需人工处理。",
    ),
}


def spec_by_name(name: str) -> LayerSpec:
    for spec in LAYER_SPECS.values():
        if spec.name == name:
            return spec
    raise KeyError(f"未知图层名 {name!r}，可用：{sorted(s.name for s in LAYER_SPECS.values())}")


def visual_specs() -> list[LayerSpec]:
    return [LAYER_SPECS[k] for k in VISUAL_ORDER]


def manufacturing_specs() -> list[ManufacturingSpec]:
    return list(MANUFACTURING_SPECS.values())
