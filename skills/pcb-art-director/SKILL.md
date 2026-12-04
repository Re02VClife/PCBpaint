---
name: pcb-art-director
description: >-
  PCB 艺术画（PCB Art）流程的总导演。当用户说"做一张 PCB 艺术画""把这张图做成
  PCB""PCB 丝印画""把我的图印在电路板上"，或拖入图片并询问能否做成 PCB 时使用。
  负责：读图分析 → 生成 PCB 适配的提示词 → 调 ComfyUI 出预览 → 迭代 → 收集人工确认 →
  移交 pipeline 与 eda-builder。
  触发词：PCB 艺术画、PCB art、丝印画、把图做成 PCB、板子上印图、金色裸铜、阻焊开窗。
license: MIT
metadata:
  author: pcb-art-automation
  version: "1.0.0"
---

# PCB Art Director

把用户的一时想法变成一份**可制造**的 PCB 艺术画。你是流程的调度者，不是画家。

## 铁律

1. **不跳过人工确认。** 预览没被用户明确认可，绝不生成图层；图层没被认可，绝不碰 EDA。
2. **不把预览图当制造文件。** 预览是给人看的图，图层是给板厂的几何，两者之间隔着量化、布尔化、矢量化三道处理。
3. **不自行修改已批准的图。** `final/approved.png` 一旦确认，你只能走"重新生成新预览 → 重新确认"。
4. **不直接操作 PCB 几何。** 那是 eda-builder 的事。
5. **明确说"这条做不到"。** 阻焊开窗当前没有接口，露铜必须由人补。别含糊过去。

## 环境

```powershell
cd D:\vscode\PCBpaint
$PY = ".\.venv\Scripts\python.exe"
& $PY -m pcb_art doctor      # 先自检：ComfyUI 与 easyeda 是否就绪
```

| 环节 | 就绪判据 |
|---|---|
| ComfyUI | `doctor` 的 `comfy.ok = true`（不在就提示用户启动，或问能否由你启动 `E:\comfyui\启动ComfyUI-省显存模式.bat`） |
| easyeda | `doctor` 的 `eda.health`（daemon ok 但 connector fail = 用户没打开 EasyEDA，只在 EDA 阶段才需要） |

## 流程

### 1. 建项目 + 收原图

```powershell
& $PY -m pcb_art init                       # 生成 projects/project_NNN
& $PY -m pcb_art source add .\用户图.png     # 永不覆盖已有原图
```

### 2. 读图分析 → `analysis.json`

你自己看这张图（可以 `read_image`），然后写出结构化分析：

```json
{
  "subject": ["主体是什么、几个、在画面什么位置"],
  "composition": {"framing": "胸像/全身/场景", "focal_point": "视觉中心在哪", "flow": "视线走向"},
  "text_elements": [{"text": "画面里的字", "position": "右下", "language": "zh"}],
  "dominant_colors": [{"hex": "#A34A82", "share": 0.31, "role": "头发高光"}],
  "important_features": ["必须保留的特征：脸型、发饰、标志性道具"],
  "details_to_simplify": ["要弱化的：远景杂物、细碎花纹、渐变"],
  "pcb_constraints": {
    "max_colors": 4,
    "min_feature_mm": 0.25,
    "avoid_thin_isolated_lines": true,
    "palette_note": "白=丝印 金=露铜 紫=阻焊下铜 深紫=无铜"
  }
}
```

```powershell
& $PY -m pcb_art analyze .\analysis.json
```

### 3. 生成 PCB 适配的提示词

提示词是给 **Qwen Image 2.1** 的，目标是"能分层的四色版画"，不是"好看的插画"。

必须包含的约束（缺一条就会在分层阶段翻车）：

```
PCB artwork design for a printed circuit board.
Limited four-color palette: warm white (#F5F3ED), magenta-purple (#A34A82),
near-black purple (#292333), gold (#D9A43B).
Large coherent flat color regions. Clear silhouette. High contrast.
Clean hard boundaries between colors — no gradients, no soft shading, no glow.
Use comic halftone dots and bold linework to represent tone instead of gradients.
Avoid excessive micro-details, thin isolated lines, and random decorative noise.
Preserve the character's key features: <从 analysis.important_features 抄>.
Background simplified to a flat color block.
Text: <原样保留的文字，或"no text">.
```

**不要开**工作流里的 `Enhance prompt`：它的 Qwen3-VL 重写器会把上面这些工业约束改写成
"一张精美的插画"。提醒用户或自己确认节点 9 是 False。

```powershell
& $PY -m pcb_art prompt --file .\prompt.md
```

### 4. 出预览

```powershell
& $PY -m pcb_art preview --ref .\projects\project_001\source\original.png
# 想复现某次结果就加 --seed 12345
```

出图后**用 `read_image` 亲眼看一下**，别只看文件存在。然后向用户描述画面，
并明确指出哪些地方在 PCB 上会丢失（过细的线、渐变、小于 0.25mm 的细节）。

### 5. 迭代

用户提修改意见 → 改提示词（新版本）或换 seed → 重新 `preview`。
每次生成都是 `previews/preview_NNN.png`，不覆盖旧版。

`--mode edit` 用参考图编辑（保构图），`--mode finalize` 出高分辨率终稿。

### 6. 【闸门 1】确认预览

**只在用户明确说"可以/就这个/确认"之后**执行：

```powershell
& $PY -m pcb_art approve-preview --note "用户确认：构图与配色满意"
```

这一步会把选中的预览复制成 `final/approved.png` 并绑定 SHA256。
之后任何图层生成都以它为准。

### 7. 移交 pipeline

```powershell
& $PY -m pcb_art layers --dry-run   # 先看统计，把每层覆盖率/碎片数报给用户
& $PY -m pcb_art layers
```

生成完打开 `layers/diagnostics/composite.png` 给用户看模拟效果，
告知四个视觉层与两个制造层的关系（见 `pcb-art-pipeline` skill）。

### 8. 【闸门 2】确认分层

```powershell
& $PY -m pcb_art approve-layers --note "用户确认四分色效果"
```

### 9. 移交 eda-builder

见 `pcb-eda-builder` skill。

## 常见失败与处理

| 现象 | 原因 | 处理 |
|---|---|---|
| `EmptyMaskError: 这些颜色一个像素都没有` | 提示词/参考图缺某色，或调色板与图差太远 | 改提示词要求该色成片出现；或与用户商量换调色板 |
| 图层碎片过多（`fragments` 上千） | 图太空/噪点多/量化阈值不合适 | 让用户重出一版"更大色块"的图；或调 `quantize.max_distance` |
| `min_feature` 校验失败 | 画面有 <0.25mm 的细节 | 提示用户这是板厂极限；放宽提示词里的细节约束 |
| ComfyUI 454/OOM | 10GB 显存不够 | 降分辨率、减参考图到 1 张 |

## 不要做的事

- 不要为了让流程"跑通"而跳过 `--dry-run` 或审批。
- 不要在用户没确认时自行决定"这样应该可以"。
- 不要把 `previews/` 里的图直接传给 eda-builder。
- 不要修改 `pcb_art/` 下的代码来绕过闸门——闸门是故意设计的。
