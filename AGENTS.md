# AGENTS.md — PCB Art Automation 维护指南

> 给后续接手的 agent / 维护者。只写「改代码前必须知道的事实」和「改完怎么验」，
> 用户文档看 `README.md`，接口契约看 `docs/CONTRACT.md`。
> 事实快照：**2026-12-21**（V1.3.2 / 528 个测试 / 色号库 revision 5 / 11 套 / 碎片只提示）。

---

## 1. 一句话与四层职责

把一张插画变成**可以直接打样**的 PCB 艺术画：
`参考图 → Qwen 自由五色生图 → 自动识色 + 匹配板层 / 量化 → 丝印/铜/开窗/基材 → 嘉立创 EDA 写板 → Gerber 数值验收`。

| 层 | 位置 | 只负责 |
|---|---|---|
| 核心流水线 | `pcb_art/` | 状态机、审批、量化、矢量化、写板、Gerber 审计、闸门 |
| 批量插件 | `pcb_paint/` | 一张图 → 5 个 PNG + 可编辑色号库；`python -m pcb_paint` |
| 右侧栏 UI | `dsh-plugin/` | DSH 插件：色号库 / 生成参数 / 图库 / 运行记录；`/pcb/*` 路由 + 2 个模型工具 |
| 物料与知识 | `palettes/` `workflows/` `skills/` `config.yaml` | 色号库、ComfyUI 工作流与节点映射、4 个 Skill、唯一配置源 |

**不要跨层改**：UI 不直接调 Python 模块（只走 `/pcb/*`），`pcb_art` 不认识插件，色号库是 Python 与插件共用的一份 JSON。

---

## 2. 先跑这三条（60 秒建立事实）

```powershell
.\.venv\Scripts\python.exe -m pcb_art doctor          # 配置 / ComfyUI / EDA 三块状态
.\.venv\Scripts\python.exe -m pytest                  # 期望 527 passed, 1 skipped（合计 528）
.\.venv\Scripts\python.exe -m pcb_paint palettes list # 期望 12 行（见 §8 坑 3）
```

当前基线（2026-12-21）：ComfyUI 状态以 `/pcb/health` 为准、EDA **4.1.126 daemon 正常**、
`palettes/pcb_colors.json` **revision 5 / 11 套**、工作区干净（最近交付见 §11）。

> 测试统计：`pytest -q` 实际输出 **527 passed, 1 skipped**（合计 528）。
> 注意 `pyproject.toml` 的 `addopts` 已含 `-q`，命令行再加 `-q` 等于 `-qq`，
> **会吞掉最后的统计行**；要看汇总用 `.\.venv\Scripts\python.exe -m pytest`（不带 `-q`）
> 或 `-o addopts=""`。

---

## 3. 目录地图（会改到的部分）

```
pcb_art/                # 核心。改行为优先在这里，不要动 plugins
  config.py             # 唯一配置加载点（config.yaml）
  state.py              # 状态机 + 审批哈希（改这里最容易破坏不变量）
  pipeline.py           # 图像 → 图层总编排（flat / lineart / exact）
  layer_specs.py        # ★ 视觉层 ↔ 制造层 的唯一语义基准
  eda_bridge.py         # 唯一写板通道（Run API Gateway）
  eda_preflight.py      # 身份 / 空板 / 专用艺术板登记
  eda_idempotency.py    # 清理双回读 / 写后计数 / 幂等指纹
  gerber_audit.py gates.py manufacturing.py
  cli.py                # 命令入口（typer）

pcb_paint/
  palette.py            # 色号库：5 语义位 / 增删改 / 色卡预览 / 提示词
  regions.py            # 自由五色的 5 个色区识别 + 自动匹配板层 + mapping 校验
  worker.py             # 单张/批量：生成 → 识色 → 分层 → 5 PNG；remap_one 只重渲
  cli.py                # one / batch / palettes / art / remap

dsh-plugin/
  index.js              # 装配 10 个 Service + 注册路由与工具
  client.js             # 右侧栏面板（React.createElement，无构建）
  lib/routes.js         # /pcb/*（21 条）
  lib/services/         # palette / job / prompt / prompt-library / preset / workflow / gallery / comfy / fs / import / regions / editor
  lib/security/         # path-guard / request-validator（CSRF + Origin）
  lib/runtime/          # python-runner + event-parser

palettes/pcb_colors.json # 唯一色号库；UI 与 CLI 共写，带 revision 乐观锁
workflows/               # ComfyUI API 格式工作流 + node_mapping.json
skills/                  # director / pipeline / eda-builder / batch-paint
projects/                # 运行产物，不进 git
.test-out/               # 测试脚手架与截图：已进 .gitignore，不进仓库
```

---

## 4. 不变量（改代码不许破坏）

1. **四色 = 四类制造几何**，不是四层颜料。
   `gold = 铜 ∩ 阻焊开窗`；只有开窗没有铜 → 不产生裸铜。开窗区内无铜像素必须为 0（硬校验）。
2. **两道人工闸门**：`PREVIEW_APPROVED` / `LAYERS_APPROVED` 绑定产物哈希；产物一变审批立即失效。
   `approve-*` 只能由人触发，agent 不得代签。
3. **`pipeline.style: exact`（默认）不做任何形态学清理**：开闭运算、填孔、加粗、降噪全关，小孤岛不合并。
   这是用还原度换可制造性的**设计取舍**，不是 bug。
4. **清理不信返回值**：`clear_all` 曾静默返回 `{fills:0}` 却没删，导致叠画三套。清理后必须回读为 0 才继续。
5. **分层 PNG 是 RGBA 透明底**（2026-12 改）：`01_丝印` / `02_铜` / `03_露铜` 无墨迹处 `alpha=0`；
   板底色只出现在 `00_转换图`（不透明）。改 `write_layer` 时保留 `background` 参数以兼容旧实底效果；
   `contact_sheet` 会自己按色系 `mask` 色垫底。
6. **色号库是 5 个语义位**：`substrate / copper / copper_mask / mask / silk`；写操作必须带 `expectedRevision`。
7. **闸门结果只有四种**：`PASS / FAIL / UNKNOWN / WAIVED`；`UNKNOWN` 不得自动转 `PASS`。
8. **碎片数不是硬闸门**（2026-12 改）：`validation.max_fragments` 只是**提示线**（30000）。
   超过它只产生 warning —— `validators` 不再判 error、Gate A 该项恒 `PASS`、`pcb_paint` 只打印一行提示。
   原则是**还原原图优先**：碎片多是细节多的代价，不是缺陷；能否制造由 Gate D 按**窄特征面积占比**判。
   不要再把碎片数改回 FAIL 或 error。

---

## 5. 常见改动怎么做

### 5.1 改 UI 文案 / 样式 / 交互
- 全部在 `dsh-plugin/client.js`：`C` 是内联样式表，`Panel` 管四个 tab，`TopTask / ParamsPane / GalleryPane / RunsPane` 是分区。
- 用 DSH 主题变量（`--dsw-alias-*`），不要写死颜色。
- **深色主题下 `--dsw-alias-brand-primary` 解析为近白 `#F9FAFB`**：可以当填充色，但前景色必须算，
  不能写死 `#fff`。现有做法 `C.primary(brandOn)`：`onColor()` 对黑/白各算一次 WCAG 对比度取更高者。
- ⚠️ **主题变量挂在 `<body>` 上，不是 `:root`**：只读 `document.documentElement` 会拿到空串、
  静默退回白字（2026-12-09 踩过，看着像"没修好"）。`readVar()` 现在是 body → documentElement 取第一个非空值。
- 改 `client.js` **刷新页面即可**（host 会重新打包 client bundle）。
  **改 host 侧（`index.js` / `lib/**`）必须重载插件**才生效：`plugin_manager set_plugin` 把
  `include:pcb-paint` 置 `enabled:false` 再置 `true`。不用重启 DSH；重载会换 CSRF token，前端自己会重拉 `/pcb/health`。

### 5.1.1 单张图片从哪里来（拖入 / 粘贴 / 选文件 / 从图库选）
- 面板根 div 带 `data-pcb-panel="root"`，整块都是拖放目标；隐藏 input 带 `data-pcb-file-input="image"`（e2e 用这两个锚点，别靠文本猜）。
- **Desktop 窗口有 `window.__DSH_HOST_PATHS__.pathFor(file)`**（Electron `webUtils.getPathForFile`，
  由 `lib/preload-app.cjs` 注入），拖入 / 文件对话框选中的 File 能换回真实路径 → 零副本，Python 读的就是用户原图。
- **浏览器形态没有这个 bridge**，剪贴板截图也没有源文件 → 兜底 `POST /pcb/import` 把字节落一份到
  `stateDir/imports/`，用返回的绝对路径。UI 文案会随 `hasHostPathBridge()` 自动变（"不复制" / "会复制一份"）。
- 粘贴只在「焦点在面板内」或「最近 30 秒点过面板」时接管，且没有文件就完全放行——否则会抢走聊天框里粘贴图片的默认行为。

### 5.2 加一条 `/pcb/*` 路由或工具
1. `dsh-plugin/lib/services/<x>-service.js` 写逻辑（抛 `HttpError(status, code, message)`）。
2. `lib/routes.js` 接路由；写操作必须过 `validateRequest`（CSRF + Origin）。
3. 若要暴露给模型：`lib/tools.js` 加工具定义，并同步 `dsh-plugin/docs/API.md`。

### 5.3 改分层算法 / 输出格式
1. 改 `pcb_art/pipeline.py` 或 `pcb_paint/worker.py`；
2. 跑 `pytest -q tests/test_exact_mode.py tests/test_pcb_paint.py tests/test_vectorizer.py`；
3. 真跑一张验证像素：`pcb_paint one <图> -p blue -o tmp\one`，检查 4 个 PNG 的 `mode` 与 alpha；
4. 动了 EXACT 语义必须同步 `docs/CONTRACT.md` 和 `README.md` 的「关键设计决策」。

### 5.4 加 / 改色系
- 优先改 `palettes/pcb_colors.json`：新增对象要含 `slug / name / source / colors{5}`，并把 `revision +1`。
- `source: card` = 内置实物色卡（UI 不给删），`estimated` = 自拟。
- 不要只改文件不改 revision：UI 的乐观锁会认为没变化。
- **勾选框**（2026-12-21 新增）：每个 palette 带 `enabled: {substrate,copper,copper_mask,mask,silk}`，缺省 / 旧文件视为全 `true`。
  改状态走 `PcbPalette.with_enabled` / `PaletteLibrary.set_enabled` 或 `PUT /pcb/palettes {slug, field, enabled, expectedRevision}`；
  五个全 `false` 必须拒绝（在 UI 和两处服务端都拦）。`render_outputs` 全选时走原逻辑；部分停用时按
  「底色 → 基材 → 铺铜阻焊 → 露铜 → 丝印」的绘制顺序**跳过**停用角色，原区域露出下层（取消基材即 5 色→4 色），
  没有下层可用（底色 mask 停用）时用 Lab 最近的启用色作底；分层 PNG 中停用角色变全透明，00 图里绝不出现停用色。
  此时 coverage 是最终可见面积（`base` 对应 mask 角色，停用即 0）；`color_regions.disabled_roles` 记录当时停用角色。
  任务幂等键包含色号库文件内容哈希（`_paletteStamp`），所以勾选 / 改色后同一请求会开新任务，不会命中旧结果。
  回归测试在 `tests/test_enabled_colors.py`。

### 5.4.1 图像编辑模块（2026-12-21 新增）
- 入口：「运行记录」成功作品的任务行右上角 `✎ 编辑`（`data-pcb-edit-quick`），或选中任务后详情底部 `✎ 图像编辑`；全屏弹窗在 `dsh-plugin/client.js` 的 `ImageEditor`。路由
  `GET /pcb/edit?outDir=…` / `PUT /pcb/edit` / `POST /pcb/edit/suggest` → `EditorService` → CLI
  `pcb_paint edit-state | edit-apply --request-file | edit-suggest` → `pcb_paint/editor.py`。
- 编辑状态在 `<out>/_work/editor/`：`state.json`（`version/revision/updated_at/bindings/strokes/transitions`）、
  `base_labels.png`（从当前 `_work/layers` 蒙版 + mapping 还原的基线色区图，RGB=色区 hex）、`labels.png`（当前）。
  `generated.png` 永远不动；首次 `GET /pcb/edit` 只建立状态和这两个 PNG，不改成品。
- **绑定**：`bindings` 是 `{c1: [role,...]}`，不限唯一、不限个数（一个色区可绑多层，多个色区可同层；全空拒绝）。
  角色蒙版 = 绑到该角色的所有色区标签并集。`color_regions.bindings` + `editor:true` 表示已进入编辑模式；
  `ColorMapEditor` 看到 `bindings` 就自动收起。`mapping` 保留旧 1:1 记录只为兼容；`remap_one` 看到
  `_work/editor/state.json` 会拒绝再走旧映射。UI「恢复自动匹配的一对一绑定」用 `snapshot.defaultBindings`。
- **笔画**：`strokes[] = {id,tool:'leaf'|'round'|'erase',region?,points:[[x,y]...],size}`（像素坐标，size=笔宽）。
  每次 `apply_editor` 都从 `base_labels.png` 重放；柳叶笔只用首尾两点画 `sin(πt)^0.7` 梭形，圆头笔折线+圆帽，
  erase 用 `base_labels` 恢复。撤销=去掉最后一笔再重放。SVG/`layer_manifest.json` 在手工编辑后删除，**只重渲
  PNG 预览，不重出制造终稿**。
- **波点过渡**：`transitions[] = {id,name,enabled,fromRole,toRole,polygons:[[[x,y],...]],dotSize,pitch,angle,gradient,source?,fromRegion?,toRegion?}`。
  `_apply_transitions` 先按当前两个角色蒙版算 `dA,dB` 的 `cv2.distanceTransform`，`s=dA-dB` 在 mask 内 1%/99%
  归一化成 `t`，`tc=clip((t-.5)*gradient+.5)`；比较两个交接层 palette 色的 sRGB 相对亮度，深色=墨点、浅色=底，
  目标混合灰度 `ga*(1-tc)+gb*tc` 得到深色覆盖率 `cov=(亮-混合)/(亮-深)`，`cov**(1/dotSize)`；用旋转点阵阈值场
  `(cos(2πu)+cos(2πv)+2)/4 < cov` 画点，M 内清空所有角色后重填 ink/paper。角色停用、框内没有同时覆盖两层 ⇒ 跳过 + warning。
  `suggest_transitions` 按相邻色区边界 `dilate(A,k)&dilate(B,k)` 生成多边形（默认带半宽≈短边1.2%，最多6组，跳过已建议 pair）。
  手动矩形未给 from/to 时 `_infer_role_pair` 取框内面积最大的两个生成色区各自可见主角色（不是 role_mask 计数，
  避免一对多把同色区两个角色误当两个交接层）。
- **视图 / 色系**：大图上方 `data-pcb-editor-view="labels|preview"` 两个按钮切换「色块编辑 / 成品预览」；
  成品预览是只读 `00_转换图.png`（随 revision 重载，切回色块编辑/点工具恢复画布）。右侧
  `data-pcb-editor-palette` 下拉取 `GET /pcb/palettes`，`PUT /pcb/edit` 带可选 `palette: slug` →
  `apply_editor` 用 `PaletteLibrary.load().get(slug)` 重渲并把 `palette_snapshot` 写回 meta（不改 bindings/strokes/labels）。
- **模型标过渡**：`client.js` 的 `TRANSITION_PROMPT_APPEND` 只在勾选「让模型标出过渡区」时追加到本次生成
  `prompt` 末尾（`form.markTransitions` 不发给 `/pcb/run`，append 后 `prompt` 随请求进入幂等键）；提示只是引导，
  真正进入图层的过渡区仍靠编辑器「自动建议/矩形」圈定。
- 测试：`tests/test_editor.py`（初始化/空改==原图、一对多、柳叶/圆头/擦除、自动建议、灰度波点、参数变化、warning、推断）。
- 原图显示：单张文件选择器可给任务 `request.image` / `item.source` 传 `allowRoots` 外的绝对路径；`sendFile` 在
  `PathGuard` 拒绝后仅放行 `JobService.isKnownImagePath(path)` 为真的路径（仍需图片扩展名、`realpath` 后存在），
  其他越界路径保持 403。这样成品图库中原图缩略图、运行记录详情不会因 `D:\Pictures\ai\…` 越界而裂图。

### 5.5 改提示词 / 生成参数
- 默认提示词是 `pcb_paint/palette.py` 的 `FREE_COLOR_PROMPT`，`PcbPalette.prompt()` 直接返回它，
  **与色号库无关**（2026-12-18 改）：只限定「严格 5 种颜色」，不写任何十六进制色号 / 色相 / 板层，
  保留原图人物特征、姿态、构图。改提示词时不要把固定色号或 `self.hint` 塞回去。
- 2026-12-21 起，默认提示词已按 `docs/style-prompts/平涂风格.md` 的 23 张参考图归纳为
  「**现代二次元平涂插画海报**」：硬边平涂大色块 + 清晰线稿 / 无描边块面 + 成束长发与配饰 +
  星芒 / 几何 / 花瓣 / 网点的平面背景 + 限量配色 + 强剪影；仍保留原图与自由五色约束。
  **文档里的共性提示词与 `FREE_COLOR_PROMPT` 必须逐字一致**（`tests/test_pcb_paint.py` 会检查）；
  改默认提示词时同步把 `dsh-plugin/lib/services/job-service.js` 的 `PIPELINE_REVISION` 升一版，
  否则同参数新提交会命中旧提示词已完成任务的幂等键而不真跑。
- 生成后 `pcb_paint/regions.py` 用确定性 Lab k-means 找 5 个色区；`auto_assign` 按色号库
  `quantize_map()` 的 Lab 距离一一匹配 5 个角色（5! = 120 全枚举，平票按色区 id）。
  `_work/color_regions.json` 存 `regions / mapping / auto / palette 快照 / source`。
- 手动改映射：UI「运行记录」→ 作品「五色 → 板层」→ `POST /pcb/remap` → `worker.remap_one`：
  用保存的 5 个色区当量化目标、用 mapping 决定 `white/red_purple/black_purple/gold/substrate`，
  只重跑 generate_layers / render_outputs，**不重新生图、不改 generated.png**；`reuse` 时保留已有 mapping。
- 自由五色下量化 `max_distance=999`（目标就是 k-means 的 5 个中心，让像素归到最近色区），
  不要改 `config.yaml` 里给旧链路用的 `quantize.max_distance: 45`。
- `results.json` / 任务 item 的 `color_regions` 形状：
  `{regions:[{id,hex,share}], mapping:{id:role}, auto:bool, disabled_roles?:[role]}`；角色固定 `silk/copper/copper_mask/mask/substrate`。
- 切色号库不再重新取默认提示词、不清空用户编辑（默认提示词本身与色系无关）。
- 用户自存的多套提示词在 `stateDir/prompts.json`（`GET/PUT /pcb/prompts`，带 revision 乐观锁），
  与「自由五色默认提示词」是两回事，别混。
- ComfyUI 工作流与节点映射在 `workflows/`；`/pcb/workflows` 会校验映射，无效时前端禁用启动。

### 5.6 加测试
- 命名 `tests/test_<module>.py`，镜像被测模块；用 `tmp_path`，不要碰真实 `projects/` 与 `palettes/`。
- 保护不变量的负向测试优先（如 `test_gerber_audit.py` 的 Y 平移 / 区域翻倍）。

---

## 6. 验收清单（提交前）

| 改了什么 | 必须跑 / 看什么 |
|---|---|
| Python 任意模块 | `pytest`（527 passed, 1 skipped）、`pcb_art doctor` |
| `state.py` / 审批 | `pytest tests/test_state.py`，并手工确认旧审批会失效 |
| 分层 / 输出 | `pcb_paint one` 一张，检查 5 PNG 尺寸=原图、分层 RGBA、转换图 RGB；`tests/test_color_regions.py` 覆盖识色 + 自动匹配 + remap |
| UI（client.js） | 打开右侧栏四 tab 截图；深色主题下对比度；1024 视口 tab 不折行 |
| 路由 / 安全 | 无 cookie、错 Origin、非法 JSON 应 4xx 而非 500；路径穿越应 403 |
| 色号库 | `revision +1`、11 套、每套 5 个字段；UI 与 `pcb_paint palettes list` 一致 |
| EDA 写板 | `eda target` → `to-eda --yes --verify-idempotency` → `audit-gerber` → `gates` |

**UI 冒烟脚本**：`.test-out\pcb_ui.py`（用**系统** `python`，Playwright 装在那里，不在 `.venv`）。
它从 `$DSH_HOME\.credentials.yaml` 只读生成登录 cookie，不改配置。
该目录是临时脚手架，清理后按 §5.1 用 Playwright 重建即可（核心只有三步：加载页面、打开右侧栏、点「PCB 工坊」）。

---

## 7. 交付（每次改完必做）

别把改动留在工作区。**门槛过了就必须提交并推送**，否则下一个人（或下一次会话）看到的是半成品。

### 7.1 门槛：typecheck + test

本项目没有独立的 `typecheck` 脚本，用下面两条代替，**都必须过**：

```powershell
.\.venv\Scripts\python.exe -m compileall -q pcb_art pcb_paint   # 语法/导入级检查
.\.venv\Scripts\python.exe -m pytest                            # 527 passed, 1 skipped
```

动了 `dsh-plugin/` 再补一条 JS 语法检查：`node --check dsh-plugin/client.js`（`index.js` 是 ESM，
用 `node --input-type=module --check < dsh-plugin/index.js`；更省事是刷新页面确认面板能出来）。
以后若引入 ruff / mypy，把对应命令加进 §7.1，不要只跑 pytest。

### 7.2 提交并推 GitHub

本机直连 `github.com` 会被 TLS 重置，**必须走 Clash 代理 `127.0.0.1:7897`**。
本仓库默认分支是 **`main`**（不是 `master`，照抄旧模板会因分支不存在而失败）。

```bash
git add -A
git commit -m "feat: 简述这次改动"
git -c http.proxy=http://127.0.0.1:7897 -c https.proxy=http://127.0.0.1:7897 push origin main
```

PowerShell 逐行执行同样的命令即可（`git -c ...` 语法与 bash 一致）。

### 7.3 确认真的推上去了

```powershell
git status -sb                    # 期望 "## main...origin/main"，没有 ahead
git log --oneline -1 origin/main  # 必须是本次 commit
```

`push` 没报错不等于成功（代理超时也可能静默返回），以 `origin/main` 上的 commit 为准。

### 7.4 护栏

- `git add -A` 前先 `git status --porcelain`：`.test-out/`（约 60 MB 截图与测试脚手架）、`projects/`、
  `logs/` 都不该被暂存；它们已在 `.gitignore`，新增产物目录时同步补。
- 不 `--force` 推送；远端有新提交时先带上同样的代理参数 `git pull --rebase`。
- 代理没开或 Clash 冷启动时，push 可能报 `TLS connect error: ... unexpected eof while reading`：
  先用 `curl.exe -x http://127.0.0.1:7897 -I https://github.com` 确认代理通，再重试 **1 次**
  （2026-12-09 实测：第一次 TLS 失败、原样重试即成功）；仍失败就把原始错误报给用户，不要连续重试。
- 一次提交一件事：代码与文档分开；message 写「改了什么 + 为什么」，不要 `update`。

---

## 8. 已知陷阱（血泪，按踩到概率排序）

1. **别再给品牌色块写死 `color:#fff`**：深色主题 brand 是近白 `#F9FAFB`，写死白字 = 1.045:1 空白条。
   2026-12-09 起主 CTA 走 `C.primary(brandOn)` 自动算对比色（实测 18.07:1）。
   新增品牌色块请复用同一个 `brandOn`，并且记住**变量读 `<body>`**——
   读 `:root` 会拿到空串、静默退回白字，症状和"没修"一模一样。
2. **批量任务全失败仍记 `done`**：`cmd_batch` 不因单张失败退非零，job 状态是 green「已完成」+ 红条；
   还会被幂等键锁住，修好 ComfyUI 也重跑不了。单张失败则是 `failed`，两者终态不一致。
3. **CLI 与文件不一致**：`pcb_paint palettes list` 固定 12 套（默认集含 `orange`），文件/UI 是 11 套
   （`orange` 已从 JSON 删除）。CLI 任意 `set` 会把 `orange` 注回文件。改色号库优先走 UI/HTTP，或先修
   `PaletteLibrary.load()`（存在文件时应完全以文件为准，而不是在默认 11 套上覆盖）。
4. **`/pcb/*` 没有会话认证**：不带 cookie 可读 health（含 CSRF token）/palettes/jobs/gallery/file；
   服务同时监听局域网地址，且不校验 Host。公网隧道可达性未实测，但路由层确实无鉴权。
5. **图库色系筛选会吞掉数字目录**：`paletteOf()` 只匹配 `job_\d+_\d+_[0-9a-f]+`，22 个 `01_…22_…`
   目录被过滤成 0 组，UI 显示"暂无作品"。原图/生成图分类下这个筛选是装饰。
6. **空目录被当成当前目录**：`input` 传空串时 `String("" ?? default)` 不会回退，Python `Path("") == "."`，
   会去扫 `D:\vscode\PCBpaint`。
7. **EDA 有两套通道**：`doctor` 检查的是 **easyeda-agent daemon**（60832，要窗口连上）；
   真正写板走 **EdaBridge / Run API Gateway**（4962x 自动发现）。doctor 的 `connector_missing`
   不等于写板不可用，别据此改 `eda_bridge.py`。
8. **DSH 重启会换端口**：不要写死 `127.0.0.1:57131`；用 `$env:DSH_WEB_URL` 或 `dsh web` 打印的 URL。
   重启后插件内存里的 job 记录会清空（`/pcb/jobs` 从 20 条回到磁盘的 5 条），这是正常的。
9. **`/pcb/jobs` 有内存态**：删掉 `stateDir/jobs/<id>` 后接口仍会返回该任务（幽灵数据），重启才消失。
10. **`projects/` 不进 git**：`.gitignore` 里是 `projects/*`。不要 `git add -f` 产物；要归档就打包到 `docs/` 或发布页。
11. **写文件用 read/write 工具**，不要 `Set-Content` 改 `config.yaml` / `pcb_colors.json`（CRLF + 编码会炸）。
    Git 警告 `LF will be replaced by CRLF` 是仓库既有状态，不要顺手批量转换换行符。
12. **`window.prompt()` 在 DSH Desktop 里不弹窗，直接返回 `null`**：Electron 不实现 prompt 的 UI，
    DSH 的 `main.js` / `preload-app.cjs` 也没有重写它。所以 `if (!name) return` 会**静默退出**，
    表现为"按钮点了没反应"（2026-12-09 用户报「提示词管理无法写入」就是这个）。
    **取名一律用内联输入框**（提示词弹层底部、色系「新增」展开行都是这么做的）。
    `alert` / `confirm` 在 Electron 里有原生实现，但本插件也刻意不用：任务删除用行内确认条，不用 confirm。
    ⚠️ 这个坑**在浏览器里测不出来**（Edge/Chromium 有 prompt），验收必须注入
    `window.prompt = () => null` 模拟 Electron，见 `.test-out/qa_electron_write.py`。
13. **`.test-out/` 已进 .gitignore**（约 60 MB 截图与测试脚手架）：`git add -A` 前仍要 `git status --short` 扫一眼，
    新增类似产物目录时同步补 `.gitignore`，否则一次 `add -A` 就会把它们推上 GitHub。
    另：跑 e2e 会真实读写 `palettes/pcb_colors.json` / `prompts.json` / `presets.json`，
    收尾要还原（色号库是 git 跟踪文件，`git checkout -- palettes/pcb_colors.json` 即可复位 revision）。
14. **旧产物没有五色映射**：2026-12-18 前的任务 / `projects/` 产物没有 `_work/color_regions.json`，
    `/pcb/remap` 会报错，前端也不显示「五色 → 板层」入口（只有新链路任务才有 `color_regions`）。
    旧任务要走新流程必须重新生成（或 `reuse` 重跑会补识色，但旧 pytest 里的 4 PNG 断言要改成 5 张）。

---

## 9. 速查

### 9.1 `pcb_art` 命令

`init` `status` `doctor` `source` `analyze` `prompt` `preview` `approve-preview` `layers`
`approve-layers` `projects` `to-eda` `audit-gerber` `measure` `gates` `risks` `eda`

### 9.2 `pcb_paint` 命令

`one <图> -p <slug> -o <目录>` ｜ `batch -i <目录> -o <目录> --start --count --palettes --default-palette`
｜ `art <图> -o <目录>` ｜ `remap <目录> --mapping-json '{"c1":"silk",...}'`
｜ `palettes list|show|set|add|remove|preview|prompt`

### 9.3 `/pcb/*` 路由

`probe` `health` `palettes`(GET/PUT) `prompt` `prompts`(GET/PUT) `presets`(GET/PUT) `workflows`
`gallery` `comfy` `file` `open`(POST) `import`(POST) `run`(POST) `remap`(POST) `edit`(GET/PUT) `edit/suggest`(POST) `jobs` `jobs/:id`(GET/DELETE) `jobs/:id/cancel`

> `DELETE /pcb/jobs/:id?purge=1` 是软删记录（可选连产物一起删，服务端只允许删 `outputDir/<id>` 这一层）；
> 运行中的任务返回 409 `job_active`。`POST /pcb/open` 调资源管理器打开/选中，
> 文件一律只「选中」不「执行」，且刻意不套 `allowRoots`（预设图库是任意本地目录）。
> `POST /pcb/import` 的 body 是图片二进制（不是 JSON），落盘到 `stateDir/imports/`。

### 9.4 落盘结构

```
projects/<name>/           source/ prompts/ previews/ final/ layers/ eda/ reports/ project_state.json
<palette outputDir>/<job_id>/<NN>_<stem>/
  00_转换图.png 01_分层_丝印.png 02_分层_铜.png 03_分层_露铜.png 04_分层_基材.png
  _work/{generated.png,fitted.png,prompt.md,color_regions.json,layers/}
  编辑后：_work/editor/{state.json,base_labels.png,labels.png}（generated.png 不变；旧 layers/*.svg / layer_manifest.json 删除）
stateDir/jobs/<job_id>/   job.json  events.jsonl  stdout.log  stderr.log
stateDir/imports/         <时间戳>_<原文件名>   （浏览器形态 / 剪贴板截图的兜底副本）
stateDir/prompts.json     用户自存的多套提示词
stateDir/presets.json     收藏的固定图库目录
```

---

## 10. 边界（不要做）

- 不代签 `approve-preview` / `approve-layers`，不改审批哈希。
- 不删 `projects/` 下的产物；测试任务只删自己创建的 `job_id` 目录，删前打印清单。
- 不启动 / 关闭用户的 ComfyUI 与 EasyEDA；不在用户没要求时跑批量生成。
- 不 `--force-into-nonempty`；不对非空板写。
- 不把 Qwen 生成的图直接当制造文件（必须过量化 + 矢量 + 校验）。
- 不改 `~/.dsh/AGENTS.md` 等全局配置。
- 没有书面要求时不改插件安装方式（`plugin_manager` / `cordis.patch.yml`）。

---

## 11. 最近交付（2026-12-21）

| commit | 内容 |
|---|---|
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
或明确的下一次改动。有未提交改动就先按 §7 走完交付，别把它留给下一个人。

---

## 12. 文档与证据索引

| 文档 | 内容 |
|---|---|
| `docs/CONTRACT.md` | 模块契约与不变量（改行为先读） |
| `docs/style-prompts/平涂风格.md` | 2026-12-21 参考图反推：23 张图的逐张提示词 + 共性归纳；其中 `FREE_COLOR_PROMPT` 代码块必须与 `pcb_paint/palette.py` 的默认提示词逐字一致 |
| `docs/UI-OPT-CONTRACT.md` | 2026-12 UI 优化轮次契约：5 条新路由的字段/校验、前端 props 名、7 项需求的归属与取舍 |
| `docs/HANDOFF.md` | 交接：当前真实状态与踩坑 |
| `docs/PROGRESS.md` | 版本进度与缺口 |
| `docs/EDA-FINDINGS.md` / `EDA-SETUP.md` | EDA 实测结论、环境搭建 |
| `dsh-plugin/docs/{DETAIL,API,SECURITY,TROUBLESHOOTING}.md` | 插件契约、安全模型、排错 |
| `.test-out/PCB工坊-体验测试报告.md` | 2026-12 用户视角测试：P0–P3 问题清单、视觉截图、复现步骤 |
| `.test-out/sub-*/` | 分模块证据（HTTP 原文、截图、job.json 片段） |

## 维护


改动后自检并更新本文，同步头部日期/版本：模块或目录变化、数据流或 Excel 约束变化、
文档与实际不符、命令/端口/版本变化。只写长期有效的约定，细节留给其他相关文档
