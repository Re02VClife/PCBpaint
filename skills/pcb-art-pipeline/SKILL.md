---
name: pcb-art-pipeline
description: >-
  把一张已确认的艺术图切成 PCB 制造图层。当用户说"生成图层""分成丝印层和铜层"
  "看看会印成什么样""为什么颜色不对""SVG 有问题"时使用。
  负责 Lab 四色量化、蒙版清理、网点纹理、SVG 矢量化、几何校验、Layer Manifest。
license: MIT
metadata:
  author: pcb-art-automation
  version: "1.0.0"
---

# PCB Art Pipeline

输入是 `final/approved.png`（人工确认过的图），输出是能进 EDA 的几何。
**这一层不许直接调 EDA。**

## 前置条件

```powershell
& $PY -m pcb_art status
```

`PREVIEW_APPROVED` 之前的阶段不能跑 `layers`——`require_preview_approved()`
会直接拒绝，并告诉你缺什么。

## 命令

```powershell
& $PY -m pcb_art layers --dry-run              # 只统计，不写盘
& $PY -m pcb_art layers                        # 写 layers/ + manifest
& $PY -m pcb_art layers --fit contain          # 不裁切，完整装入并留透明边
& $PY -m pcb_art approve-layers --note "确认"   # 闸门 2
```

## 四个视觉层，两个制造层

**这是本项目最容易踩的坑：PCB 的"颜色"不是颜料。**

| 视觉层（给人看） | 文件 | 物理上是 | 落到哪个制造层 |
|---|---|---|---|
| 白 | `white_silkscreen.png/.svg` | 丝印油墨 | `top_silkscreen`（layer 3） |
| 金 | `gold_exposed_copper.png/.svg` | 铜 + **阻焊开窗** | `top_copper`（layer 1） |
| 紫 | `purple_top_art.png/.svg` | 铜 + 阻焊覆盖 | `top_copper`（layer 1） |
| 深紫 | `dark_purple_negative.png` | 无铜（基材） | **不落层** |

所以：**金和紫在制造上是同一件事（有铜）**，合并成 `top_copper`；
"露铜 vs 覆盖"的差别只在阻焊开窗，而工具链**没有开窗接口**。
这个事实写在 manifest 每层的 `eda.notes` 里，你必须原样转达给用户，
不能说"金色已实现"。

## 处理链

```
approved.png
  → 归一化到板型画布（54×86mm @300dpi = 638×1016px，cover 居中裁切）
  → Lab 四色量化（CIELAB 距离 + 边界多数票去碎片）
  → 视觉层布尔蒙版（三层互斥：丝印 > 金 > 紫）
  → 逐层形态学清理（silkscreen / copper / negative 三套不同参数）
  → 可选网点纹理（黑/紫层，旋转 45° 网点表达深色）
  → 合并制造层
  → 写 PNG（RGBA 透明，统一画布）
  → 矢量化 SVG（even-odd 填充，viewBox="0 0 54 86" mm）
  → 几何校验（最小特征、碎片数、自交、越界、对齐）
  → Layer Manifest
```

## 产物

```
layers/
├── white_silkscreen.{png,svg}
├── gold_exposed_copper.{png,svg}
├── purple_top_art.{png,svg}
├── dark_purple_negative.png
├── layer_manifest.json
└── diagnostics/
    ├── 00_fitted.png      # 归一化后的输入（dry-run 也写）
    └── composite.png      # ★ 四色叠加的模拟效果图，先给用户看这个
```

**出完必须让用户看 `diagnostics/composite.png`**，那才是"板子会长成什么样"的近似。

## 校验失败怎么办

`layers` 遇到 error 级问题会**停止并拒绝进入 EDA**（方案 §18.2）。逐条处理：

| code | 含义 | 处理 |
|---|---|---|
| `min_feature` | 有比 `validation.min_feature_mm`（默认 0.25mm）更细的线 | 回到 preview 重出图，要求"更大色块、无细线"；或与用户确认放宽 |
| `min_island` | 有比 `min_island_mm2`（0.5mm²）更小的孤立块 | 通常无害（会被清掉）；确认不是主体特征即可 |
| `fragment_count` | 单层碎片超过 `max_fragments`（提示线 30000） | **只提示，不必处理**：还原优先，块数多不代表不可做 |
| `self_intersect` | SVG 路径自交 | 报告 bug，附上图层名与 SVG 路径 |
| `stroke` | SVG 里出现了 stroke | 报告 bug（本项目只允许填充） |
| `out_of_bounds` | 图形超出画布 | 报告 bug |
| `align` / `dimension` | 各层画布尺寸不一致 | 报告 bug |

warning 不会阻断，但要在报告里列出来。

## 调参（改 `config.yaml`，改完重跑 `layers`）

```yaml
quantize:
  max_distance: 45        # 调大 → 更多像素被硬归类；调小 → 更多像素走边界投票
texture:
  halftone_pitch_mm: 1.2  # 网点间距，越小越深、越糊
  halftone_dot_mm: 0.5    # 网点点径，必须 < pitch
validation:
  min_feature_mm: 0.25    # 板厂丝印极限 ≈ 0.15mm，留余量取 0.25
```

不要为了让校验通过而把 `min_feature_mm` 调到 0.1 以下——那会让板厂做不出来。

## 不要做的事

- 不要修改 `final/approved.png`（改了哈希，闸门 2 自动失效）。
- 不要手工编辑 `layers/*.png` 后再 `approve-layers`（审批会绑到手工改过的字节上，
  但 SVG 与 PNG 就不再一致了）。
- 不要把 `gold_*.svg` 当"金色"直接导进 EDA——它只是铜。
