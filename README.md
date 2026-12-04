# PCB Art Automation

从 AI 视觉创作到 PCB 制造数据的自动化转换系统。

**图片输入 → AI 分析 → 提示词 → Qwen 生图 → 预览迭代 → 分层 → SVG/PNG → 嘉立创 EDA → 保存 / 回读验证**

---

## 快速开始

```powershell
# 1. 环境（已建好，可跳过）
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt   # 或按 pyproject 装

# 2. 自检：配置 / ComfyUI / easyeda daemon
.\.venv\Scripts\python.exe -m pcb_art doctor

# 3. 新建项目并导入原图
.\.venv\Scripts\python.exe -m pcb_art init
.\.venv\Scripts\python.exe -m pcb_art source add .\my_image.png

# 4. 分析 + 提示词（由 agent 或人写 JSON/Markdown）
.\.venv\Scripts\python.exe -m pcb_art analyze .\analysis.json
.\.venv\Scripts\python.exe -m pcb_art prompt --file .\prompt.md

# 5. 出预览 → 人工确认
.\.venv\Scripts\python.exe -m pcb_art preview --ref .\my_image.png
.\.venv\Scripts\python.exe -m pcb_art approve-preview --note "构图满意"

# 6. 分层 → 人工确认
.\.venv\Scripts\python.exe -m pcb_art layers --dry-run   # 先看统计
.\.venv\Scripts\python.exe -m pcb_art layers
.\.venv\Scripts\python.exe -m pcb_art approve-layers

# 7. 写进 EDA
.\.venv\Scripts\python.exe -m pcb_art eda preflight
.\.venv\Scripts\python.exe -m pcb_art eda plan
.\.venv\Scripts\python.exe -m pcb_art eda dry-run
.\.venv\Scripts\python.exe -m pcb_art eda build --yes
.\.venv\Scripts\python.exe -m pcb_art eda verify
```

装了 `pip install -e .` 之后可以直接用 `pcb-art` 前缀。

---

## 这个项目**不是**什么

不是"AI 生图然后直接印在板子上"。中间有三道不能跳的关：

1. **AI 生成的图不能当制造文件。** 必须过量化 + 布尔化 + 矢量化，每一步都有几何校验。
2. **四色不等于四层。** 见下面「关键设计决策」。
3. **没有人工确认不能写 EDA。** 两道审批闸门，审批绑定文件 SHA256，图一变审批立刻失效。

---

## 目录结构

```
pcb_art/                 # Python 包
├── config.py            # 配置加载（唯一来源）
├── errors.py            # 统一异常
├── log.py               # 结构化日志（JSONL）
├── hashing.py           # SHA256
├── paths.py             # 项目目录布局
├── state.py             # 状态机 + 审批（哈希绑定）
├── project.py           # 项目生命周期 + 闸门
├── layer_specs.py       # ★ 图层语义基准（视觉层 / 制造层）
├── comfy_client.py      # ComfyUI HTTP 客户端
├── color_quantize.py    # Lab 四色量化
├── mask_processor.py    # 蒙版形态学清理与统计
├── texture.py           # 网点 / 排线纹理
├── layer_mapper.py      # 量化结果 → 图层蒙版
├── vectorizer.py        # 蒙版 → SVG 填充路径
├── validators.py        # 几何与制造规则校验
├── manifest.py          # Layer Manifest
├── pipeline.py          # 图像 → 图层总编排
├── eda_adapter.py       # easyeda-agent CLI 封装
└── cli.py               # 命令行入口

workflows/               # ComfyUI API 格式工作流 + 节点映射
schemas/                 # JSON Schema（manifest / project / eda_task）
skills/                  # DSH Skill（director / pipeline / eda-builder）
projects/                # 每个项目的产物（不进 git）
logs/                    # 运行日志
tests/                   # pytest
docs/                    # 契约与调研结论
```

单个项目的产物：

```
projects/project_001/
├── source/original.png          # 原图，永不覆盖
├── prompts/{analysis.json,prompt_v001.md,...}
├── previews/preview_001.png     # 每次生成一个新版本
├── final/approved.png           # 人工确认后的唯一正式输入
├── layers/
│   ├── white_silkscreen.{png,svg}
│   ├── gold_exposed_copper.{png,svg}
│   ├── purple_top_art.{png,svg}
│   ├── dark_purple_negative.png
│   ├── layer_manifest.json
│   └── diagnostics/composite.png   # 四色叠加模拟效果图
├── eda/{preflight,batch_plan,execution_log,verification}.json
└── project_state.json
```

---

## 关键设计决策

### 四色 ≠ 四层（这条最容易错）

PCB 的"颜色"不是颜料，而是**铜的有无**和**阻焊开窗**两个物理量的结果：

| 视觉 | 物理实现 |
|---|---|
| 白 | 顶层丝印油墨 |
| 金 | 有铜 + 阻焊开窗（露铜） |
| 紫 | 有铜 + 阻焊覆盖（颜色由板厂阻焊选项决定） |
| 深紫 | 无铜（基材） |

所以 **金色和紫色在制造上同属"顶层铜"**，只是开窗不同。项目因此定义两级图层：

- **视觉层**（4 个）—— 供人审阅的 PNG/SVG，方案要求的交付物
- **制造层**（2 个）—— 真正能画的几何：
  - `top_silkscreen`（layer 3）← `white`
  - `top_copper`（layer 1）← `gold` ∪ `red_purple`

详见 `pcb_art/layer_specs.py` 的模块注释。

### 当前工具链的真实能力边界

`easyeda-agent` v1.20.0 能做的和不能做的，都记在 `docs/EDA-FINDINGS.md`。
已知的硬限制：

- **没有阻焊开窗（solder mask aperture）的 typed action**。所以"金/紫"的区分
  **无法自动实现**，只能：画铜 → 由人在 EDA 里手动补开窗，或接受板厂默认。
- `pcb new-board` 会把原理图**搬走**（一个原理图只能属于一个 board），**不能用**它来
  在现有工程里加独立 PCB 文档。
- `pcb.silk.import_svg` 导入的是**单个填充图形**（`eda.pcb_PrimitiveImage`），
  even-odd 处理孔洞，**stroke 不描边**。

任何做不到的层都会在 manifest 的 `eda.supported=false` 里明确写出来，**不会伪装成功**。

### 制造性判定用"面积占比"而不是"最细一处"

`min_feature`（骨架最小距离）对凹角过敏——一块实心色块边缘有个小凹口就会被报成
0.085mm 的细线。实测紫层报 0.085mm，但 0.25mm 开运算只损失 1.2% 面积，它明明
几乎全可制造。所以本项目改用**形态学粒度法**：用目标宽度的核做开运算，看
**多少面积**由细于阈值的结构组成，并按材料分级（丝印 15%/45%，铜 3%/12%）。
细节见 `docs/INTEGRATION-NOTES.md` 第 5 条。

### 网点纹理默认关闭

排线纹理会把铜层切成大量细长孔洞，实测 SVG 从 7KB 涨到 58KB、56 个子路径，并触发
自交。工艺上"破开大面积实心铜"更该交给 EDA 的 `fillMode=mesh`。能力保留，`config.yaml`
里把 `texture.enabled` 改成 `true` 即可开启，但要预期几何复杂度大幅上升。

### 实施中被推翻的方案判断

`基础方案.txt` 是设计文档，不是事实清单。实施过程中有 7 条判断被实测推翻
（四色≠四层、`--width` 缩放墨迹而非 viewBox、阻焊开窗无接口、`new-board` 会搬走
原理图、300dpi 下 1px 已低于制造极限……），全部记在
[`docs/INTEGRATION-NOTES.md`](docs/INTEGRATION-NOTES.md)，每条都带证据与修法。

### 两道人工闸门

```
PREVIEW_READY → [🔒 人确认预览] → PREVIEW_APPROVED → LAYERS_READY
             → [🔒 人确认分层] → LAYERS_APPROVED → EDA_PREFLIGHT → ...
```

- 闸门 1：`approve-preview` 把选中的预览提升为 `final/approved.png`。
- 闸门 2：`approve-layers` 绑定 `layer_manifest.json` + 全部层文件的**组合哈希**。
- 产物被改 → `require_*` 立即拒绝，报"审批与新产物不一致"。
- 重新确认新预览 → 旧的分层审批自动作废，EDA 阶段状态回退。

### 全画布对齐

所有图层 PNG 都是**同一画布**（54×86mm @300dpi = 638×1016px）、透明背景、
左上角原点、无裁剪无独立缩放。SVG 用统一的 `viewBox="0 0 54 86"`（mm）。

---

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

| 测试 | 保护什么 |
|---|---|
| `test_state.py` | 状态机、审批哈希绑定、闸门、原图不覆盖 |
| `test_color_quantize.py` | Lab 量化的正确性与确定性 |
| `test_mask_processor.py` | 形态学清理、最小特征估计 |
| `test_texture.py` | 网点不越界、退化检测 |
| `test_layer_mapper.py` | 三层互斥、铜层合并、硬边缩放 |
| `test_vectorizer.py` | 孔洞、evenodd、坐标映射、简化不自交 |
| `test_validators.py` | 制造规则判定 |
| `test_manifest.py` | schema 合规、往返一致 |
| `test_comfy_client.py` | 前端工作流转 API、节点注入、错误分支 |
| `test_eda_adapter.py` | CLI 参数、JSON 容错、单位换算、失败隔离 |

---

## 环境

- Python 3.11.4（`.venv`）
- ComfyUI 0.38.0 @ `127.0.0.1:8188`（Qwen Image 2.1 INT8 + 6 步 turbo LoRA）
- easyeda-agent CLI v1.20.0（daemon 端口 60832）+ 嘉立创 EDA Pro 4
- 依赖：numpy / opencv-python-headless / Pillow / shapely / svgwrite / scikit-image /
  pydantic / PyYAML / typer / rich / requests

环境事实以 `C:\Users\24628\.dsh\dev-environment.md` 为准。
