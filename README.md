# PCB Art Automation

把一张插画变成**可以直接打样的 PCB 艺术画**。

不是"AI 生图直接打板"，而是一条从视觉创作到可核验制造数据的完整链路：

```
图片输入 → AI 分析 → 提示词 → Qwen 生图 → 预览迭代 → 四色分层
        → SVG/PNG → 嘉立创 EDA 绘制 → 保存 / 回读 → Gerber 数值验收
```

> 方案文档：[`docs/archive/基础方案.txt`](docs/archive/基础方案.txt)（V1.0 设计）与
> [`docs/archive/PCB-Art-Automation-V1.1-实测驱动版.md`](docs/archive/PCB-Art-Automation-V1.1-实测驱动版.md)（V1.1 实测修订）
> ｜ 实测记录：[`docs/archive/方案评审.md`](docs/archive/方案评审.md)、[`docs/archive/还原度基准.md`](docs/archive/还原度基准.md)
> ｜ 界面参考：[`docs/design/UI-reference.txt`](docs/design/UI-reference.txt)

## 版本进度

| 版本 | 内容 | 状态 |
|---|---|---|
| V1.0 | 四色量化、分层、EDA 写入、Gerber 验收的完整链路 | ✅ 已落地 |
| V1.1 | 实测驱动修订：exact 模式、渐变网点、闸门数值、板边策略 | ✅ 已落地 |
| V1.2 | 批量转绘插件 `pcb-paint`：可编辑色号库（5 套实物色卡 + 自拟）+ 每张 4 PNG | ✅ 已落地，22 张实测 |
| V1.3 | DSH 右侧栏插件「PCB 工坊」：色号库 / 生成参数 / 作品图库 / 运行记录 + 持久化任务 | ✅ 已落地，后端实测通过 |
| 下一阶段 | 图库资产 metadata（seed / 提示词版本 / 恢复参数）、工作流参数写回 | ⏳ 规划中 |


---

## 这是什么

用户只需要把参考图交给 AI、说清想要的效果，剩下的由这条链路完成：

1. AI 分析参考图（主体、构图、文字、配色、可否做成四色）
2. 生成提示词，调用本地 ComfyUI + Qwen Image 出图
3. 迭代预览直到用户确认
4. Python 流水线把确认稿量化成四色，再转成制造几何
5. 写进嘉立创 EDA 的专用 PCB 文档
6. 回读、导出 Gerber、按数值闸门验收

分开来看，各层职责是固定的（V1.0 附录 A）：

| 角色 | 负责 |
|---|---|
| AI | 创意与视觉生成 |
| Python | 图像处理与几何转换 |
| Layer Manifest | 视觉图层 ↔ 制造语义的唯一映射 |
| EdaBridge | 真实 PCB 文档操作 |
| 用户 | 关键设计与制造决策的确认 |

**只有经过几何校验、并被正确映射到制造层的图形，才算完成。**

---

## 三条不能跳的底线

1. **AI 生成的图不能当制造文件。** 必须过量化、布尔化、矢量化，每一步都有几何校验。
2. **四色不等于四层。** PCB 的"颜色"不是颜料，是「铜的有无」和「阻焊开窗」的组合。
3. **没有人工确认不能写 EDA。** 两道审批闸门，绑定产物 SHA256；产物一变，审批自动失效。

---

## 核心概念：四色 → 四类制造几何

| 视觉色 | HEX | 物理实现 | 落到的层 |
|---|---|---|---|
| 白 | `#F5F3ED` | 丝印油墨 | 顶层丝印（3） |
| 金 | `#D9A43B` | 有铜 + 阻焊开窗（露铜） | 顶层铜（1）**+** 顶层阻焊开窗（5） |
| 紫红 | `#A34A82` | 有铜 + 阻焊覆盖 | 顶层铜（1） |
| 深紫黑 | `#292333` | 无铜（基材） | 不落层 |

金色必须同时落在铜层和开窗层：

```
Gold = Copper ∩ SolderMaskOpening
```

**只有开窗而没有下方铜，不会产生裸铜。** 所以流水线带一条硬校验：
开窗区域内没有对应铜的像素必须为 **0**。板框（11）用闭合 `L` 多边形单独绘制。

---

## 完整流程

```
阶段 A  视觉创作   参考图 → 分析 → 提示词 → 生图 → 用户确认（绑定图片 SHA256）
阶段 B  图层生产   542dpi 统一画布 → 四色量化 → 逐层清理 → SVG/PNG + Manifest
                  → 用户确认（绑定 Manifest 组合哈希）
阶段 C  目标核验   工程/PCB 身份、专用艺术板登记、非空板检查、dry-run
阶段 D  写入回读   清理（前后双回读）→ 分批绘制 → 写后计数回读 → 保存 → Reload
阶段 E  制造验收   Gerber 逐层解析 → 坐标/区域数/开窗配对 → 可制造性指标
```

三条命令跑完 C–E：

```powershell
python -m pcb_art to-eda --yes --verify-idempotency -p project_002   # C 核验 + D 写板
python -m pcb_art audit-gerber -p project_002                        # E 的 Gerber 审计
python -m pcb_art measure -p project_002 && python -m pcb_art gates -p project_002
```

---

## 两道人工闸门

```
PREVIEW_READY → [🔒 确认预览] → PREVIEW_APPROVED → LAYERS_READY
              → [🔒 确认分层] → LAYERS_APPROVED → EDA_TARGET_VERIFIED → ...
```

- 闸门 1：`approve-preview` 把选中的预览提升为 `final/approved.png`
- 闸门 2：`approve-layers` 绑定 `layer_manifest.json` + 全部层文件的**组合哈希**
- 产物被改 → 立即拒绝，报"审批与新产物不一致"
- 重新确认预览 → 旧的分层审批自动作废，EDA 阶段状态回退

---

## 数值闸门 A–D

V1.1 的核心原则：**调用成功不是验收成功。**

| 闸门 | 验什么 | 关键判据 |
|---|---|---|
| **A 分层产出** | 覆盖率偏差、碎片数、纹理策略 | 每层相对"理想四色"偏差 < 3pp |
| **B EDA 写板** | 身份、空板、清理、计数、BBox、幂等 | 回读数量 == 期望；两次执行计数一致 |
| **C Gerber** | 逐层区域数、坐标范围、开窗配对 | bbox 与源几何吻合且在板框内 |
| **D 可制造性** | 窄特征面积占比、板边间距、最小线宽 | 窄于 5mil 面积 < 1%；铜到板边 ≥ 0.3mm |

每项结果只能是四种之一，**`UNKNOWN` 不得自动转成 `PASS`**：

`PASS` 达标 ｜ `FAIL` 不达标 ｜ `UNKNOWN` 测不出 ｜ `WAIVED` 有书面豁免

为什么不能只看 DRC：**EasyEDA 的 DRC 对 netless 填充不检查。**
实测两个 5×5mm 铜填充相距 0.02mm，`check()` 仍返回 0 违规。
所以可制造性必须自己量——按**面积占比**算，而不是看"最细一处"。

---

## EDA 写入安全（P0）

写入通道是嘉立创 EDA 自带的 **Run API Gateway 扩展 + 项目自有 `EdaBridge`**
（`POST http://127.0.0.1:4962x/execute`，端口自动发现）。
旧的 `easyeda-agent` MCP 通道在 EDA Pro 4.1.93 上握手后立即 EOF，当前不可用。

写板前必须全部通过：

| 检查 | 不通过时 |
|---|---|
| 工程 UUID + PCB 文档 UUID 与项目登记一致 | 拒绝（`--yes` 不能绕过） |
| 目标板为空（器件/走线/焊盘/过孔/字符串均为 0） | 拒绝，除非 `--force-into-nonempty` 且二次确认 |
| 清理后目标层回读为 0 | 立即终止，禁止继续绘制 |
| 写后每层计数 == 期望 | Gate B 判 FAIL |

**清理不信返回值**：`clear_all` 曾经因过滤条件写错而静默返回 `{fills: 0}`，
实际一个都没删，于是"重画"变成"叠画三套"，直到 Gerber 区域数翻倍才暴露。

---

## 快速开始

```powershell
# 1. 环境
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pcb_art doctor          # 自检：配置 / ComfyUI / bridge

# 2. 新建项目并导入原图
.\.venv\Scripts\python.exe -m pcb_art init
.\.venv\Scripts\python.exe -m pcb_art source add .\my_image.png

# 3. 分析 + 提示词（agent 或人来写）
.\.venv\Scripts\python.exe -m pcb_art analyze .\analysis.json
.\.venv\Scripts\python.exe -m pcb_art risks            # 四色风险 → 提示词补强
.\.venv\Scripts\python.exe -m pcb_art prompt --file .\prompt.md

# 4. 出预览 → 人工确认
.\.venv\Scripts\python.exe -m pcb_art preview --ref .\my_image.png
.\.venv\Scripts\python.exe -m pcb_art approve-preview --note "构图满意"

# 5. 分层 → 人工确认
.\.venv\Scripts\python.exe -m pcb_art layers --dry-run
.\.venv\Scripts\python.exe -m pcb_art layers
.\.venv\Scripts\python.exe -m pcb_art approve-layers

# 6. 核验目标板 → 登记 → 写板
.\.venv\Scripts\python.exe -m pcb_art eda target
.\.venv\Scripts\python.exe -m pcb_art eda new-target --yes     # 新建专用艺术板
.\.venv\Scripts\python.exe -m pcb_art to-eda --yes --verify-idempotency

# 7. 验收
.\.venv\Scripts\python.exe -m pcb_art audit-gerber
.\.venv\Scripts\python.exe -m pcb_art measure
.\.venv\Scripts\python.exe -m pcb_art gates
```

`pip install -e .` 之后可以用 `pcb-art` 代替 `python -m pcb_art`。

---

## 批量插件：`pcb-paint`（可编辑色号库）

把「原图 → Qwen 四色重绘 → 分层 → 4 个 PNG」封成一条命令，色号来自
`palettes/pcb_colors.json`（普通 JSON，可直接改，也可以用 CLI 改）。

```powershell
.\.venv\Scripts\python.exe -m pcb_paint palettes list          # 看色号库
.\.venv\Scripts\python.exe -m pcb_paint palettes set blue copper_mask "#0066CC"
.\.venv\Scripts\python.exe -m pcb_paint palettes preview       # 出一张色卡预览
.\.venv\Scripts\python.exe -m pcb_paint one .\a.jpg -p blue -o out\a
.\.venv\Scripts\python.exe -m pcb_paint batch -i D:\Pictures\二 -o D:\Pictures\二\_PCB成品 `
    --start 1 --count 5 --palettes "3:blue,8:purple" --default-palette blue
```

每张图输出 4 个 PNG，尺寸严格等于原图：

| 文件 | 内容 |
|---|---|
| `00_转换图.png` | 按色号合成的成品效果图（不透明） |
| `01_分层_丝印.png` | 丝印层，透明底 + 丝印色 |
| `02_分层_铜.png` | 阻焊覆盖下的铜，透明底 + 铺铜阻焊色 |
| `03_分层_露铜.png` | 阻焊开窗处的裸铜，透明底 + 裸铜色 |

色号是 **5 个语义位**：`substrate` 基材 / `copper` 裸铜 / `copper_mask` 铺铜阻焊 /
`mask` 阻焊（无铜区）/ `silk` 丝印。内置五种实物色卡（取样自色卡照片，**与实物有色差**）：

| 色系 | 基材 | 裸铜 | 铺铜阻焊 | 阻焊 | 丝印 |
|---|---|---|---|---|---|
| blue 蓝阻焊 | #AEAE67 | #E6BC4E | #0061BE | #002B6B | #FFFFFF |
| red 红阻焊 | #AEAE67 | #E6BC4E | #E20306 | #9B0300 | #FFFFFF |
| white 白阻焊 | #AEAE67 | #E6BC4E | #F5F5F5 | #FFFFFF | #000000 |
| black 黑阻焊 | #AEAE67 | #E6BC4E | #000000 | #111111 | #FFFFFF |
| purple 紫阻焊 | #AEAE67 | #E6BC4E | #80095A | #1A001F | #FFFFFF |

白/黑板的铺铜与无铜几乎同色，`quantize_map()` 只在量化时把 `copper_mask` 沿明度
拉开到 ΔE ≥ 18，渲染仍用原色——分层几何对，颜色仍是实物色。

### DSH 右侧栏插件

`dsh-plugin/` 是可直接安装的 DSH bundle：

- Host 注册 `pcb_palettes` / `pcb_render` 工具与 `/pcb/*` 路由（Palette / Job / Prompt / Workflow / Gallery / Comfy 六个 Service，routes 与 tools 只转发）；
- Client 在右侧栏提供「PCB 工坊」：顶部当前任务、色号库 / 生成参数 / 作品图库 / 运行记录、底部 ComfyUI/Python 状态；
- 任务持久化在 `stateDir/jobs/<job_id>/`（job.json + events.jsonl + stdout/stderr），幂等键防重复，重启标 interrupted；
- 写请求走 `/pcb/health` 下发的 CSRF token + Origin 校验，路径过 realpath + allowRoots 守卫。

安装：`plugin_manager` 的 `install_bundle` 指向 `dsh-plugin/`，刷新页面后右侧栏出现「PCB 工坊」。
文档见 `dsh-plugin/docs/`（DETAIL / API / SECURITY / TROUBLESHOOTING）。



---

## 关键设计决策

### 分层只做"忠实转换"，不替艺术家做决定

`pipeline.style: exact`（默认）：开闭运算、填孔、加粗、降噪、轮廓简化**全部关掉**，
小孤岛也不合并——原样交给嘉立创的 CAM 处理。

原因是实测出来的：同一张生成图，

| 模式 | 与理想四色逐像素一致 | 现象 |
|---|---|---|
| `flat`（带形态学清理） | 94–97% | 眼睛糊成黑块、领结被啃断、边界冒杂点 |
| `exact`（原样直转） | **100%** | 全部细节保留 |

代价是几何数量变多（一张带半调网点的图约 5800 个子路径），
窄于 5mil 的面积占比也会上升——**保真和可制造在这里是正面冲突，不是 bug**。

### 渐变交给提示词，不交给后处理

四色量化会把柔和的云彩切成两块硬色。解法不是事后加网点，而是**在提示词里要求
模型用规则点阵过渡**，由能看图的模型自己判断哪里是渐变。

（试过三版统计判据自动检测渐变：局部梯度、大小窗口明度范围、量化明度误差——
平涂图能算出 23%、生成图 77%，阈值切不开。模型看图更准。）

### 判断"图能不能做"也靠语义，不靠阈值

"白衬衫压在浅背景上会糊成一片"不能用一个绝对占比阈值来判断——线稿白底天然
90% 白。所以判据是**白区内部（腐蚀掉边缘后）的明度跨度**：
线上稿是平的（≈0），真糊的图跨度大（≈0.26）。

---

## 目录结构

```
pcb_art/
├── config.py            # 配置加载（唯一来源）
├── state.py             # 状态机 + 审批（哈希绑定）
├── project.py           # 项目生命周期 + 闸门
├── layer_specs.py       # ★ 视觉层 / 制造层语义基准
├── comfy_client.py      # ComfyUI HTTP 客户端
├── color_quantize.py    # Lab 四色量化
├── mask_processor.py    # 蒙版形态学清理与统计
├── vectorizer.py        # 蒙版 → SVG 填充路径
├── layer_mapper.py      # 量化结果 → 图层蒙版
├── pipeline.py          # 图像 → 图层总编排（flat / lineart / exact）
├── validators.py        # 几何与制造规则校验
├── manifest.py          # Layer Manifest
├── four_color.py        # 四色可做性评估 + 提示词补强
├── manufacturing.py     # 线宽/间隙/窄面积/板边距离（Gate D 数据源）
├── svg_layers.py        # SVG 解析 + 坐标换算的唯一事实来源
├── eda_bridge.py        # Run API Gateway 封装（唯一写板通道）
├── eda_preflight.py     # 目标身份 / 空板检查 / 专用艺术板登记
├── eda_idempotency.py   # 清理双回读 / 写后计数 / 幂等指纹
├── eda_write.py         # to-eda：整板一次画完
├── gerber_audit.py      # 逐层 Gerber 数值审计（Gate C）
├── gates.py             # Gate A–D 判定与报告
└── cli.py               # 命令行入口

pcb_paint/                # 批量转绘插件（`python -m pcb_paint`）
├── palette.py            # 色号库：5 色语义 / 增删改 / 色卡预览 / 提示词
├── worker.py             # 单张 / 批量：生成 → 分层 → 4 个 PNG（含 JSONL 事件）
└── cli.py                # palettes / one / batch

palettes/                 # 可编辑色号库（pcb_colors.json）+ 预览图

dsh-plugin/               # DSH 右侧栏插件「PCB 工坊」
├── index.js              # Host：装配 6 个 Service，注册 /pcb/* 与模型工具
├── client.js             # 右侧栏面板：色号库 / 生成参数 / 作品图库 / 运行记录
├── lib/services/         # Palette / Job / Prompt / Workflow / Gallery / Comfy
├── lib/runtime/          # Python 子进程 + JSONL 事件解析
├── lib/security/         # 路径守卫、CSRF / 请求校验
├── docs/                 # DETAIL / API / SECURITY / TROUBLESHOOTING
└── palettes/             # 与 Python 共用的唯一色号库路径（config 解析）

workflows/    ComfyUI API 格式工作流 + 节点映射
schemas/      JSON Schema（manifest / project / eda_task）
skills/       DSH Skill（director / pipeline / eda-builder / batch-paint）
bench/        还原度基准（输入图 + 评测脚本）
projects/     每个项目的产物（不进 git）
docs/         方案、评审、实测记录、插件文档
archive/      历史脚本（batch_to_png.py）
tests/        pytest
```

单个项目的产物：

```
projects/project_002/
├── source/original.png              # 原图，永不覆盖
├── prompts/{analysis.json,prompt_v002.md,four_color_risks.json}
├── previews/preview_00N.png
├── final/approved.png               # 人工确认后的唯一正式输入
├── layers/
│   ├── {white_silkscreen,purple_top_art,gold_exposed_copper}.{png,svg}
│   ├── dark_purple_negative.png
│   └── layer_manifest.json
├── eda/{preflight,batch_plan,execution_log,gerber_audit,manufacturing,gates}.json
├── eda/gerber_pcb_art.zip
├── reports/final_acceptance.md
└── project_state.json
```

---

## 当前实测状态（`project_002`，54×86mm 板）

| 闸门 | 状态 | 关键数值 |
|---|---|---|
| A 分层产出 | **PASS** | 覆盖率偏差 0.60 / 0.80 / 0.54 / 1.94 pp（阈值 3pp） |
| B EDA 写板 | **PASS** | 身份一致、清理回读 795→0、写后 412/306/77 全中、两次执行计数一致 |
| C Gerber | **PASS** | 各层 bbox 与源几何逐项吻合；区域数 412/306/77 全等 |
| D 可制造性 | **FAIL** | 窄面积 0.574/0.862/0.490%（通过）；**铜到板边 0.000mm**（要求 ≥0.3mm） |

Gate D 卡在"满幅出血"这一个设计取舍上：这张图把铜画到了板边。
`board.edge_strategy` 必须显式选一种（留边 / 非铜出血 / 书面豁免）才能过闸。

> 一次把铜整体内缩 0.3mm 试过，**会把图毁掉**：紫色多边形 335→105、金色 77→47，
> 因为图上大量特征细于 0.6mm。

### 批量转绘（22 张）

- 输入 `D:\Pictures\二` 22 张，全部产出 4 PNG（转换图 + 丝印 / 铜 / 露铜），尺寸跟随原图。
- 色号库：5 套实物色卡（蓝 / 红 / 白 / 黑 / 紫）+ 7 套自拟；白/黑板铺铜与无铜几乎同色，量化时沿 Lab 明度拉开 ΔE ≥ 18。
- 4/22 有已知缺陷标记（碎片、板底占比、背景同色），见 `_PCB成品/quality_report.md`。

### DSH 插件「PCB 工坊」

- 路由：`/pcb/health`、`/pcb/palettes`（GET/PUT，revision 乐观锁 409）、`/pcb/run`、`/pcb/jobs/:id`、`/pcb/jobs/:id/cancel`、`/pcb/gallery`、`/pcb/workflows`、`/pcb/file`。
- 任务：落盘 `stateDir/jobs/<job_id>/`（job.json + events.jsonl + stdout/stderr），幂等键、独立输出目录、重启标 `interrupted`。
- 安全：写请求需 `/pcb/health` 下发的 CSRF token + Origin 校验；路径过 realpath + allowRoots。
- 已验证：单张任务跑通、同参命中幂等、`force` 新建、取消、图库 23 组、工作流 3 个（映射有效）。

---

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q     # 494 passed, 1 skipped
```

重点测试保护的 invariants：

| 测试 | 保护什么 |
|---|---|
| `test_state.py` | 状态机、审批哈希绑定、闸门、原图不覆盖 |
| `test_color_quantize.py` | Lab 量化正确性与确定性 |
| `test_pipeline.py` / `test_exact_mode.py` | 分层语义、exact 不做破坏性处理、不加回孤岛合并 |
| `test_vectorizer.py` | 孔洞、evenodd、坐标映射、简化不自交 |
| `test_eda_bridge.py` | 只走封装、层过滤、错误上抛 |
| `test_eda_safety.py` | 身份/空板拒绝、清理回读、Gate 状态聚合 |
| `test_gerber_audit.py` | **负向**：Y 平移 86mm、区域翻倍、开窗出框、缺层 |
| `test_four_color.py` | 四色风险判据不误伤线稿 |
| `test_manifest.py` | schema 合规、往返一致 |

---

## 环境

- Python 3.11（`.venv`）
- ComfyUI 0.38.0 @ `127.0.0.1:8188`，Qwen Image 2.1
- 嘉立创 EDA Pro 4.1.93 + Run API Gateway 扩展
- 依赖：numpy / opencv-python-headless / Pillow / shapely / svgwrite /
  scikit-image / scipy / PyYAML / typer / rich / requests

---

## 文档

| 文档 | 内容 |
|---|---|
| [`docs/README.md`](docs/README.md) | 文档索引与阅读顺序 |
| [`docs/PROGRESS.md`](docs/PROGRESS.md) | 版本进度、每阶段验收与已知缺口 |
| [`docs/CONTRACT.md`](docs/CONTRACT.md) | 模块契约与不变量 |
| [`docs/HANDOFF.md`](docs/HANDOFF.md) | 交接文档：当前真实状态与踩坑记录 |
| [`docs/EDA-FINDINGS.md`](docs/EDA-FINDINGS.md) / [`docs/EDA-SETUP.md`](docs/EDA-SETUP.md) | EDA 实测结论与环境搭建 |
| [`docs/INTEGRATION-NOTES.md`](docs/INTEGRATION-NOTES.md) | 与 DSH / ComfyUI 的集成记录 |
| [`docs/archive/基础方案.txt`](docs/archive/基础方案.txt) | V1.0 设计方案（历史） |
| [`docs/archive/PCB-Art-Automation-V1.1-实测驱动版.md`](docs/archive/PCB-Art-Automation-V1.1-实测驱动版.md) | V1.1 实测修订（历史） |
| [`docs/archive/方案评审.md`](docs/archive/方案评审.md) | V1.0 逐条评审：哪些判断对、哪些被实测推翻 |
| [`docs/archive/还原度基准.md`](docs/archive/还原度基准.md) | 还原度、渐变网点、exact 模式的实测数据 |
| [`docs/design/UI-reference.txt`](docs/design/UI-reference.txt) | PCB 工坊界面参考（React 组件稿） |
| [`dsh-plugin/docs/DETAIL.md`](dsh-plugin/docs/DETAIL.md) | 插件功能、任务模型、事件协议 |
| [`dsh-plugin/docs/API.md`](dsh-plugin/docs/API.md) | `/pcb/*` 路由与工具参数 |
| [`dsh-plugin/docs/SECURITY.md`](dsh-plugin/docs/SECURITY.md) | 路径守卫、CSRF、限制 |
| [`dsh-plugin/docs/TROUBLESHOOTING.md`](dsh-plugin/docs/TROUBLESHOOTING.md) | 排错：崩溃、离线、403、中断 |
