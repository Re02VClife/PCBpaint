<div align="center">

# PCB Art Automation

**把一张插画变成可以直接打样的 PCB 艺术画。**

不是「AI 生图直接打板」，而是一条从视觉创作到可核验制造数据的完整链路。

<sub>Python 3.11 ｜ pytest 506 passed, 1 skipped ｜ 嘉立创 EDA Pro + ComfyUI ｜ MIT</sub>

</div>

---

## 目录

- [1. 项目概览](#1-项目概览)
- [2. 整体框架](#2-整体框架)
- [3. 设备支持](#3-设备支持)
- [4. 环境部署流程](#4-环境部署流程)
- [5. 容量预算](#5-容量预算)
- [6. 界面：PCB 工坊各部位](#6-界面pcb-工坊各部位)
- [7. 演示示例：从一张图到 4 个制造图层](#7-演示示例从一张图到-4-个制造图层)
- [8. 完整流程（阶段 A–E）](#8-完整流程阶段-ae)
- [9. 四色 → 四类制造几何](#9-四色--四类制造几何)
- [10. 两道人工闸门](#10-两道人工闸门)
- [11. 数值闸门 A–D](#11-数值闸门-ad)
- [12. EDA 写入安全（P0）](#12-eda-写入安全p0)
- [13. 关键设计决策](#13-关键设计决策)
- [14. 目录结构](#14-目录结构)
- [15. 测试与验收](#15-测试与验收)
- [16. 发布与下载](#16-发布与下载)
- [17. 已知限制](#17-已知限制)
- [18. 文档索引](#18-文档索引)

---

## 1. 项目概览

### 1.1 它解决什么问题

PCB 艺术画（把图案印在电路板上）的门槛不在「画」，而在**把视觉语义翻译成制造语义**：

| 画面上看到的 | 板上真实发生的 | 需要的文件 |
|---|---|---|
| 白色 | 丝印油墨印在阻焊之上 | 顶层丝印 |
| 金色 | **有铜 + 阻焊开窗**（露铜沉金） | 顶层铜 **+** 顶层阻焊开窗 |
| 紫红 / 蓝 / 红 | 有铜 + 阻焊覆盖 | 顶层铜 |
| 深色 | 无铜，看到基材 | 不落层 |

一张 JPG 里没有这些信息。所以本项目做的事是：**读图 → 生成四色稿 → 量化 → 矢量化 → 写成 EDA 图层 → 导出 Gerber 逐层数值验收**，每一步都有可复核的数字。

### 1.2 三个产品形态，一条内核

同一套 `pcb_art` 内核，提供了三种使用方式：

| 形态 | 入口 | 适合谁 | 产出 |
|---|---|---|---|
| **命令行流水线** | `python -m pcb_art` | 要完整闸门、Gerber 审计、EDA 写板 | 项目目录 + 制造层 + 验收报告 |
| **批量转绘** | `python -m pcb_paint` | 只想把一整个目录的插画变成分层 PNG | 每张 5 个 PNG（含基材分层）+ 色号库 |
| **右侧栏插件「PCB 工坊」** | DSH 插件 | 想点点鼠标就出图、改色号、看历史 | 与批量转绘相同，带任务与图库 |

三者共用同一份色号库、同一套分层算法、同一套事件协议。

### 1.3 三条不能跳的底线

1. **AI 生成的图不能当制造文件。** 必须过量化、布尔化、矢量化，每一步都有几何校验。
2. **四色不等于四层。** PCB 的「颜色」不是颜料，是「铜的有无」和「阻焊开窗」的组合。
3. **没有人工确认不能写 EDA。** 两道审批闸门，绑定产物 SHA256；产物一变，审批自动失效。

---

## 2. 整体框架

### 2.1 四层职责

```
┌──────────────────────────────────────────────────────────────────────┐
│  ① 视觉层   AI / 人                                                   │
│     参考图分析 · 提示词 · Qwen 生图 · 预览迭代 · 用户确认              │
├──────────────────────────────────────────────────────────────────────┤
│  ② 几何层   Python: color_quantize / mask_processor / vectorizer      │
│     Lab 四色量化 · 逐层清理 · SVG 填充路径 · 几何校验                  │
├──────────────────────────────────────────────────────────────────────┤
│  ③ 语义层   layer_specs.py + layer_manifest.json                      │
│     视觉图层 ↔ 制造层（丝印 3 / 铜 1 / 开窗 5 / 板框 11）的唯一映射    │
├──────────────────────────────────────────────────────────────────────┤
│  ④ 制造层   EdaBridge（Run API Gateway）→ Gerber → 数值审计           │
│     身份核验 · 空板检查 · 清理回读 · 分批绘制 · 保存 Reload · 验收     │
└──────────────────────────────────────────────────────────────────────┘
        ▲ 人工闸门 ①：确认预览        ▲ 人工闸门 ②：确认分层
```

> **只有经过几何校验、并被正确映射到制造层的图形，才算完成。**

### 2.2 数据流

```mermaid
flowchart TD
    A["参考图 source/original.png"] --> B["四色风险评估<br/>pcb-art risks"]
    B --> C["提示词 prompt_vNNN.md"]
    C --> D["ComfyUI + Qwen-Image 2.1<br/>四色平涂重绘"]
    D --> E["预览 previews/*.png"]
    E -->|"人工闸门 ①<br/>approve-preview"| F["final/approved.png"]
    F --> G["542dpi 画布<br/>Lab 四色量化"]
    G --> H["逐层蒙版<br/>丝印 / 铜 / 露铜 / 负空间"]
    H --> I["SVG 填充路径<br/>evenodd + 几何校验"]
    I --> J["layer_manifest.json<br/>组合哈希"]
    J -->|"人工闸门 ②<br/>approve-layers"| K["EDA 目标核验<br/>身份 / 空板 / 登记"]
    K --> L["EdaBridge 写板<br/>清理回读 → 分批绘制 → 写后计数"]
    L --> M["导出 Gerber<br/>逐层数值审计"]
    M --> N["Gate A/B/C/D<br/>PASS / FAIL / UNKNOWN / WAIVED"]
    N --> O["reports/final_acceptance.md"]
```

### 2.3 模块清单

| 层 | 模块 | 只负责 |
|---|---|---|
| 核心 | `pcb_art/state.py` | 状态机 + 审批哈希（最容易被改坏的不变量） |
| 核心 | `pcb_art/pipeline.py` | 图像 → 图层总编排（flat / lineart / exact） |
| 核心 | `pcb_art/layer_specs.py` | ★ 视觉层 ↔ 制造层的唯一语义基准 |
| 核心 | `pcb_art/color_quantize.py` | Lab 空间四色量化（确定性） |
| 核心 | `pcb_art/vectorizer.py` | 蒙版 → SVG 填充路径（孔洞、evenodd、坐标映射） |
| 核心 | `pcb_art/eda_bridge.py` | 唯一写板通道（Run API Gateway） |
| 核心 | `pcb_art/eda_preflight.py` | 身份 / 空板 / 专用艺术板登记 |
| 核心 | `pcb_art/eda_idempotency.py` | 清理双回读 / 写后计数 / 幂等指纹 |
| 核心 | `pcb_art/gerber_audit.py` | 逐层 Gerber 数值审计（Gate C） |
| 核心 | `pcb_art/gates.py` | Gate A–D 判定与报告 |
| 批量 | `pcb_paint/palette.py` | 色号库：5 个语义位 / 增删改 / 色卡预览 / 提示词 |
| 批量 | `pcb_paint/worker.py` | 单张 / 批量：生成 → 自动识色/匹配板层 → 分层 → 5 个 PNG（JSONL 事件） |
| 插件 | `dsh-plugin/index.js` | Host：装配服务、注册 `/pcb/*` 与模型工具 |
| 插件 | `dsh-plugin/client.js` | 右侧栏面板（React.createElement，无构建步骤） |

**不要跨层改**：UI 不直接调 Python 模块（只走 `/pcb/*`），`pcb_art` 不认识插件，色号库是 Python 与插件共用的一份 JSON。

---

## 3. 设备支持

### 3.1 已验证环境（本机实测，2026-12）

| 项 | 实测值 |
|---|---|
| 操作系统 | Windows 11 专业工作站版 10.0.26200 |
| CPU | AMD Ryzen 7 9700X（8 核 / 16 线程） |
| 内存 | 31.2 GB |
| GPU | NVIDIA GeForce RTX 3080 10 GB（驱动 621.01，compute 8.6） |
| Python | 3.11.4（`.venv`） |
| ComfyUI | 0.47.5 @ `127.0.0.1:8188` |
| 生图模型 | Qwen-Image 2.1（int8 UNet + qwen3vl_8b_w4a8 + VAE bf16 + turbo 6step LoRA） |
| EDA | 嘉立创 EDA Pro 4.1.126 + Run API Gateway 扩展（connector 1.22.0） |
| 宿主 | DSH Web / Desktop 右侧栏插件 |

### 3.2 支持矩阵

| 环节 | Windows | Linux | macOS |
|---|---|---|---|
| 核心流水线 `pcb_art`（纯 Python） | ✅ 已验证 | 🟡 理论可用（无平台专用代码） | 🟡 理论可用 |
| 批量转绘 `pcb_paint` | ✅ 已验证（22 张实测） | 🟡 理论可用 | 🟡 理论可用 |
| ComfyUI + Qwen-Image 2.1 | ✅ 已验证（CUDA） | 🟡 常见部署，未在本仓库实测 | ⚠️ Apple Silicon MPS 未验证 |
| 嘉立创 EDA Pro + Gateway | ✅ 已验证 | ⚠️ 有官方 Linux 版，未实测 | ⚠️ 有官方 macOS 版，未实测 |
| DSH 右侧栏插件 | ✅ 已验证 | 🟡 随 DSH 平台 | 🟡 随 DSH 平台 |

> ✅ = 本仓库有实测记录；🟡 = 无平台专用代码、理论上可跑但未验证；⚠️ = 有已知不确定项。

### 3.3 硬件要求

| 资源 | 最低 | 推荐 | 依据 |
|---|---|---|---|
| GPU 显存 | 8 GB（NVIDIA CUDA） | 12 GB+ | 实测峰值 **6.60 GB**（模型常驻时） |
| 系统内存 | 16 GB | 32 GB | ComfyUI + Python 分层同时驻留 |
| 磁盘（模型） | 20 GB 空闲 | 80 GB+ | Qwen 图像链路权重 **13.9 GB** |
| 磁盘（产物） | 1 GB 起 | 按量 | 单张 7 MB（含中间件） |
| CPU | 4 核 | 8 核+ | 分层与矢量化为单线程，瓶颈在生图 |

**纯 CPU 能不能跑？** ComfyUI 支持 CPU 推理，但 Qwen-Image 2.1（6.76 GB int8 UNet + 5.88 GB 文本编码器）在 CPU 上出图会慢一到两个数量级，本仓库**未实测**。分层阶段本身是 CPU 的，几秒完成。

### 3.4 软件要求

| 组件 | 版本 | 是否必需 | 说明 |
|---|---|---|---|
| Python | 3.11+ | 必需 | `pyproject.toml` 声明 `>=3.11` |
| ComfyUI | 0.47.x 实测 | 生图必需 | 可用远程实例，改 `comfyui.base_url` |
| Qwen-Image 2.1 权重 | int8 量化 | 生图必需 | 见 [5.2](#52-磁盘) |
| 嘉立创 EDA Pro | 4.1.93 实测 | 写板必需 | 加装 Run API Gateway 扩展 |
| DSH（DeepSeek Harness） | — | 插件形态必需 | 纯 CLI 用法不需要 |
| 板厂工艺 | JLCPCB 2 层板 | 验收依据 | 5 mil 线宽 / 0.3 mm 板边距 |

### 3.5 制造侧能力（决定「图能不能做」）

| 参数 | 值 | 来源 |
|---|---|---|
| 板框 | 54 × 86 mm（`config.yaml` 可改） | `project_002` 实测 |
| 最小特征 | 5 mil = 0.127 mm | JLCPCB 两层板能力 |
| 铜到板边 | ≥ 0.30 mm | 同上 |
| 窄特征面积占比 | < 1% | Gate D 阈值 |
| 层数 | 2 层（顶层丝印 / 铜 / 阻焊开窗 + 板框） | 本流水线当前范围 |

> 换板厂或换工艺，要同步改 `config.yaml` 里的 `copper_edge_clearance_mm` / `min_feature_mil` / `max_narrow_area_ratio`，并重跑 Gate D。

---

## 4. 环境部署流程

### 4.1 前置清单

- [ ] Python 3.11 可用（`py -3.11 --version`）
- [ ] NVIDIA 驱动 + CUDA 可用的 GPU（`nvidia-smi` 能出表）
- [ ] 嘉立创 EDA Pro 已安装并能打开工程
- [ ] 磁盘至少 20 GB 空闲（放 Qwen 权重）

### 4.2 Python 侧

```powershell
git clone https://github.com/Re02VClife/PCBpaint.git
cd PCBpaint

py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 安装为可执行命令（pcb-art / pcb-paint）
.\.venv\Scripts\python.exe -m pip install -e .
```

### 4.3 ComfyUI + Qwen-Image 2.1

ComfyUI 独立安装（本机在 `E:\comfyui`），启动后监听 `127.0.0.1:8188`。工作流需要的四个权重：

| 角色 | 文件 | 体积 |
|---|---|---|
| 扩散模型 | `qwen_image_2.1_int8_convrot.safetensors` | 6.76 GB |
| 文本编码器 | `qwen3vl_8b_w4a8.safetensors` | 5.88 GB |
| VAE | `qwen_image_2.1_vae_bf16.safetensors` | 0.63 GB |
| 加速 LoRA | `Qwen-Image-2.1-viggle-turbo-v0.3-6step-lora-r128.safetensors` | 0.63 GB |

分别放进 `ComfyUI/models/{diffusion_models,text_encoders,vae,loras}/`。

```powershell
# 起服务（后台常驻）
cd E:\comfyui
.\.venv\Scripts\python.exe main.py --listen 127.0.0.1 --port 8188
```

验证：

```powershell
curl.exe http://127.0.0.1:8188/system_stats   # 应返回 JSON，含 device 名
```

### 4.4 工作流与节点映射

仓库自带 API 格式工作流，**不需要在 ComfyUI 界面里搭图**：

```powershell
workflows/
├── qwen_image_edit_api.json       # 生图主工作流（30 个节点）
├── qwen_image_finalize_api.json   # 收尾工作流
└── node_mapping.json              # 语义名 → 节点 id 的映射
```

`config.yaml` 里指定：

```yaml
comfyui:
  base_url: http://127.0.0.1:8188
  timeout: 900
  poll_interval: 2
  workflows:
    edit: ./workflows/qwen_image_edit_api.json
    finalize: ./workflows/qwen_image_finalize_api.json
  node_mapping: ./workflows/node_mapping.json
```

映射有效性由插件检查（「生成参数 → ComfyUI 工作流」显示「✓ 有效」/「节点映射无效」），也可以用 `pcb_art doctor` 一并看 ComfyUI 连通性。

换了自定义工作流，就要同步改 `node_mapping.json`，否则面板会禁用启动。

### 4.5 嘉立创 EDA + Run API Gateway

1. 安装嘉立创 EDA Pro（4.1.126 实测）。
2. 在 EDA 里启用 **Run API Gateway** 扩展（写入通道 `POST http://127.0.0.1:4962x/execute`，端口自动发现）。
3. 打开目标工程，新建一块**专用艺术板**（无器件 / 走线 / 焊盘 / 过孔 / 字符串）。

```powershell
.\.venv\Scripts\python.exe -m pcb_art eda target              # 看当前窗口连的是哪个工程/板
.\.venv\Scripts\python.exe -m pcb_art eda new-target --yes    # 新建并登记专用艺术板
```

> 旧文档里的 `easyeda-agent` MCP 通道（60832）在 EDA Pro 4.1.93 上握手后立即 EOF，**已不可用**，只保留 `pcb_art doctor` 的诊断。

### 4.6 DSH 右侧栏插件

`dsh-plugin/` 是一个可直接安装的 DSH bundle：

```text
plugin_manager({ action: "install_bundle", target: "<仓库绝对路径>/dsh-plugin" })
```

或用 Release 里的 `dsh-pcb-paint-<version>.zip` 解压后指向解压目录。安装后刷新页面，右侧栏出现「PCB 工坊」。

插件需要知道 Python 与色号库在哪：

| 配置 | 默认 | 说明 |
|---|---|---|
| `projectDir` | 仓库根 | 决定 `palettes/pcb_colors.json` 位置 |
| `pythonPath` | `<projectDir>/.venv/Scripts/python.exe` | 跑 `pcb_paint` 的解释器 |
| `inputDir` / `outputDir` | 见 `config.yaml` | 原图目录 / 产物目录 |
| `comfyUrl` | `http://127.0.0.1:8188` | 面板底部状态灯用它探活 |

### 4.7 自检

```powershell
.\.venv\Scripts\python.exe -m pcb_art doctor
```

输出三块状态：配置、ComfyUI、EDA bridge。再看插件：

```powershell
curl.exe http://127.0.0.1:<DSH端口>/pcb/health
```

返回里的 `comfy.online` / `comfy.device` / `paletteRevision` 就是面板底部状态灯的数据源。

### 4.8 常见部署故障

| 现象 | 原因 | 处理 |
|---|---|---|
| `doctor` 显示 ComfyUI 离线 | 服务没起 / 端口不是 8188 | `curl.exe http://127.0.0.1:8188/system_stats` |
| 面板「启动」按钮灰着 | 工作流节点映射无效 | 检查 `node_mapping.json` 与工作流节点 id |
| 写板报身份不一致 | 目标工程/板 UUID 与登记不符 | `pcb_art eda target` 重新登记，`--yes` 不能绕过 |
| 写板报非空板 | 板上已有器件/走线 | 新建专用艺术板，或 `--force-into-nonempty` + 二次确认 |
| 分层产物被拒 | 审批哈希与新产物不一致 | 重新 `approve-layers` |
| `/pcb/*` 返回 403 | 缺 CSRF token 或 Origin 不对 | 前端从 `/pcb/health` 取 token；跨域直接用会拒 |

---

## 5. 容量预算

预算分三块：**算力**（显存/内存/时间）、**磁盘**、**板面**（几何密度与可制造性）。

### 5.1 显存与内存（实测）

| 场景 | GPU 显存占用 | 备注 |
|---|---|---|
| ComfyUI 空闲常驻 | 3.70 GB / 10 GB | 模型已加载、无任务 |
| 单张出图峰值 | **6.60 GB / 10 GB** | RTX 3080，Qwen-Image 2.1 int8 |
| 冷启动首张 | 2.97 GB | 模型未完全驻留时的下限观测 |
| Python 分层阶段 | 不占显存 | 纯 CPU（numpy / opencv / shapely） |

**留出余量**：显存 8 GB 的卡可以跑（实测峰值 6.60 GB + 驱动开销），但并行跑别的显存任务会 OOM。批量任务是**串行队列**（`maxConcurrentJobs: 1`），不会叠加显存。

### 5.2 磁盘

| 项 | 体积 | 说明 |
|---|---|---|
| Qwen-Image 2.1 四件权重 | **13.9 GB** | UNet 6.76 + CLIP 5.88 + VAE 0.63 + LoRA 0.63 |
| ComfyUI `models/` 全目录 | 61.9 GB | 本机还放了别的模型，可裁到 14 GB |
| Python `.venv` | 368 MB | 全部运行依赖 |
| 仓库本身 | ~12 MB（含文档与截图） | `.git` 11.3 MB |
| 单张产物（4 PNG） | 92 KB ~ 288 KB | 取决于画面复杂度 |
| 单张中间件 `_work/` | 4.1 ~ 6.7 MB | 生成稿 PNG + 三个 SVG + manifest |
| 单张合计 | **4.2 ~ 7.0 MB** | 主要成本是 SVG 与生成稿 |
| `projects/`（历史项目） | 28.2 MB | 每个项目含预览、分层、EDA 报告 |

### 5.3 时间（实测）

| 阶段 | 耗时 | 说明 |
|---|---|---|
| ComfyUI 出图 | 42 ~ 48 s | 1024~1280 长边，6 step turbo LoRA |
| 四色量化 + 分层 + 4 PNG | 2 ~ 3 s | 2.1 MP 画布 |
| 单张端到端 | **44.3 s / 50.3 s** | 两次实测（不同画幅） |
| 22 张批量（历史） | 约 18 min | 串行，平均 48 s/张 |

规模估算（串行）：

| 规模 | 时间 | 磁盘 |
|---|---|---|
| 1 张 | ~50 s | ~7 MB |
| 10 张 | ~8 min | ~70 MB |
| 22 张 | ~18 min | ~150 MB |
| 100 张 | ~1.4 h | ~700 MB |
| 1000 张 | ~14 h | ~7 GB |

### 5.4 板面与几何容量

工作分辨率由板框和 DPI 决定（`config.yaml: board`）：

```
像素宽 = 板宽(mm) / 25.4 × dpi = 54 / 25.4 × 542 ≈ 1152 px
像素高 = 板高(mm) / 25.4 × dpi = 86 / 25.4 × 542 ≈ 1835 px
```

| 项 | 值 | 备注 |
|---|---|---|
| 板框 | 54 × 86 mm | 可改 |
| 画布 | 1152 × 1835 px = **2.11 MP** | 542 dpi |
| 1 px | 0.0469 mm | 542 dpi 的倒数 |
| 最小特征 5 mil | 0.127 mm ≈ **2.7 px** | 低于此宽度的线条不可制造 |
| 板边留白 0.3 mm | ≈ **6.4 px** | Gate D 判定 |
| 实测图形数 | 丝印 306 / 铜 412 / 开窗 77 | `project_002` Gerber 区域数 |
| 实测覆盖率 | 基材 65.0% / 铺铜 15.9% / 裸铜 1.3% / 丝印 17.8% | 演示图 `03_liz` |
| 碎片提示线 | 30000（`validation.max_fragments`） | 超过只提示，**不阻断分层、不参与闸门、不影响写板** |

**为什么是 542 dpi 而不是 300 dpi？** 300 dpi 时 54 mm 板只有 638 px 宽，头发高光带、眼白这类 5~8 px 的细节会被抗锯齿切碎；542 dpi 后同样的细节有 8~14 px，量化能稳定连成片。EDA 用 mil 几何，与 DPI 无关。

### 5.5 一张速查表

| 你手上有 | 能跑什么 | 大概要多久 |
|---|---|---|
| 8 GB 显存 + 16 GB 内存 + 20 GB 磁盘 | 单张 / 小批量（≤ 20 张） | 1 张 50 s |
| 12 GB 显存 + 32 GB 内存 + 80 GB 磁盘 | 大批量（100+ 张）+ EDA 写板 | 100 张 1.4 h |
| 无 GPU | 只能跑分层（跳过生图） | 2~3 s/张 |

---

## 6. 界面：PCB 工坊各部位

「PCB 工坊」是 DSH 右侧栏插件，四个分区在同一个面板里切换，顶部常驻当前任务条，底部常驻环境状态灯。

### 6.1 顶部：品牌头 + 常驻任务条

面板顶部固定显示「当前任务」：任务 id、状态徽标、进度条、成功/失败计数。点「新建」直接回到生成参数。

![顶部任务条](docs/images/ui/taskbar.png)

### 6.2 色号库（Tab 1）

11 套色系分两组：**5 套实物取样色卡**（蓝 / 红 / 白 / 黑 / 紫）+ **6 套自拟**（青瓷 / 樱粉 / 砂金 / 紫罗兰 等）。每套 5 个语义位，点 hex 直接改、立即写盘（`palettes/pcb_colors.json`，带 revision 乐观锁）。

每个色号前有**勾选框**，默认全选。取消勾选后，之后生成 / 重渲的成品图不再绘制该颜色：原区域露出下层颜色，例如取消「基材」后，原本 5 色的成品会变为 4 色；至少要保留一种颜色。勾选状态存为色号库里的 `enabled` 字段，改过勾选后同一请求会生成新任务，不会命中旧色卡的幂等结果。

![色号库：实物取样色卡](docs/images/ui/palettes.png)

![色号库：自拟色系](docs/images/ui/palettes-custom.png)

| 语义位 | 含义 | 落层 |
|---|---|---|
| `substrate` 基材 | FR-4 环氧玻璃纤维基板底色 | 不落层（背景） |
| `copper` 裸铜 | 沉金/喷锡露铜焊盘与金属区域 | 铜 + 开窗 |
| `copper_mask` 铺铜阻焊 | 大面积覆铜区覆盖阻焊油墨后的呈色 | 铜 |
| `mask` 阻焊 | 无铜基材区覆盖阻焊油墨后的呈色 | 不落层 |
| `silk` 丝印 | 阻焊层表面字符与矢量图形油墨 | 丝印 |

### 6.3 生成参数（Tab 2）

两种模式：**批量**（按目录 + 范围跑）与**单张**（拖入 / 粘贴 / 选文件 / 从图库选）。

![生成参数：批量模式](docs/images/ui/params-batch.png)

![生成参数：单张模式](docs/images/ui/params-single.png)

单张模式支持四种图片来源：

| 来源 | 行为 |
|---|---|
| 拖入文件 | Desktop 下用 `webUtils.getPathForFile` 换真实路径，**零副本** |
| `Ctrl+V` 粘贴 | 剪贴板截图没有源文件 → 落一份到 `stateDir/imports/` |
| 「选择图片…」 | 同上（浏览器形态会复制一份，Desktop 不复制） |
| 「从图库选」 | 直接选原图目录里的已有图片 |

默认提示词是**平涂风格 · 自由五色**：按 `docs/style-prompts/平涂风格.md` 的 23 张参考图归纳出「现代二次元平涂插画海报」共性——硬边色块平涂、成束长发、平面背景、强剪影；以原图为准、严格只用 5 种颜色，但不写死具体色号（由生图模型自由发挥）。生成后软件自动识别 5 个色区，并匹配到成品色号库的 5 个板层角色（丝印 / 裸铜 / 铺铜阻焊 / 阻焊 / 基材）。自动匹配只是起点：在「运行记录」展开「五色 → 板层」即可用下拉框逐个改角色（选到已占用的角色会自动对调），改完立即重渲，**不重新生图**。

### 6.4 ComfyUI 工作流与节点映射

工作流下拉框会显示「✓ 有效」，下方列出映射到的节点（只读白名单）。映射无效时启动按钮禁用。

![ComfyUI 工作流与节点映射](docs/images/ui/workflow.png)

### 6.5 提示词库（弹层）

「提示词配置 → 管理」打开：多套提示词保存 / 套用 / 覆盖 / 删除，可选色系标签；与「自由五色默认提示词」是两回事。快捷键与输入框都是内联的（`window.prompt()` 在 Electron 里不可用，见 [17](#17-已知限制)）。

![提示词库](docs/images/ui/prompt-library.png)

### 6.6 作品图库（Tab 3）

三类视图：**原图 / 生成图 / 成品**。成品分组展示（转换图 + 分层丝印 + 分层铜 + 分层露铜 + 分层基材），带灯箱与「在资源管理器中显示」。

![作品图库：成品 4 件套](docs/images/ui/gallery.png)

![作品图库：滚动到单组](docs/images/ui/gallery-detail.png)

### 6.7 运行记录（Tab 4）

任务列表（状态 / 模式 / 色系 / 进度）+ 选中任务的详情：输出目录、统计、每张图的状态与「五色 → 板层」映射编辑器、日志尾部、删除。每个新任务的成功作品都会带 5 个色区（id / hex / 占比）与自动匹配结果，可手动调整后重渲。

![运行记录](docs/images/ui/runs.png)

底部状态灯常驻：`ComfyUI 在线` / `Python` / 当前原图目录。

### 6.8 图像编辑模块（生成后）

「运行记录」任务行右上角的 **✎ 编辑**（选中任务后详情底部也有 **✎ 图像编辑**）打开一个全屏编辑弹窗（`GET/PUT /pcb/edit`）。它**不重新调用模型、不改 `_work/generated.png`**，只从基线色区图重放编辑并重渲成品 PNG。

- **大图视图切换**：画布上方有「色块编辑 / 成品预览」两个切换按钮。色块编辑用于手绘和框选；成品预览只读显示当前 `00_转换图.png`，保存或切换 PCB 色系后自动按新 revision 刷新。点任意画笔或矩形框选会回到色块编辑视图。
- **PCB 色系切换**：右侧「PCB 色系」下拉列出色号库的 11 套色系（`GET /pcb/palettes`），可随时换到红 / 白 / 黑等配色。切换会带 `palette: slug` 走 `PUT /pcb/edit`，按新色号重渲成品并把新快照写回 `_work/color_regions.json`，**不改生成色区、笔画与过渡区**；之后普通编辑沿用新色系。色系有停用颜色时仍按停用规则渲染。
- **色卡节点图（拖线绑定，支持多对一）**：右侧编辑栏把 5 个生成色区（`c1…c5`，带 hex / 占比）和 5 个 PCB 色（基材 / 裸铜 / 铺铜阻焊 / 阻焊 / 丝印）画成左右两列节点。**从生成色卡右侧圆点按住拖到 PCB 色卡节点**即可建立绑定：一个生成色可拖出多条线连到多个 PCB 色（一对多），多个生成色也可拖到同一个 PCB 色（多对一）。**点击连线可断开**；连线按生成色 hex 着色，角色节点显示当前入线数。点生成色节点可把它设为当前画笔色区。保存后角色蒙版按「绑定的色区并集」重建，`color_regions.bindings` 记录当前绑定，`mapping` 仍是生成时的旧 1:1 记录；至少要保留一个绑定，也可「恢复自动匹配」回默认一对一。
- **柳叶笔 / 圆头笔 / 橡皮**：在色块图上按住拖动即可改色块区域。柳叶笔是从起点到终点的两端尖、中间胖的梭形；圆头笔自由画；橡皮恢复该处的基线色区。每次松开自动保存并重渲，可「撤销上一笔」。笔画以 `strokes[]` 的矢量点存进 `_work/editor/state.json`，每次从 `_work/editor/base_labels.png` 重放，所以撤销就是去掉最后一笔。
- **波点过渡模块**：可点「自动挑局部过渡斑块」，也可点「▭ 矩形过渡区」在图上框选。**自动建议不再沿所有色区边界铺满网点**：它会在相邻色区的边界上只挑少量局部连通斑块（总面积受限），交接层跟随两侧生成色区当前绑定的角色，并可调「过渡带宽」；需要指定位置或手选交接层时用矩形框选。每个过渡区独立设置 **波点大小**（0.4–2.2×，覆盖率幂次）、**点间距**（px）、**排列角度**（°）、**渐变率**（0.2–4×，越大越集中到中部）；手动框选的区还可手选交接图层 **A → B**。参数先本地改，再点顶部「应用并重渲」。
- **灰度决定墨点**：每个过渡区先求它覆盖的两个角色蒙版的欧氏距离场 `s = dA - dB`，在过渡区里归一化得到 `t`（A 侧 0 → B 侧 1，再经渐变率拉弯）。取两个交接图层真实色号的 sRGB 相对亮度：**深色做墨点、浅色做底**；目标灰度取 `ga*(1-t)+gb*t`，由此算深色覆盖 `cov=(亮-混合)/(亮-深)`，点大小再按 `cov^(1/点大小)` 调。最后用旋转的点阵阈值场 `(cos 2πu + cos 2πv + 2)/4 < cov` 画波点；网距/角度就是上方的 pitch / angle，`u,v` 是旋转后的坐标。两个交接层有一个在色卡里被停用、或者框内没有同时覆盖两层时，该过渡区跳过并给 warning。
- **生成时让模型标出过渡区**：生成参数页的提示词下方有「让模型标出过渡区（仅本次生成）」勾选项，会在本次提示词末尾追加一段：只用相邻两色的小圆点带标出需要的渐变。它是**生成引导**，不保证模型稳定输出可精确解析的波点带；实际进入图层的过渡区仍以编辑器的「自动挑局部过渡斑块 / 矩形框选」为准，之后可再调参数。
- **落盘**：`_work/editor/state.json`（bindings / strokes / transitions / revision）、`base_labels.png`（基线色区索引图）、`labels.png`（当前色区图）；成品 `00_转换图.png` + 4 张分层 PNG 重写。**手工编辑会让旧 `layer_manifest.json` / *.svg 失效并删除**——本模块只重渲 PNG 预览，不重新生成 EDA/制造终稿；需要制造终稿请从干净的五色稿重走分层流程。

---

## 7. 演示示例：从一张图到 4 个制造图层

一次真实跑通，输入素材就在仓库里（`bench/images/03_liz.jpg`），你可以自己复跑。

### 7.1 输入

![输入参考图](docs/images/demo/source.jpg)

1152 × 1835 px 的插画。注意这个尺寸正好是 **54 × 86 mm 板 @ 542 dpi** 的画布尺寸。

### 7.2 操作

**面板方式**：右侧栏「PCB 工坊」→ 生成参数 → 单张 → 拖入这张图 → 默认色系「蓝阻焊」→ 启动单张生成。

**命令行方式**（等价）：

```powershell
.\.venv\Scripts\python.exe -m pcb_paint one .\bench\images\03_liz.jpg -p blue -o .\out\03_liz
```

### 7.3 中间产物：Qwen 四色重绘

ComfyUI 按色系默认提示词把它重绘成严格四色平涂（不允许第五种颜色）：

![Qwen 四色重绘](docs/images/demo/generated.png)

### 7.4 输出：4 个 PNG

| 文件 | 内容 | 体积 |
|---|---|---|
| `00_转换图.png` | 按色号合成的成品效果图（不透明） | 119.9 KB |
| `01_分层_丝印.png` | 丝印层，透明底 + 丝印色 | 69.5 KB |
| `02_分层_铜.png` | 阻焊覆盖下的铜，透明底 + 铺铜阻焊色 | 78.4 KB |
| `03_分层_露铜.png` | 阻焊开窗处的裸铜，透明底 + 裸铜色 | 18.6 KB |

> 下面展示的分层图垫了深色板底，因为原始产物是 **RGBA 透明底**，白色丝印直接放白底页面会看不见。

| 转换图 | 分层 · 丝印 | 分层 · 铜 | 分层 · 露铜 |
|---|---|---|---|
| ![](docs/images/demo/00-converted.png) | ![](docs/images/demo/01-silk-board.png) | ![](docs/images/demo/02-copper-board.png) | ![](docs/images/demo/03-gold-board.png) |

### 7.5 实测数据

| 指标 | 值 |
|---|---|
| 任务 id | `job_20261209_224352_c75d58` |
| 端到端耗时 | **50.3 s**（出图 48 s + 分层 2 s） |
| 显存峰值 | 6.60 GB / 10 GB |
| 覆盖率 基材 / 铺铜 / 裸铜 / 丝印 | 65.0% / 15.9% / 1.3% / 17.8% |
| 连通块数 丝印 / 铜 / 金 | 1020 / 6221 / 139 |
| 产物总体积 | 7.0 MB（4 PNG 287 KB + 中间件 6.7 MB） |

同一天另一张彩色插画（`506px-壁纸-2024香奈美夏日2.jpg`，506 × 900）的对照：

| 指标 | 03_liz（线稿风） | 夏日（彩色插画） |
|---|---|---|
| 耗时 | 50.3 s | **44.3 s** |
| 4 PNG 体积 | 287 KB | **92 KB** |
| 基材 / 铺铜 / 裸铜 / 丝印 | 65.0 / 15.9 / 1.3 / 17.8 % | 38.3 / 25.4 / 1.6 / 34.8 % |
| 碎片 丝印 / 铜 / 金 | 1020 / 6221 / 139 | 378 / 1349 / 61 |

**读法**：彩色插画色块大、几何干净（碎片少一个量级）；线稿风线条多，丝印层连通块翻倍——不是 bug，是画面本身的性质。

### 7.6 产物落盘结构

```text
<outputDir>/job_20261209_224352_c75d58/
├── 00_转换图.png               # 合成效果图（不透明）
├── 01_分层_丝印.png            # 以下三张均为 RGBA 透明底
├── 02_分层_铜.png
├── 03_分层_露铜.png
└── _work/                     # 中间件，排查用
    ├── generated.png          # Qwen 生成稿
    ├── fitted.png             # 贴合板框后的画布
    ├── prompt.md              # 本次实际使用的提示词
    ├── layers/
    │   ├── white_silkscreen.{png,svg}
    │   ├── purple_top_art.{png,svg}
    │   ├── gold_exposed_copper.{png,svg}
    │   ├── dark_purple_negative.png
    │   └── layer_manifest.json
    └── diagnostics/
```

---

## 8. 完整流程（阶段 A–E）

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

## 9. 四色 → 四类制造几何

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

**只有开窗而没有下方铜，不会产生裸铜。** 所以流水线带一条硬校验：开窗区域内没有对应铜的像素必须为 **0**。板框（11）用闭合 `L` 多边形单独绘制。

---

## 10. 两道人工闸门

```
PREVIEW_READY → [🔒 确认预览] → PREVIEW_APPROVED → LAYERS_READY
              → [🔒 确认分层] → LAYERS_APPROVED → EDA_TARGET_VERIFIED → ...
```

- 闸门 1：`approve-preview` 把选中的预览提升为 `final/approved.png`
- 闸门 2：`approve-layers` 绑定 `layer_manifest.json` + 全部层文件的**组合哈希**
- 产物被改 → 立即拒绝，报「审批与新产物不一致」
- 重新确认预览 → 旧的分层审批自动作废，EDA 阶段状态回退

> `approve-*` 只能由人触发。agent 不得代签，也不得改审批哈希。

---

## 11. 数值闸门 A–D

核心原则：**调用成功不是验收成功。**

| 闸门 | 验什么 | 关键判据 |
|---|---|---|
| **A 分层产出** | 覆盖率偏差、纹理策略（碎片数只统计提示，**不参与判定**） | 每层相对「理想四色」偏差 < 3pp |
| **B EDA 写板** | 身份、空板、清理、计数、BBox、幂等 | 回读数量 == 期望；两次执行计数一致 |
| **C Gerber** | 逐层区域数、坐标范围、开窗配对 | bbox 与源几何吻合且在板框内 |
| **D 可制造性** | 窄特征面积占比、板边间距、最小线宽 | 窄于 5 mil 面积 < 1%；铜到板边 ≥ 0.3 mm |

每项结果只能是四种之一，**`UNKNOWN` 不得自动转成 `PASS`**：

`PASS` 达标 ｜ `FAIL` 不达标 ｜ `UNKNOWN` 测不出 ｜ `WAIVED` 有书面豁免

为什么不能只看 DRC：**EasyEDA 的 DRC 对 netless 填充不检查。** 实测两个 5×5 mm 铜填充相距 0.02 mm，`check()` 仍返回 0 违规。所以可制造性必须自己量——按**面积占比**算，而不是看「最细一处」。

---

## 12. EDA 写入安全（P0）

写入通道是嘉立创 EDA 自带的 **Run API Gateway 扩展 + 项目自有 `EdaBridge`**（`POST http://127.0.0.1:4962x/execute`，端口自动发现）。
旧的 `easyeda-agent` MCP 通道（60832）只用来做诊断（`pcb_art doctor` 的 `easyeda` 段），**不是写板通道**——`doctor` 报 `connector_missing` 不代表写板不可用。

写板前必须全部通过：

| 检查 | 不通过时 |
|---|---|
| 工程 UUID + PCB 文档 UUID 与项目登记一致 | 拒绝（`--yes` 不能绕过） |
| 目标板为空（器件/走线/焊盘/过孔/字符串均为 0） | 拒绝，除非 `--force-into-nonempty` 且二次确认 |
| 清理后目标层回读为 0 | 立即终止，禁止继续绘制 |
| 写后每层计数 == 期望 | Gate B 判 FAIL |

**清理不信返回值**：`clear_all` 曾经因过滤条件写错而静默返回 `{fills: 0}`，实际一个都没删，于是「重画」变成「叠画三套」，直到 Gerber 区域数翻倍才暴露。

---

## 13. 关键设计决策

### 分层只做「忠实转换」，不替艺术家做决定

`pipeline.style: exact`（默认）：开闭运算、填孔、加粗、降噪、轮廓简化**全部关掉**，小孤岛也不合并——原样交给嘉立创的 CAM 处理。

原因是实测出来的：同一张生成图，

| 模式 | 与理想四色逐像素一致 | 现象 |
|---|---|---|
| `flat`（带形态学清理） | 94–97% | 眼睛糊成黑块、领结被啃断、边界冒杂点 |
| `exact`（原样直转） | **100%** | 全部细节保留 |

代价是几何数量变多（一张带半调网点的图约 5800 个子路径），窄于 5mil 的面积占比也会上升——**保真和可制造在这里是正面冲突，不是 bug**。

### 渐变交给提示词，不交给后处理

四色量化会把柔和的云彩切成两块硬色。解法不是事后加网点，而是**在提示词里要求模型用规则点阵过渡**，由能看图的模型自己判断哪里是渐变。

（试过三版统计判据自动检测渐变：局部梯度、大小窗口明度范围、量化明度误差——平涂图能算出 23%、生成图 77%，阈值切不开。模型看图更准。）

### 判断「图能不能做」也靠语义，不靠阈值

「白衬衫压在浅背景上会糊成一片」不能用一个绝对占比阈值来判断——线稿白底天然 90% 白。所以判据是**白区内部（腐蚀掉边缘后）的明度跨度**：线稿是平的（≈0），真糊的图跨度大（≈0.26）。

---

## 14. 目录结构

```
pcb_art/                # 核心流水线（状态机 / 量化 / 矢量 / 写板 / 审计 / 闸门）
pcb_paint/              # 批量转绘插件：palette / worker / cli
palettes/               # 唯一色号库 pcb_colors.json（UI 与 CLI 共写，revision 锁）
dsh-plugin/             # DSH 右侧栏插件「PCB 工坊」
├── index.js            # Host：装配服务 + 注册 /pcb/* 与模型工具
├── client.js           # 右侧栏面板（React.createElement，无构建）
├── lib/services/       # palette / job / prompt / prompt-library / preset / workflow / gallery / comfy / fs / import
├── lib/security/       # path-guard / request-validator（CSRF + Origin）
├── lib/runtime/        # python-runner + event-parser
└── docs/               # DETAIL / API / SECURITY / TROUBLESHOOTING
workflows/              # ComfyUI API 格式工作流 + node_mapping.json
schemas/                # JSON Schema（manifest / project / eda_task）
skills/                 # DSH Skill（director / pipeline / eda-builder / batch-paint）
bench/                  # 还原度基准（输入图 + 评测脚本）—— 演示用的 03_liz 在这里
docs/                   # 方案、评审、实测记录、界面截图（docs/images）
tests/                  # pytest（507 项）
projects/               # 每个项目的产物（不进 git）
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

## 15. 测试与验收

```powershell
.\.venv\Scripts\python.exe -m pytest        # 506 passed, 1 skipped（合计 507）
.\.venv\Scripts\python.exe -m pcb_art doctor
```

> 不要加 `-q`：`pyproject.toml` 的 `addopts` 已含 `-q`，再加一次等于 `-qq`，会吞掉最后的统计行。

重点测试保护的不变量：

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
| `test_pcb_paint.py` | 量化、白板同色分离、色号库迁移、revision 锁、事件协议 |

---

## 16. 发布与下载

每次发版在 [Releases](https://github.com/Re02VClife/PCBpaint/releases) 挂四类资产：

| 资产 | 内容 | 用法 |
|---|---|---|
| `PCBpaint-1.3.2-source.zip` | 完整源码快照（含 `workflows/` `palettes/` `config.yaml` `docs/`） | 解压即用，配 `.venv` 后按第 4 章走 |
| `pcb_art_automation-1.3.2-py3-none-any.whl` | Python 包（含 `pcb-art` / `pcb-paint` 命令） | `pip install <whl>` |
| `pcb_art_automation-1.3.2.tar.gz` | 源码包 | `pip install <tar.gz>` |
| `dsh-pcb-paint-0.1.0.zip` | DSH 插件 bundle（30 个文件，76 KB） | `plugin_manager install_bundle` 指向解压目录 |
| `demo-03-liz-4png.zip` | 演示产物：4 个 PNG + 生成稿 + 实际提示词 | 直接看分层结果 |

**推荐路线**：下 `source.zip` → 按 [4.2](#42-python-侧) 建 venv 装依赖 → `pcb_art doctor`。源码包自带工作流与配置，不需要额外准备。

**独立装 wheel**（例如嵌进别的项目）：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install pcb_art_automation-1.3.2-py3-none-any.whl

# wheel 只含 Python 包，config.yaml 与 workflows/ 要自己备，用 -c 显式指定
.\.venv\Scripts\python.exe -m pcb_art -c .\config.yaml doctor
```

> ComfyUI 权重、嘉立创 EDA、DSH 插件这三样仍需按 [第 4 章](#4-环境部署流程) 单独准备——它们不是 Python 依赖。

---

## 17. 已知限制

- **只覆盖 2 层板顶层**：丝印 / 铜 / 阻焊开窗 + 板框。不做阻焊桥、不做多层、不做阻抗。
- **色号是取样值，不是实物保证**：色卡取自实物照片，与真实板材有批次色差，下单前以板厂打样为准。
- **白 / 黑板铺铜与无铜几乎同色**：量化时沿 Lab 明度拉开 ΔE ≥ 18 好让分层几何正确，但视觉效果仍接近实物。
- **批量任务串行**：`maxConcurrentJobs: 1`，不支持并发。
- **图库资产化未完成**：作品还没有 `asset.json`（sourceHash / seed / 提示词版本 / EDA 状态）。
- **工作流参数只读**：面板能看节点，不能改 `steps` / `resolution` 并写回工作流文件。
- **`window.prompt()` 在 Electron 不可用**：DSH Desktop 里直接返回 `null`，所以插件所有取名都用内联输入框。
- **`/pcb/*` 无会话认证**：不带 cookie 可读 health / palettes / jobs / gallery / file，服务同时监听局域网地址。仅建议内网使用。
- **Gate D 的板边判据没得含糊**：满幅出血的图必须显式选 `edge_strategy`（留边 / 非铜出血 / 书面豁免），否则 FAIL。

---

## 18. 文档索引

| 文档 | 内容 |
|---|---|
| [`docs/README.md`](docs/README.md) | 文档索引与阅读顺序 |
| [`docs/PROGRESS.md`](docs/PROGRESS.md) | 版本进度、每阶段验收与已知缺口 |
| [`docs/CONTRACT.md`](docs/CONTRACT.md) | 模块契约与不变量 |
| [`docs/HANDOFF.md`](docs/HANDOFF.md) | 交接文档：当前真实状态与踩坑记录 |
| [`docs/EDA-FINDINGS.md`](docs/EDA-FINDINGS.md) / [`docs/EDA-SETUP.md`](docs/EDA-SETUP.md) | EDA 实测结论与环境搭建 |
| [`docs/INTEGRATION-NOTES.md`](docs/INTEGRATION-NOTES.md) | 与 DSH / ComfyUI 的集成记录 |
| [`docs/UI-OPT-CONTRACT.md`](docs/UI-OPT-CONTRACT.md) | UI 优化轮次契约 |
| [`dsh-plugin/docs/DETAIL.md`](dsh-plugin/docs/DETAIL.md) | 插件功能、任务模型、事件协议 |
| [`dsh-plugin/docs/API.md`](dsh-plugin/docs/API.md) | `/pcb/*` 路由与工具参数 |
| [`dsh-plugin/docs/SECURITY.md`](dsh-plugin/docs/SECURITY.md) | 路径守卫、CSRF、限制 |
| [`dsh-plugin/docs/TROUBLESHOOTING.md`](dsh-plugin/docs/TROUBLESHOOTING.md) | 排错：崩溃、离线、403、中断 |
| [`docs/archive/基础方案.txt`](docs/archive/基础方案.txt) | V1.0 设计方案（历史） |
| [`docs/archive/PCB-Art-Automation-V1.1-实测驱动版.md`](docs/archive/PCB-Art-Automation-V1.1-实测驱动版.md) | V1.1 实测修订（历史） |
| [`docs/archive/方案评审.md`](docs/archive/方案评审.md) | V1.0 逐条评审：哪些判断对、哪些被实测推翻 |
| [`docs/archive/还原度基准.md`](docs/archive/还原度基准.md) | 还原度、渐变网点、exact 模式的实测数据 |

---

## 许可

[MIT](LICENSE) © 2026 Re02VClife
