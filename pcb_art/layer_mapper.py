"""视觉图层 → 制造语义的映射。

职责只有三件事，但每件都不许含糊：

1. **从量化标签建视觉层蒙版**（``build_layer_masks``）。
   尺寸不一致时用**最近邻**缩放 —— 布尔蒙版一旦被双线性/面积插值处理，
   边缘就会出现 0~255 之间的中间值，再阈值化就成了"随机增删一圈像素"的
   锯齿，属于制造隐患而不是审美问题（见 :func:`resize_mask_u8` 的说明）。

2. **消解重叠**（``enforce_negative_space``）。
   量化/形态学之后可能出现同一像素被两层同时认领。PCB 上"一个像素"只能
   是一种物理状态，所以按 丝印 > 金 > 紫 的优先级裁决，低优先级的像素被
   让出。**高优先级不因为低优先级而扩边**——我们只"减"不"加"，避免无中生有。

3. **合并制造层**（``merge_manufacturing``）。
   只有两个制造层：``top_silkscreen`` ← white；``top_copper`` ← gold ∪ red_purple。
   物理上丝印是**印在铜上面**的，所以这两层可以重叠，**绝对不能互相挖空**；
   挖空会造成"丝印位置铜被蚀掉"，板子直接废。

``check_consistency`` 是这一层的看门人：任何"制造层被谁悄悄改了一条线"
的情况都要能被抓出来（例如 top_copper 不等于 gold ∪ red_purple）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import cv2
import numpy as np

from . import layer_specs
from .errors import PipelineError

logger = logging.getLogger(__name__)

#: 重叠消解优先级（高 → 低）。丝印在最上，其次露铜，最后阻焊下的铜。
OVERLAP_PRIORITY: tuple[str, ...] = ("white", "gold", "red_purple")

#: 量化器用 -1 表示"未归类"。
UNCLASSIFIED: int = -1


# --------------------------------------------------------------------------
# 结果
# --------------------------------------------------------------------------


@dataclass
class LayerMasks:
    """一次映射的全部产物。"""

    #: 键 = layer_specs 的视觉键（white/gold/red_purple/black_purple）
    visual: dict[str, np.ndarray]
    #: 键 = layer_specs.MANUFACTURING_SPECS 的键（top_silkscreen/top_copper）
    manufacturing: dict[str, np.ndarray]
    #: 人读的处理说明（中文），pipeline 会原样写进日志/manifest
    notes: dict[str, str] = field(default_factory=dict)


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------


def _as_mask(mask: np.ndarray, *, what: str = "蒙版") -> np.ndarray:
    """规整成二维 bool 数组，拒绝非二维输入。"""
    arr = np.asarray(mask)
    if arr.ndim != 2:
        raise PipelineError(f"{what}必须是二维 (H,W) 数组，收到 shape={arr.shape}")
    if arr.dtype != np.bool_:
        arr = arr.astype(bool)
    return arr


def _board_px(config) -> tuple[int, int] | None:
    """从 Config 或 PipelineOptions 里取画布像素尺寸 (宽, 高)。"""
    if config is None:
        return None
    board = getattr(config, "board", None)
    if board is not None:
        w = getattr(board, "width_px", None)
        h = getattr(board, "height_px", None)
    else:
        w = getattr(config, "width_px", None)
        h = getattr(config, "height_px", None)
    if w is None or h is None:
        return None
    return int(w), int(h)


def _as_hw(pair: tuple[int, int] | list[int] | None, board_wh: tuple[int, int] | None) -> tuple[int, int]:
    """把外部给的尺寸对归一化成 ``(高, 宽)``。

    约定：``target_px`` / ``imagenet_px`` 默认按 ``(高, 宽)``（与
    ``pipeline`` 的 ``(H, W)`` 传参一致）；但如果它正好等于板子的
    ``(宽, 高)``，就按 ``(宽, 高)`` 解释。两种写法都收，避免调用方
    因为行列顺序写反把整张图转置 —— 转置后的蒙版和铜层是完全错误的
    几何，而且肉眼很难发现。
    """
    if pair is None:
        raise PipelineError("尺寸参数不能为空")
    a, b = int(pair[0]), int(pair[1])
    if a <= 0 or b <= 0:
        raise PipelineError(f"尺寸参数必须是正数，收到 {pair!r}")
    if board_wh is not None:
        bw, bh = board_wh
        if (a, b) == (bw, bh):
            return (bh, bw)          # 给的是 (宽, 高)
        if (a, b) == (bh, bw):
            return (a, b)            # 已经是 (高, 宽)
    return (a, b)


def resize_mask_u8(mask: np.ndarray, target_hw: tuple[int, int]) -> np.ndarray:
    """最近邻缩放布尔蒙版，返回 uint8（只有 0 / 255 两个值）。

    为什么必须是最近邻：这类蒙版是**布尔几何**，不是照片。

    反例（双线性的具体后果）：一个 450×900 的蒙版里有一根 1px 宽的斜线，
    用 ``INTER_LINEAR`` 缩到 638×1016，缩放比例 1.4178/1.1289 不是整数，
    每个目标像素都是 2×2 邻域的加权平均，斜线两侧立刻出现 90~170 的灰值；
    再按 ``>127`` 二值化，灰值大于阈值的像素被"凭空加进"蒙版 ——
    等于沿着所有边缘随机加了一圈毛刺（300dpi 下每层上千个 1~2px 的孤立点），
    板上表现为毛边、短路风险与 DRC 报错。面积插值（INTER_AREA）同理，
    只是模糊得更厉害。最近邻则严格是"挑一个源像素"，输出值域只有 {0,255}，
    几何边界是源图的真实边界。
    """
    arr = _as_mask(mask)
    h, w = int(target_hw[0]), int(target_hw[1])
    if h <= 0 or w <= 0:
        raise PipelineError(f"目标尺寸必须是正数，收到 {(h, w)}")
    if arr.shape == (h, w):
        return np.where(arr, np.uint8(255), np.uint8(0))
    src_u8 = np.where(arr, np.uint8(255), np.uint8(0))
    # 注意 cv2.resize 的 dsize 是 (宽, 高)，与 numpy 的 (行, 列) 相反
    return cv2.resize(src_u8, (w, h), interpolation=cv2.INTER_NEAREST)


def resize_mask(mask: np.ndarray, target_hw: tuple[int, int]) -> np.ndarray:
    """最近邻缩放布尔蒙版，返回 bool。"""
    return resize_mask_u8(mask, target_hw) > 127


def resize_labels(labels: np.ndarray, target_hw: tuple[int, int]) -> np.ndarray:
    """最近邻缩放整型标签图（标签值必须原样保留，不能出现新类别）。"""
    arr = np.asarray(labels)
    if arr.ndim != 2:
        raise PipelineError(f"标签图必须是二维 (H,W) 数组，收到 shape={arr.shape}")
    if not np.issubdtype(arr.dtype, np.integer):
        raise PipelineError(f"标签图必须是整型，收到 dtype={arr.dtype}（浮点标签会引入不存在的类别）")
    h, w = int(target_hw[0]), int(target_hw[1])
    if h <= 0 or w <= 0:
        raise PipelineError(f"目标尺寸必须是正数，收到 {(h, w)}")
    if arr.shape == (h, w):
        return arr.copy()
    return cv2.resize(arr, (w, h), interpolation=cv2.INTER_NEAREST)


def _name_to_key(index_to_name: list[str]) -> tuple[dict[int, str], list[str]]:
    """把量化器的 ``index → 名字`` 映射成 ``index → layer_specs 键``。

    兼容三种写法：调色板键（``gold``）、产物名（``gold_exposed_copper``）、
    以及大小写/连字符差异。认不出的名字会被收集返回，由调用方记进 notes。
    """
    by_name: dict[str, str] = {}
    for key, spec in layer_specs.LAYER_SPECS.items():
        by_name[key] = key
        by_name[spec.name] = key
    out: dict[int, str] = {}
    unknown: list[str] = []
    for idx, raw in enumerate(index_to_name):
        norm = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
        key = by_name.get(norm)
        if key is None:
            unknown.append(str(raw))
            continue
        if idx in out and out[idx] != key:  # pragma: no cover - 索引唯一，理论不可达
            logger.warning("量化索引 %d 被映射到多个图层，保留第一次的 %s", idx, out[idx])
            continue
        out[idx] = key
    return out, unknown


# --------------------------------------------------------------------------
# 建蒙版
# --------------------------------------------------------------------------


def build_layer_masks(
    labels: np.ndarray,
    index_to_name: list[str],
    *,
    config=None,
    imagenet_px: tuple[int, int] | None = None,
    target_px: tuple[int, int] | None = None,
) -> LayerMasks:
    """把量化标签图转成四层视觉蒙版（+ 两个制造层 + 处理说明）。

    参数
    ----
    labels : np.ndarray
        ``(H,W)`` 整型标签，``-1`` 表示未归类。
    index_to_name : list[str]
        标签值 → 颜色名/图层键。
    config : Config | pipeline.PipelineOptions | None
        只用来取画布像素尺寸（缺省 ``target_px`` 时）与 min_feature 之类的信息。
    imagenet_px : tuple[int,int] | None
        输入图尺寸 ``(高, 宽)``，仅用于记录缩放比例与非等比缩放告警。
    target_px : tuple[int,int] | None
        目标画布 ``(高, 宽)``；缺省时取板型画布。

    缩放一律最近邻（:func:`resize_labels`），绝不允许插值出灰边。

    关于 ``-1``（未归类）与未知分类像素：一律归入 ``black_purple``（负空间）。
    理由是"宁可少一层材料，不要多一层材料"—— 未归类像素多出现在抗锯齿
    边缘与杂色处，若把它判给铜或丝印，等于凭空造出孤立铜/油墨点，
    是最容易导致短路与 DRC 报错的方向；判给负空间只是少一点墨，
    且负空间本身不落层。
    """
    arr = np.asarray(labels)
    if arr.ndim != 2:
        raise PipelineError(f"标签图必须是二维 (H,W) 数组，收到 shape={arr.shape}")
    if not np.issubdtype(arr.dtype, np.integer):
        raise PipelineError(f"标签图必须是整型，收到 dtype={arr.dtype}")

    notes: dict[str, str] = {}
    board_wh = _board_px(config)

    target_hw: tuple[int, int] | None = None
    if target_px is not None:
        target_hw = _as_hw(target_px, board_wh)
    elif board_wh is not None:
        target_hw = (board_wh[1], board_wh[0])

    src_h, src_w = int(arr.shape[0]), int(arr.shape[1])
    if target_hw is not None and (src_h, src_w) != target_hw:
        arr = resize_labels(arr, target_hw)
        notes["scale"] = (
            f"标签图 {src_w}×{src_h} → 画布 {target_hw[1]}×{target_hw[0]}，"
            f"最近邻缩放（无插值、不产生中间值像素）。"
        )
        logger.info("标签图按最近邻缩放到画布：%s", notes["scale"])

    if imagenet_px is not None:
        img_hw = _as_hw(imagenet_px, board_wh)
        if target_hw is not None and img_hw != target_hw:
            sx = target_hw[1] / img_hw[1]
            sy = target_hw[0] / img_hw[0]
            if abs(sx / sy - 1.0) > 0.02:
                notes["aspect"] = (
                    f"非等比缩放：x ×{sx:.4f} / y ×{sy:.4f}（相差 {abs(sx / sy - 1) * 100:.1f}%），"
                    f"圆会被拉成椭圆。画布尺寸由板型决定，这是 cover/contain 适配的必然结果。"
                )

    index_map, unknown = _name_to_key(index_to_name)
    if unknown:
        notes["unknown_classes"] = (
            f"这些量化分类名不在 layer_specs 中，已忽略：{unknown}；"
            f"对应像素按未归类处理（见 unclassified 说明）。"
        )
        logger.warning("未知量化分类名：%s", unknown)

    # ---- 逐层取像素 ----
    h, w = int(arr.shape[0]), int(arr.shape[1])
    visual: dict[str, np.ndarray] = {}
    for key in layer_specs.VISUAL_ORDER:
        indices = [idx for idx, k in index_map.items() if k == key]
        if indices:
            mask = np.isin(arr, np.asarray(indices, dtype=arr.dtype))
        else:
            mask = np.zeros((h, w), dtype=bool)
        visual[key] = mask

    # ---- 未归类 / 未知分类 → 负空间 ----
    covered = (
        visual["white"] | visual["gold"] | visual["red_purple"] | visual["black_purple"]
        | visual.get("substrate", np.zeros((h, w), dtype=bool))
    )
    uncovered = ~covered
    n_uncovered = int(np.count_nonzero(uncovered))
    if n_uncovered:
        n_unclassified = int(np.count_nonzero(arr == UNCLASSIFIED))
        visual["black_purple"] = visual["black_purple"] | uncovered
        notes["unclassified"] = (
            f"未归类/未知分类像素 {n_uncovered} 个（其中 -1 未归类 {n_unclassified} 个，"
            f"占 {n_uncovered / float(h * w) * 100:.2f}%）全部归入 black_purple（负空间）："
            f"宁少一层材料，不多一层铜/丝印。"
        )

    # 空层判定放在"未归类归入负空间"之后，避免把刚被填满的层误报成空
    empty = [key for key in layer_specs.VISUAL_ORDER if not visual[key].any()]
    if empty:
        notes["empty_layers"] = f"这些颜色在量化结果里一个像素都没有（蒙版为空）：{empty}"

    # ---- 消解重叠 + 合并制造层 ----
    before = {k: int(v.sum()) for k, v in visual.items()}
    visual = enforce_negative_space(visual)
    dropped = {k: before[k] - int(visual[k].sum()) for k in layer_specs.VISUAL_ORDER}
    dropped = {k: v for k, v in dropped.items() if v}
    if dropped:
        notes["priority"] = (
            f"重叠像素已按 丝印 > 金 > 紫 优先级消解，各层让出像素数：{dropped}"
        )

    manufacturing = merge_manufacturing(visual)
    notes["manufacturing"] = (
        "top_silkscreen ← white；top_copper ← gold ∪ red_purple；"
        "两制造层允许重叠（丝印盖铜是正常工艺），未互相挖空。"
    )

    return LayerMasks(visual=visual, manufacturing=manufacturing, notes=notes)


# --------------------------------------------------------------------------
# 重叠消解
# --------------------------------------------------------------------------


def enforce_negative_space(visual: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """保证 ``white/gold/red_purple`` 三层互斥，返回修好的**副本**。

    裁决顺序固定为 ``OVERLAP_PRIORITY``：丝印 > 金 > 紫。
    负空间层则从三层里"让出"已被认领的像素（它是补集语义）。

    只减不加：这里不会因为某层让出像素就把邻居扩边，因为"补一圈"会改变
    图形轮廓（等于做了形态学膨胀），既不可解释也无法复核。
    重复调用结果不变（幂等），可以当断言用。
    """
    if not visual:
        raise PipelineError("视觉层字典为空，无法消解重叠。")

    masks: dict[str, np.ndarray] = {}
    shape: tuple[int, int] | None = None
    for key, value in visual.items():
        arr = _as_mask(value, what=f"视觉层 {key} ")
        if shape is None:
            shape = arr.shape
        elif arr.shape != shape:
            raise PipelineError(
                f"视觉层 {key} 的尺寸 {arr.shape} 与其他层 {shape} 不一致，"
                f"无法做逐像素裁决（所有层必须共用同一画布）。"
            )
        masks[key] = arr
    if shape is None:  # pragma: no cover - 上面已排除空字典
        raise PipelineError("视觉层字典为空，无法消解重叠。")

    zero = np.zeros(shape, dtype=bool)
    white = masks.get("white", zero)
    gold = masks.get("gold", zero)
    red = masks.get("red_purple", zero)
    black = masks.get("black_purple", zero)
    #: 基材也是"无墨"的负空间，但它优先于 black_purple（开窗盖在阻焊上）
    substrate = masks.get("substrate", zero)

    white_out = white
    gold_out = gold & ~white_out
    red_out = red & ~(white_out | gold_out)
    covered = white_out | gold_out | red_out
    substrate_out = substrate & ~covered
    black_out = black & ~(covered | substrate_out)

    resolved = int(white.sum() + gold.sum() + red.sum() + black.sum()) - int(
        white_out.sum() + gold_out.sum() + red_out.sum() + black_out.sum()
    )
    if resolved > 0:
        logger.info("重叠像素 %d 个已按 丝印>金>紫 消解", resolved)

    out: dict[str, np.ndarray] = {
        "white": white_out.copy(),
        "gold": gold_out.copy(),
        "red_purple": red_out.copy(),
        "black_purple": black_out.copy(),
        "substrate": substrate_out.copy(),
    }
    # VISUAL_ORDER 是下游遍历的依据，缺键必须补空而不是漏掉（pipeline 会按
    # 顺序逐个取 mask；缺键会让那一层直接消失，而且不报错）。
    for key in layer_specs.VISUAL_ORDER:
        if key not in out:
            out[key] = zero.copy()
    # 不认识的键原样保留（只布尔化），避免上游扩展字段时被静默丢弃
    for key, value in masks.items():
        if key not in out:
            out[key] = value.copy()
    return out


# --------------------------------------------------------------------------
# 合并制造层
# --------------------------------------------------------------------------


def merge_manufacturing(visual: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """视觉层 → 两个制造层：white → 丝印；gold ∪ red_purple → 铜。

    **不做互相挖空**：丝印本来就印在铜上，把丝印像素从铜层里挖掉会变成
    "油墨下面是蚀空的基材"，是真实废板的原因。同理也不从丝印里挖铜。

    返回的键严格等于 ``layer_specs.MANUFACTURING_SPECS`` 的键（测试断言）。
    """
    masks: dict[str, np.ndarray] = {}
    shape: tuple[int, int] | None = None
    for key, value in visual.items():
        arr = _as_mask(value, what=f"视觉层 {key} ")
        if shape is None:
            shape = arr.shape
        elif arr.shape != shape:
            raise PipelineError(
                f"视觉层 {key} 的尺寸 {arr.shape} 与其他层 {shape} 不一致，无法合并制造层。"
            )
        masks[key] = arr
    if shape is None:
        raise PipelineError("视觉层字典为空，无法合并制造层。")

    out: dict[str, np.ndarray] = {}
    for key, spec in layer_specs.MANUFACTURING_SPECS.items():
        missing = [src for src in spec.source_layers if src not in masks]
        if missing:
            raise PipelineError(
                f"制造层 {key} 缺少视觉源 {missing}；"
                f"应包含 {sorted(spec.source_layers)}，收到 {sorted(masks)}。"
            )
        acc = np.zeros(shape, dtype=bool)
        for src in spec.source_layers:
            acc = acc | masks[src]
        out[key] = acc
    return out


# --------------------------------------------------------------------------
# 一致性检查
# --------------------------------------------------------------------------


def check_consistency(
    visual: dict[str, np.ndarray], manufacturing: dict[str, np.ndarray]
) -> list[str]:
    """检查视觉层与制造层是否自洽，返回问题列表（空列表 = 一致）。

    抓的典型错误：

    * ``top_copper`` 被人为改成 ``gold`` 或 ``gold | red_purple | 一条线``；
    * ``top_silkscreen`` 不等于 ``white``；
    * 制造层字典少了/多了键（例如按方案原文的"四色四层"错误地加了
      ``purple_top_art`` 层）；
    * 视觉三层互相重叠（没走 ``enforce_negative_space``）；
    * dtype 不是 bool（中间值说明某处做了插值或加权）。
    """
    problems: list[str] = []

    expected_mfg = set(layer_specs.MANUFACTURING_SPECS)
    got_mfg = set(manufacturing)
    missing_mfg = sorted(expected_mfg - got_mfg)
    extra_mfg = sorted(got_mfg - expected_mfg)
    if missing_mfg:
        problems.append(f"制造层缺少：{missing_mfg}（应由 layer_specs.MANUFACTURING_SPECS 决定）")
    if extra_mfg:
        problems.append(f"制造层多出未定义的层：{extra_mfg}（制造层只有 top_silkscreen / top_copper）")

    for spec in layer_specs.MANUFACTURING_SPECS.values():
        missing_src = [s for s in spec.source_layers if s not in visual]
        if missing_src:
            problems.append(f"视觉层缺少 {missing_src}，无法核对制造层 {spec.key}")

    # dtype / shape
    ref_shape: tuple[int, int] | None = None
    for group, masks in (("视觉层", visual), ("制造层", manufacturing)):
        for key, value in masks.items():
            arr = np.asarray(value)
            if arr.ndim != 2:
                problems.append(f"{group} {key} 不是二维数组（shape={arr.shape}）")
                continue
            if arr.dtype != np.bool_:
                problems.append(
                    f"{group} {key} 的 dtype 是 {arr.dtype}，必须是 bool："
                    f"出现中间值说明某处做了插值/加权，布尔几何不允许"
                )
            if ref_shape is None:
                ref_shape = arr.shape
            elif arr.shape != ref_shape:
                problems.append(f"{group} {key} 尺寸 {arr.shape} 与画布 {ref_shape} 不一致")

    if problems:
        return problems

    # 逐像素等价
    white = visual["white"]
    gold = visual["gold"]
    red = visual["red_purple"]
    black = visual["black_purple"]

    silk = manufacturing.get("top_silkscreen")
    if silk is not None and not np.array_equal(silk, white):
        problems.append(
            f"top_silkscreen 与 white 不一致：差异 {int(np.count_nonzero(silk ^ white))} 像素"
            f"（丝印层必须严格等于白色蒙版）"
        )
    copper_expected = gold | red
    copper = manufacturing.get("top_copper")
    if copper is not None and not np.array_equal(copper, copper_expected):
        problems.append(
            f"top_copper 与 gold ∪ red_purple 不一致："
            f"多 {int(np.count_nonzero(copper & ~copper_expected))} 像素、"
            f"少 {int(np.count_nonzero(copper_expected & ~copper))} 像素"
        )

    pairs = [("white", "gold"), ("white", "red_purple"), ("gold", "red_purple")]
    for a, b in pairs:
        overlap = int(np.count_nonzero(visual[a] & visual[b]))
        if overlap:
            problems.append(f"视觉层 {a} 与 {b} 重叠 {overlap} 像素（应互斥）")
    for a in OVERLAP_PRIORITY:
        overlap = int(np.count_nonzero(visual[a] & black))
        if overlap:
            problems.append(f"视觉层 {a} 与负空间 black_purple 重叠 {overlap} 像素（负空间应是补集）")

    if not manufacturing["top_silkscreen"].any() and not manufacturing["top_copper"].any():
        problems.append("两个制造层都是空的：没有任何可生产几何，检查调色板与量化结果")

    return problems


__all__ = [
    "OVERLAP_PRIORITY",
    "LayerMasks",
    "build_layer_masks",
    "check_consistency",
    "enforce_negative_space",
    "merge_manufacturing",
    "resize_labels",
    "resize_mask",
    "resize_mask_u8",
]
