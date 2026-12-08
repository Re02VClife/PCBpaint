---
name: pcb-batch-paint
description: >-
  批量把插画转换成 PCB 艺术画成品：每张图输出 4 个 PNG（转换图 + 丝印/铜/露铜分层），
  尺寸严格跟随原图，并按可编辑的色号库（蓝/红/白/黑/紫五种实物色卡 + 自定义）着色。
  当用户说"把这批图跑成 PCB""换色系重跑""改一下阻焊颜色""色号库"时使用。
license: MIT
metadata:
  author: pcb-art-automation
  version: "0.1.0"
---

# PCB Batch Paint（批量转绘插件）

把 `原图 → Qwen 四色平涂重绘 → Lab 量化 → 三层蒙版 → 4 个 PNG` 封成一条命令，
色号来自 `palettes/pcb_colors.json`（普通 JSON，可直接改，也可用 CLI 改）。

## 前置

```powershell
cd D:\vscode\PCBpaint
& $PY -m pcb_art doctor          # 确认 ComfyUI 8188 在线
& $PY -m pcb_paint palettes list # 看色号库
```

`$PY = D:\vscode\PCBpaint\.venv\Scripts\python.exe`。

## 色号库：5 个语义位

| 字段 | 含义 | 出现在哪里 |
|---|---|---|
| `substrate` | 基材（FR4 原色，橄榄绿） | 阻焊开窗但没铜的位置；正常设计不出现 |
| `copper` | 裸铜（沉金/喷锡） | 露铜层 |
| `copper_mask` | 铺铜阻焊（铜上盖阻焊，偏亮） | 铜层主体、转换图的主体色 |
| `mask` | 阻焊（无铜区，垫在基材上，偏暗） | 板底/背景 |
| `silk` | 丝印油墨 | 丝印层 |

五种实物色卡（取样自用户色卡照片，**与实物存在色差**）：

| 色系 | 基材 | 裸铜 | 铺铜阻焊 | 阻焊 | 丝印 |
|---|---|---|---|---|---|
| blue 蓝阻焊 | #AEAE67 | #E6BC4E | #0061BE | #002B6B | #FFFFFF |
| red 红阻焊 | #AEAE67 | #E6BC4E | #E20306 | #9B0300 | #FFFFFF |
| white 白阻焊 | #AEAE67 | #E6BC4E | #F5F5F5 | #FFFFFF | #000000 |
| black 黑阻焊 | #AEAE67 | #E6BC4E | #000000 | #111111 | #FFFFFF |
| purple 紫阻焊 | #AEAE67 | #E6BC4E | #80095A | #1A001F | #FFFFFF |

白/黑板的铺铜阻焊与阻焊几乎同色（ΔE < 5），直接量化会随机分到两色。
`quantize_map()` 只在**量化**时把 `copper_mask` 沿明度拉开到 ΔE ≥ 18，
渲染仍用原色——所以白/黑系的分层几何是对的，颜色看起来仍是实物色。

## 命令

```powershell
# 查看 / 修改 / 新增 / 删除
& $PY -m pcb_paint palettes list
& $PY -m pcb_paint palettes show blue
& $PY -m pcb_paint palettes set blue copper_mask "#0066CC"
& $PY -m pcb_paint palettes add teal --label 青阻焊 --copper-mask "#2AA198" --mask "#0E3A38"
& $PY -m pcb_paint palettes remove teal --yes
& $PY -m pcb_paint palettes preview            # 输出 palettes/preview.png

# 单张
& $PY -m pcb_paint one .\a.jpg --palette blue -o out\a

# 批量（序号按文件名排序，1 起）
& $PY -m pcb_paint batch -i D:\Pictures\二 -o D:\Pictures\二\_PCB成品 `
    --start 1 --count 5 --palettes "3:blue,8:purple" --default-palette blue
& $PY -m pcb_paint batch -i D:\Pictures\二 -o ... --start 1 --count 5 --reuse   # 只重分层，不重新生图
```

## 产物

```
<out>/<序号>_<文件名>/
├── 00_转换图.png      # 板底 + 铺铜阻焊 + 露铜 + 丝印，合成效果图（不透明）
├── 01_分层_丝印.png   # 透明底 + 丝印色
├── 02_分层_铜.png     # 透明底 + 铺铜阻焊色（全部有铜区域）
├── 03_分层_露铜.png   # 透明底 + 裸铜色
└── _work/
    ├── generated.png  # Qwen 四色重绘稿
    ├── prompt.md      # 实际用的提示词
    ├── fitted.png     # 缩放到原图尺寸
    └── layers/        # pipeline 四层蒙版 + manifest
```

4 个 PNG 的尺寸**严格等于原图**（DPI 按 542 反推板子 mm，像素不缩放）。
三个分层是 **RGBA 透明底**：无墨迹处 alpha=0，可直接叠加或当蒙版用；板底色只出现在
`00_转换图` 里（早期版本把板底铺满分层，叠加时会挡住下层，已改掉）。

## 提示词

`PcbPalette.prompt()` 按色号生成；白板（`mask` 明度 > 75）自动走"黑丝印 + 白底"
的反转模板。改色号后 `--reuse` 不会重新生图，提示词只在重新生成时生效。

## 注意

- 色号是**照片取样**，不是板厂标准色；下单前还要以板厂色卡/打样为准。
- `batch` 每张约 36–40 s（生图）+ 2–10 s（分层），22 张约 15 分钟。
- 单张分层校验失败（`min_feature_area` 等）不影响 PNG 产出，会记在
  `results.json` 的 `pipeline_error` 里。
- 不要为了"通过校验"去改 `config.yaml` 的 `validation`——那是制造闸门，不是画质参数。
