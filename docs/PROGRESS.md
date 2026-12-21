# 项目进度

## 版本总览

| 版本 | 主题 | 状态 | 验收方式 |
|---|---|---|---|
| V1.0 | 四色量化 → 分层 → EDA 写入 → Gerber 验收 | ✅ 已落地 | `project_002` Gate A/B/C 通过 |
| V1.1 | 实测驱动修订：exact 模式、渐变网点、闸门数值、板边策略 | ✅ 已落地 | `docs/archive/还原度基准.md` 实测数据 |
| V1.2 | 批量转绘 `pcb-paint` + 可编辑色号库 | ✅ 已落地 | 22 张 × 4 PNG；`tests/test_pcb_paint.py` |
| V1.3 | DSH 右侧栏插件「PCB 工坊」 | ✅ 已落地 | `/pcb/*` 实测；见下方 |
| V1.4 | 图库资产 metadata、工作流参数写回 | ⏳ 规划中 | — |

## V1.2 批量转绘

- `pcb_paint`：`palette`（色号库）/ `worker`（单张·批量）/ `cli`（`palettes` / `one` / `batch`）。
- 色号库：5 套实物色卡（蓝 / 红 / 白 / 黑 / 紫）× 5 个语义色；7 套自拟；`schema_version 1 + revision`。
- 输出：每张 4 PNG（`00_转换图` + `01/02/03` 分层），尺寸严格等于原图；`_work/` 保留生成稿与图层中间件。
- 实测：`D:\Pictures\二` 22 张全量；4 张带已知缺陷标记（碎片 / 板底占比 / 背景同色）。
- 测试：`pytest tests/test_pcb_paint.py`（12 项：量化、白板同色分离、色号库迁移、revision 锁、事件协议）。

## V1.3 DSH 插件「PCB 工坊」

### 已完成

| 层 | 内容 | 验证 |
|---|---|---|
| Host 服务 | Palette / Job / Prompt / Workflow / Gallery / Comfy 六个 Service | Node 侧自测通过 |
| 路由 | `/pcb/health`、`palettes`、`prompt`、`workflows`、`gallery`、`file`、`run`、`jobs`、`cancel` | curl 实测 200 / 403 / 409 |
| 工具 | `pcb_palettes`、`pcb_render`（run/status/cancel/list） | 注册成功（新会话可见） |
| 任务 | 落盘 `stateDir/jobs/<job_id>/`；幂等键；独立输出目录；取消；重启标 `interrupted` | 单张跑通、幂等命中、force 新建、取消成功 |
| 事件 | `version/job_id/sequence/timestamp/event/item`；行缓冲；stderr 分离；日志限长 | Python `--jsonl` 实测 |
| 安全 | CSRF token（`/pcb/health` 下发）+ Origin；realpath + allowRoots；body 1 MiB | 无 token 403、错误 revision 409 |
| UI | 品牌头 + 常驻任务条 + 四分区（色号库 / 生成参数 / 作品图库 / 运行记录）+ 反馈横幅 | 界面已按 `docs/design/UI-reference.txt` 重构 |

### 已知缺口

- 图库资产 metadata（seed / 提示词版本 / 分层状态 / EDA 状态 / 一键恢复参数）尚未做。
- 工作流页只读节点白名单；`steps` 等参数暂不写回工作流 JSON。
- 右侧栏入口走「指南」页卡片；UI 最终渲染需要刷新页面确认（client 已通过 `/pcb/probe` 确认加载）。
- 批量任务为串行队列（`maxConcurrentJobs: 1`），不支持并行。

## 下一步

1. 图库资产化：为每个作品写 `asset.json`（sourceHash / palette / seed / prompt 版本 / 分层与 EDA 状态）。
2. 工作流参数：允许在面板里改 resolution / steps / seed 并透传到运行（不改工作流文件）。
3. 批量并发：可配置的并发上限 + 队列优先级。
4. 22 张成品用 5 套色卡重跑一轮，替换早期自拟色系版本。

## 最近交付（2026-12-21，从 AGENTS §11 移交）

| commit | 内容 |
|---|---|
| （本次） | 编辑器反馈修复：① 色卡绑定改成**节点图拖线**：左侧生成色节点输出圆点 → 右侧 PCB 色节点拖线新增绑定（一个生成色可连多层，多个生成色可连同一层；点击连线断开；连线按生成色 hex 着色）；② 修复自动边界过渡「糊成一坨」：旧版把环形边界用 `findContours(RETR_EXTERNAL)` 填满内部（曾覆盖 69.6% 画面），且角色不随绑定更新。现自动过渡只存 `fromRegion/toRegion/band` 动态算真实细带 + 仅取少量局部连通斑块（总面积约 ≤3.5%）、角色跟随当前绑定、加过渡带宽滑杆、旧 state 打开时自动迁移。`tests/test_editor.py` 加 2 项，529 passed, 1 skipped；节点图/拖动/断线/多对一 UI E2E 19/19。 |
| （本次） | 编辑器增强：大图上方加「色块编辑 / 成品预览」切换（只读成品按 revision 重载）；右侧加「PCB 色系」下拉（`GET /pcb/palettes`），`PUT /pcb/edit {palette}` 切到其他色号库并重渲、更新 meta 的 palette 快照（不改色区/笔画/过渡区）；`tests/test_editor.py` 加色系切换测试（8 项），527 passed, 1 skipped。 |
| （本次修复） | 真实 UI 反馈修复：① 运行记录任务行右上角新增「✎ 编辑」快捷入口（`data-pcb-edit-quick`，选了首个 done 且有 color_regions 的 item；不必滚到详情底部才看到按钮）；② `/pcb/file` 对 `JobService.isKnownImagePath`（任务 source / request.image）放行 allowRoots 外的原图，修复成品图库原图缩略图 403 裂图（未知越界路径仍 403）。 |
| （本次） | 图像编辑模块：`pcb_paint/editor.py` + `EditorService` + `/pcb/edit`(GET/PUT) + `/pcb/edit/suggest` + 全屏 `ImageEditor`（运行记录 → ✎ 图像编辑）。生成色区 ↔ PCB 色卡一对多绑定（`bindings`，任意多对多，至少一个）；`strokes` 柳叶笔/圆头笔/橡皮从 `base_labels.png` 重放；`transitions` 波点过渡按 `dA-dB` 距离场 + 两交接层灰度亮度做阈值点阵（dotSize/pitch/angle/gradient 可调），支持沿边界自动建议与矩形框选；手工编辑删除旧 SVG/manifest（只重渲 PNG，不重新生图）；生成参数页加「让模型标出过渡区」提示词附加开关；新增 `tests/test_editor.py`（7 项），UI E2E 19/19；526 passed, 1 skipped。 |
| （本次） | 色卡勾选框：每个色卡 5 个色号前加 checkbox（默认全选，至少留一种颜色）；`PcbPalette.enabled` + `PaletteLibrary.set_enabled` + `PUT /pcb/palettes {slug,field,enabled,expectedRevision}`；`render_outputs` 对部分停用按绘制顺序跳过该颜色（取消基材 → 5 色变 4 色，分层变透明；mask 停用回落 Lab 最近启用色）；`color_regions.disabled_roles` 标注；JobService 幂等键加入色号库文件哈希，勾选后同参数会新开任务；新增 `tests/test_enabled_colors.py`，519 passed, 1 skipped。 |
| （本次） | 平涂风格提示词：逐张反推 `D:\Pictures\平涂风格` 的 23 张参考图并汇总到 `docs/style-prompts/平涂风格.md`；把 `FREE_COLOR_PROMPT` 重写为「现代二次元平涂插画海报」共性（硬边大色块 + 清晰线稿/无描边块面 + 成束长发 + 平面海报背景 + 限量配色 + 强剪影），保留原图约束与自由五色；`JobService.PIPELINE_REVISION` 升到 `flat-anime-v2`；新增文档同步/23 张覆盖率测试，514 passed, 1 skipped。 |
| （本次） | 自由五色：默认图生图提示词改为「以原图为准、严格 5 色、色号自选（不写任何 hex / 色相 / 板层）」，`PcbPalette.prompt()` 与色号库脱钩；新增 `pcb_paint/regions.py` 用确定性 Lab k-means 识别 5 个色区并按 Lab 距离自动匹配 5 个板层角色；`worker` 改用量色目标为识别色的量化 + 色号库真实色渲染，产物 / 事件新增 `color_regions`；新增 `pcb_paint remap` / `POST /pcb/remap` / `RegionsService`：手动改 `mapping` 即重渲（不重生图），`reuse` 保留手动 mapping；UI「运行记录」加「五色 → 板层」折叠编辑器；测试 508→513 passed。 |
| （本次 3） | 碎片策略改为「只提示不管制」：`max_fragments` 400→**30000** 并从上限变提示线；`validators` 的 `fragment_count` error→warning；Gate A 该项恒 `PASS`（超线只写"仅提示"）；`pcb_paint` 新增 `fragment_notice` 字段 + 一行提示；exact 的 demote 集去掉 `fragment_count`；新增 `tests/test_gates.py` 锁住该行为。版本 1.3.2 |
| （本次 2） | 仓库转公开后的脱敏：`C:\Users\<用户名>` → `%USERPROFILE%` / `<你的用户名>`（docs 4 个文件 8 处）、`eda_adapter.DEFAULT_EASYEDA_BIN` 改用 `Path.home()`（行为等价）、`dsh-plugin/lib/config.js` 的 DEFAULTS 改为基于 cwd 推导（不含机器路径）、`dsh-plugin/docs/API.md` 与 README/DETAIL 的示例路径换成占位符；版本 1.3.1、插件 0.1.1 |
| （本次） | README 重写：整体框架 / 设备支持矩阵 / 部署流程 / 容量预算 / 9 张界面截图（`docs/images/ui/`）/ 端到端演示（`docs/images/demo/`）；版本号 1.0.0 → 1.3.0；`.gitignore` 加 `dist/` `build/` `*.egg-info/`；首发 Releases（源码包 + wheel/sdist + 插件 bundle + 演示产物） |
| `cd344b6` | 修提示词/预设/色系「写入无反应」：`window.prompt` 在 Electron 里返回 null，三处全改内联输入；「覆盖」改用文本框当前内容 |
| `734692c` | 单张图片来源：拖入 / 粘贴 / 选文件 / 从图库选；Desktop 走 `__DSH_HOST_PATHS__.pathFor` 零副本，浏览器与剪贴板截图兜底 `POST /pcb/import` |
| `ea02e81` | 插件后端：提示词库 `prompts.json`、预设图库 `presets.json`、`POST /pcb/open`（资源管理器打开/选中，文件只选中不执行）、`DELETE /pcb/jobs/:id?purge=1`（软删 + 产物逐级校验）；契约 `docs/UI-OPT-CONTRACT.md` |
| `26381b2` | UI 布局：色卡 `auto-fill` 多列（230~470px）、主按钮自动对比色、图库缩略图 `contain` + 筛选栏 `sticky`、生成参数 `auto-fit` 分栏 |
| `5ce434f` | UI 功能：提示词管理弹层（全局一库 + 可选色系标签）、图库「打开位置」、任务增删、原图目录预设 chip + 打开文件夹；顺手修 P1-7 切色系清空提示词 |
| `76e329b` | 修自动对比色读错变量宿主（`<body>` 而非 `:root`）：主按钮 1.05 → 18.07 |
| `5785948` | 分层 PNG 改 RGBA 透明底（`write_layer` 加 `background`）、`contact_sheet` 按色系垫底、色号库删 `orange`（revision 5）、测试补透明底断言、README/SKILL 同步 |
| `dab3883` | `AGENTS.md` 维护指南（含 §7 交付纪律）+ `.gitignore` 加 `.test-out/` |

之后的提交看 `git log --oneline -5`。工作区应保持干净：`git status --short` 里只该出现运行产物（已被忽略）
或明确的下一次改动。有未提交改动就先按 AGENTS 的交付步骤走完，别把它留给下一个人。
