"""五色识色：从生成稿里识别 5 个色区，并映射到 5 个板层语义位。

2026-12-18 起，生图提示词不再规定具体色号，只要求「严格五色，颜色自选」。
于是生成稿的五种颜色是模型自己选的，不能再拿固定色号去直接量化。这里负责：

1. 用确定性的 Lab k-means 从生成稿里找出 5 个主色区（id / 代表色 / 占比）；
2. 把这 5 个色区按 CIELAB 距离一一匹配到色号库的 5 个板层角色
   （silk / copper_mask / mask / copper / substrate）。5! = 120 种排列
   全枚举，取总距离最小者，平票按色区 id 排序，保证确定性；
3. 提供 mapping 校验与「角色 → pipeline 槽位」的量化色表。

自动匹配只是起点：用户可以在 UI 里改任意色区的角色（一一对应，重复会自动
对调），worker.remap_one 会按新 mapping 重渲，不需要重新生图。
"""

from __future__ import annotations

from itertools import permutations
from pathlib import Path
from typing import Any, Mapping

import numpy as np
from PIL import Image, ImageOps

from pcb_art.color_quantize import srgb_to_lab

from .palette import FIELDS, PcbPalette

#: 板层角色顺序（也是 UI 下拉/自动匹配的枚举顺序）
ROLE_ORDER: tuple[str, ...] = ("silk", "copper_mask", "mask", "copper", "substrate")

#: 板层角色 → pcb_art.pipeline 的调色板槽位键（沿用四色时代的键名）
ROLE_TO_KEY: dict[str, str] = {
    "silk": "white",
    "copper_mask": "red_purple",
    "mask": "black_purple",
    "copper": "gold",
    "substrate": "substrate",
}

#: k-means 的固定随机种子：同一张生成图必须得到同一组色区
DETECT_SEED = 20261206
#: 聚类前把图缩到最长边不超过它，缩略后仍足够稳定分辨 5 个大色块
_MAX_SIDE = 512
#: 每次聚类最多取多少像素（固定种子随机抽样，加速大图）
_SAMPLE = 80000
#: 两个聚类中心小于这个 ΔE 就认为不是两种颜色（模型没真的用满 5 色）
_MIN_SEPARATION = 2.0


class ColorRegionError(RuntimeError):
    """生成稿不能稳定地识别出 5 个不同色区。"""


def _rgb(hexv: str) -> tuple[int, int, int]:
    v = str(hexv).lstrip("#")
    return (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16))


def _lab_of(hexes: list[str]) -> np.ndarray:
    rgb = np.array([_rgb(h) for h in hexes], dtype=np.uint8)
    return srgb_to_lab(rgb.reshape(1, -1, 3)).reshape(-1, 3).astype(np.float32)


def _nearest(lab: np.ndarray, centers: np.ndarray) -> np.ndarray:
    d2 = np.empty((lab.shape[0], centers.shape[0]), dtype=np.float32)
    for j in range(centers.shape[0]):
        diff = lab - centers[j]
        d2[:, j] = np.einsum("ij,ij->i", diff, diff)
    return d2.argmin(axis=1)


def _kmeans(lab: np.ndarray, k: int, *, seed: int = DETECT_SEED) -> tuple[np.ndarray, np.ndarray]:
    """确定性 k-means++（不依赖 cv2 的全局 RNG）。"""
    n = lab.shape[0]
    rng = np.random.default_rng(seed)
    if n > _SAMPLE:
        sample_idx = rng.choice(n, size=_SAMPLE, replace=False)
    else:
        sample_idx = np.arange(n)
    sample = lab[sample_idx]
    m = sample.shape[0]
    if m < k:
        raise ColorRegionError(f"生成图像素太少（{n}），无法识别 5 个色区")
    centers = np.empty((k, 3), dtype=np.float32)
    centers[0] = sample[int(rng.integers(m))]
    d2 = ((sample - centers[0]) ** 2).sum(axis=1)
    for i in range(1, k):
        total = float(d2.sum())
        if not np.isfinite(total) or total <= 1e-12:
            raise ColorRegionError("生成稿只有一种颜色，无法识别出 5 个色区")
        centers[i] = sample[int(rng.choice(m, p=d2 / total))]
        d2 = np.minimum(d2, ((sample - centers[i]) ** 2).sum(axis=1))
    for _ in range(40):
        labels = _nearest(sample, centers)
        new = centers.copy()
        for j in range(k):
            pts = sample[labels == j]
            if len(pts):
                new[j] = pts.mean(axis=0)
        if np.allclose(new, centers, atol=0.01):
            centers = new
            break
        centers = new
    labels = _nearest(lab, centers)
    return labels, centers


def detect_regions(image: Path, *, k: int = 5) -> list[dict[str, Any]]:
    """识别生成稿的 k 个主色区，返回按占比降序的 ``[{id, hex, share}]``。

    识别失败（纯色图、像素太少）抛 :class:`ColorRegionError`。share 是缩略图上
    的像素占比（0..1），只用来展示与排序，不参与制造判定。
    """
    if k != 5:
        raise ValueError("当前只支持识别 5 个色区（五色链路）")
    path = Path(image)
    if not path.exists():
        raise ColorRegionError(f"找不到生成稿：{path}")
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        w, h = im.size
        scale = min(1.0, _MAX_SIDE / max(w, h))
        if scale < 1.0:
            im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
        rgb = np.asarray(im, dtype=np.uint8).reshape(-1, 3)
    lab = srgb_to_lab(rgb.reshape(1, -1, 3)).reshape(-1, 3).astype(np.float32)
    labels, centers = _kmeans(lab, k)
    counts = np.bincount(labels, minlength=k)
    if int(counts.sum()) != lab.shape[0] or (counts == 0).any():
        raise ColorRegionError("生成稿只识别出不足 5 个色区，请重试或调整提示词")
    # 聚类中心挤在一起 = 模型实际只用了更少的颜色（k-means 硬拆出来的假色区）
    for i in range(k):
        for j in range(i + 1, k):
            if float(np.linalg.norm(centers[i] - centers[j])) < _MIN_SEPARATION:
                raise ColorRegionError(
                    "生成稿没有明显用满 5 种颜色（有聚类中心几乎重合）。"
                    "请让模型严格使用 5 种颜色后重试。"
                )
    total = float(lab.shape[0])
    regions: list[dict[str, Any]] = []
    for j in range(k):
        selected = labels == j
        # 代表色按实际像素的 sRGB 均值取，写回 #RRGGBB；份额用于 UI 展示。
        mean = rgb[selected].mean(axis=0)
        hexv = "#{:02X}{:02X}{:02X}".format(*(int(round(float(v))) for v in mean))
        regions.append({"hex": hexv, "share": round(float(counts[j]) / total, 6)})
    regions.sort(key=lambda r: (-float(r["share"]), r["hex"]))
    for i, region in enumerate(regions, 1):
        region["id"] = f"c{i}"
    return [{"id": r["id"], "hex": r["hex"], "share": r["share"]} for r in regions]


def auto_assign(regions: list[dict[str, Any]], palette: PcbPalette) -> dict[str, str]:
    """按 Lab 距离把 5 个色区一一匹配到 5 个板层角色。"""
    if len(regions) != 5:
        raise ColorRegionError(f"需要 5 个色区才能匹配板层，收到 {len(regions)} 个")
    targets = palette.quantize_map()
    role_labs = _lab_of([targets[ROLE_TO_KEY[role]] for role in ROLE_ORDER])
    region_labs = _lab_of([r["hex"] for r in regions])
    ids = [str(r["id"]) for r in regions]
    best_key: tuple[float, tuple[str, ...]] | None = None
    best_perm: tuple[int, ...] | None = None
    for perm in permutations(range(5)):
        # perm[i] = 分给 ROLE_ORDER[i] 的色区下标
        cost = 0.0
        for i, idx in enumerate(perm):
            delta = region_labs[idx] - role_labs[i]
            cost += float(np.sqrt(np.dot(delta, delta)))
        key = (round(cost, 5), tuple(ids[idx] for idx in perm))
        if best_key is None or key < best_key:
            best_key = key
            best_perm = perm
    assert best_perm is not None
    return {ids[best_perm[i]]: ROLE_ORDER[i] for i in range(5)}


def validate_mapping(mapping: Mapping[str, Any] | None, region_ids: list[str]) -> dict[str, str]:
    """校验并规范化映射：键必须恰好是所有色区 id，值必须是 5 个不同角色。"""
    if not isinstance(mapping, Mapping):
        raise ValueError("mapping 必须是 {色区id: 板层角色} 对象")
    norm = {str(k): str(v) for k, v in mapping.items()}
    want = {str(i) for i in region_ids}
    if set(norm) != want:
        raise ValueError(f"mapping 的键必须恰好是色区 id：{sorted(want)}")
    if len(set(norm.values())) != 5 or set(norm.values()) != set(FIELDS):
        raise ValueError(
            "五个色区必须一一对应五个不同的板层角色："
            f"{', '.join(FIELDS)}"
        )
    return norm


def quantize_palette(
    regions: list[dict[str, Any]], mapping: Mapping[str, Any]
) -> dict[str, str]:
    """把「色区 → 角色」翻成 pipeline 量化用的 5 个目标色。

    目标色是生成稿里识别出来的代表色——量化只负责把像素归到 5 个色区；
    成品渲染再用色号库的真实颜色（render_outputs 的 palette.render_map）。
    """
    lookup = {str(r["id"]): str(r["hex"]) for r in regions}
    norm = validate_mapping(mapping, list(lookup))
    return {ROLE_TO_KEY[role]: lookup[rid] for rid, role in norm.items()}


def palette_snapshot(palette: PcbPalette) -> dict[str, Any]:
    """把色号库快照一并存进 ``color_regions.json``，手动改映射时可离线重渲。"""
    return {"slug": palette.slug, **palette.to_dict()}


def palette_from_snapshot(snapshot: Mapping[str, Any]) -> PcbPalette:
    data = dict(snapshot)
    slug = str(data.pop("slug", "saved"))
    return PcbPalette.from_dict(slug, data)


def build_color_meta(
    regions: list[dict[str, Any]],
    mapping: Mapping[str, Any],
    palette: PcbPalette,
    *,
    auto: bool = True,
    source: str | None = None,
) -> dict[str, Any]:
    norm = validate_mapping(mapping, [str(r["id"]) for r in regions])
    meta: dict[str, Any] = {
        "version": 1,
        "regions": [dict(r) for r in regions],
        "mapping": norm,
        "auto": bool(auto),
        "palette": palette_snapshot(palette),
    }
    if source:
        meta["source"] = str(source)
    return meta


def color_regions_payload(
    regions: list[dict[str, Any]],
    mapping: Mapping[str, Any],
    auto: bool,
    *,
    enabled: Mapping[str, bool] | None = None,
) -> dict[str, Any]:
    """给 results.json / 任务事件 / 前端用的轻量五色信息（不带色号快照）。"""
    norm = validate_mapping(mapping, [str(r["id"]) for r in regions])
    payload: dict[str, Any] = {
        "regions": [dict(r) for r in regions],
        "mapping": norm,
        "auto": bool(auto),
    }
    if enabled is not None:
        # 色卡勾选状态快照：前端据此标注「色卡未勾选」的角色；不影响 mapping 本身。
        payload["disabled_roles"] = [name for name in FIELDS if not enabled.get(name, True)]
    return payload


__all__ = [
    "ColorRegionError",
    "DETECT_SEED",
    "ROLE_ORDER",
    "ROLE_TO_KEY",
    "auto_assign",
    "build_color_meta",
    "color_regions_payload",
    "detect_regions",
    "palette_from_snapshot",
    "palette_snapshot",
    "quantize_palette",
    "validate_mapping",
]
