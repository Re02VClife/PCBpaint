# AGENTS.md — PCB Art Automation 维护指南

> 给后续接手的 agent / 维护者。这里只留**每次动手都要知道**的红线、验收入口和交付步骤；
> 长内容已分流到其他文档，地址见 §8。
> 事实快照：**2026-12-21**（V1.3.2 / 528 个测试 / 色号库 revision 5 / 11 套 / 碎片只提示）。

## 1. 一句话与四层职责

把一张插画变成**可以直接打样**的 PCB 艺术画：
`参考图 → Qwen 自由五色生图 → 自动识色 + 匹配板层 / 量化 → 丝印/铜/开窗/基材 → 嘉立创 EDA 写板 → Gerber 数值验收`。

| 层 | 位置 | 只负责 |
|---|---|---|
| 核心流水线 | `pcb_art/` | 状态机、审批、量化、矢量化、写板、Gerber 审计、闸门 |
| 批量插件 | `pcb_paint/` | 一张图 → 5 个 PNG + 可编辑色号库；`python -m pcb_paint` |
| 右侧栏 UI | `dsh-plugin/` | 色号库 / 生成参数 / 图库 / 运行记录；`/pcb/*` 路由 + 2 个模型工具 |
| 物料与知识 | `palettes/` `workflows/` `skills/` `config.yaml` | 色号库、ComfyUI 工作流与节点映射、4 个 Skill、唯一配置源 |

**不要跨层改**：UI 不直接调 Python 模块（只走 `/pcb/*`），`pcb_art` 不认识插件，色号库是 Python 与插件共用的一份 JSON。
目录、命令、路由、落盘结构速查见 `docs/QUICKREF.md`。

## 2. 先跑这三条（60 秒建立事实）

```powershell
.\.venv\Scripts\python.exe -m pcb_art doctor          # 配置 / ComfyUI / EDA 三块状态
.\.venv\Scripts\python.exe -m pytest                  # 期望 527 passed, 1 skipped（合计 528）
.\.venv\Scripts\python.exe -m pcb_paint palettes list # 期望 12 行（见 docs/PITFALLS.md 第 3 条）
```

当前基线（2026-12-21）：ComfyUI 状态以 `/pcb/health` 为准、EDA **4.1.126 daemon 正常**、
`palettes/pcb_colors.json` **revision 5 / 11 套**、工作区干净（最近交付见 `docs/PROGRESS.md`）。

> `pyproject.toml` 的 `addopts` 已含 `-q`，命令行再加 `-q` 等于 `-qq`，**会吞掉统计行**；
> 要看汇总用 `.\.venv\Scripts\python.exe -m pytest` 或 `-o addopts="" -q`。

## 3. 不变量（改代码不许破坏）

1. **四色 = 四类制造几何**，不是四层颜料。`gold = 铜 ∩ 阻焊开窗`；只有开窗没有铜 → 不产生裸铜。
   开窗区内无铜像素必须为 0（硬校验）。
2. **两道人工闸门**：`PREVIEW_APPROVED` / `LAYERS_APPROVED` 绑定产物哈希；产物一变审批立即失效。
   `approve-*` 只能由人触发，agent 不得代签。
3. **`pipeline.style: exact`（默认）不做任何形态学清理**：开闭运算、填孔、加粗、降噪全关，小孤岛不合并。
   这是用还原度换可制造性的设计取舍，不是 bug。
4. **清理不信返回值**：`clear_all` 曾静默返回 `{fills:0}` 却没删，导致叠画三套。清理后必须回读为 0 才继续。
5. **分层 PNG 是 RGBA 透明底**：`01_丝印` / `02_铜` / `03_露铜` 无墨迹处 `alpha=0`，板底色只在 `00_转换图`。
   改 `write_layer` 时保留 `background` 参数；`contact_sheet` 自己按 `mask` 色垫底。
6. **色号库是 5 个语义位**：`substrate / copper / copper_mask / mask / silk`；写操作必须带 `expectedRevision`。
7. **闸门结果只有四种**：`PASS / FAIL / UNKNOWN / WAIVED`；`UNKNOWN` 不得自动转 `PASS`。
8. **碎片数不是硬闸门**：`validation.max_fragments` 只是提示线（30000），超过只产生 warning；
   Gate A 该项恒 `PASS`、`validators` 不判 error。不要再把它改回 FAIL 或 error。

## 4. 常见改动怎么做

### 4.1 UI / 插件
- 全部在 `dsh-plugin/client.js`：`C` 是内联样式表，`Panel` 管四个 tab；用 DSH 主题变量
  `--dsw-alias-*`，不要写死颜色。品牌色块的前景用 `C.primary(brandOn)` 算对比色（别写死 `#fff`）；
  主题变量挂在 `<body>`（`readVar()` 已兼容）。
- 改 `client.js` **刷新页面即可**；改 host 侧 `index.js` / `lib/**` 要重载插件：
  `plugin_manager set_plugin` 对 `include:pcb-paint` 先 `enabled:false` 再 `true`。不用重启 DSH。
- 加一条路由：`lib/services/<x>-service.js` 写逻辑（抛 `HttpError`）→ `lib/routes.js` 接路由（写操作必须过
  CSRF / Origin 校验）→ 需要暴露给模型时加 `lib/tools.js` → 同步 `dsh-plugin/docs/API.md`。
- 单张图片来自拖入 / 粘贴 / 文件选择 / 图库的回退逻辑、`data-pcb-*` e2e 锚点见
  `dsh-plugin/docs/DETAIL.md`「单张图片来源」。

### 4.2 分层 / 输出
改 `pcb_art/pipeline.py` 或 `pcb_paint/worker.py` 后，跑 `tests/test_exact_mode.py`、
`tests/test_pcb_paint.py`、`tests/test_vectorizer.py`；真跑 `pcb_paint one <图> -p blue -o tmp\one`
检查 5 个 PNG 的尺寸 / 模式 / alpha 与成品颜色。动了 exact 语义同步 `docs/CONTRACT.md` 和
`README.md`「关键设计决策」。

### 4.3 色号库 / 图像编辑
- 色号库以 `palettes/pcb_colors.json` 为准：新增项要含 `slug / name / source / colors{5}` 并 `revision +1`；
  `source: card` 为内置（UI 不给删），`estimated` 为自拟。**不要只改文件不升 revision**。
- `enabled`（每色停用勾选）全关必须拒绝；部分停用时 `render_outputs` 按
  「底色 → 基材 → 铺铜阻焊 → 露铜 → 丝印」跳过停用角色，分层透明，`color_regions.disabled_roles` 记录停用项；
  `mask` 停用回落到 Lab 最近启用色；任务幂等键包含色号库文件 hash（改色 / 勾选会新开任务）。
  细节和回归测试见 `README.md` §6.2、`tests/test_enabled_colors.py`。
- 图像编辑（`pcb_paint/editor.py`、`EditorService`、`/pcb/edit` GET/PUT、`/pcb/edit/suggest`、
  `client.js` 的 `ImageEditor`）：状态在 `_work/editor/`，`generated.png` 不变；手工编辑会删除旧
  `layer_manifest.json` / SVG，**只重渲 PNG 预览，不重出制造终稿**。数据模型、波点算法、视图 / 色系切换、
  模型标过渡提示见 `docs/EDITOR.md`；测试 `tests/test_editor.py`。

### 4.4 提示词 / 生成 / 识色
- 默认提示词是 `pcb_paint/palette.py` 的 `FREE_COLOR_PROMPT`（**与色号库无关**）：只限定严格 5 色，不写 hex / 色相 /
  板层，保留原图特征。`docs/style-prompts/平涂风格.md` 的共性提示词必须与它逐字一致（测试锁住）。
- 改默认提示词要把 `dsh-plugin/lib/services/job-service.js` 的 `PIPELINE_REVISION` 升一版，否则同参数会命中旧任务。
- 生成后 `pcb_paint/regions.py` 用确定性 Lab k-means 找 5 个色区，`auto_assign` 按 Lab 距离一一匹配 5 个角色；
  `_work/color_regions.json` 存 `regions / mapping / auto / palette 快照 / source`。
- 手动改映射走 `POST /pcb/remap` → `worker.remap_one`（或 UI 旧「五色 → 板层」）：用保存色区 + mapping
  只重跑分层 / 渲染，**不重新生图、不改 generated.png**；`reuse` 保留已有 mapping。自由五色量化
  `max_distance=999`，不要改回旧链路的 `quantize.max_distance: 45`。
- `color_regions` 形状：`{regions:[{id,hex,share}], mapping:{id:role}, auto, disabled_roles?, bindings?, editor?}`
  （有 `bindings` 后旧 1:1 映射编辑器自动收起，改走图像编辑）。
- 自存多套提示词在 `stateDir/prompts.json`（`/pcb/prompts`，revision 锁），与默认提示词是两回事。
  ComfyUI 工作流与节点映射在 `workflows/`，`/pcb/workflows` 校验映射。

### 4.5 加测试
命名 `tests/test_<module>.py`，镜像被测模块；用 `tmp_path`，不要碰真实 `projects/` 与 `palettes/`。
负向保护优先（如 `test_gerber_audit.py` 的平移 / 区域翻倍）。

## 5. 验收（提交前）

| 改了什么 | 必须跑 / 看什么 |
|---|---|
| Python 任意模块 | `pytest`（527 passed, 1 skipped）、`compileall -q pcb_art pcb_paint` |
| `state.py` / 审批 | `pytest tests/test_state.py`，并手工确认旧审批会失效 |
| 分层 / 输出 | `pcb_paint one` 一张，5 PNG 尺寸 = 原图、分层 RGBA、转换图 RGB；相关 `tests/test_*` |
| UI（client.js） | 右侧栏四 tab 截图；深色主题对比度；1024 视口 tab 不折行；`node --check dsh-plugin/client.js` |
| 路由 / 安全 | 无 token / 错 Origin / 非法 JSON 应 4xx 而非 500；路径穿越应 403；补 HTTP 实测 |
| 色号库 | revision +1、11 套、每套 5 个字段；UI 与 `pcb_paint palettes list` 核对 |
| EDA 写板 | `eda target` → `to-eda --yes --verify-idempotency` → `audit-gerber` → `gates` |

UI 冒烟脚本：`.test-out\pcb_ui.py`（用**系统** `python`，Playwright 不在 `.venv`）；从
`$DSH_HOME\.credentials.yaml` 只读生成登录 cookie。真实 UI 测试会改 `palettes/` 等文件，收尾要还原。
其余验收经验与坑见 `docs/PITFALLS.md`。

## 6. 交付（每次改完必做）

别把改动留在工作区。门槛过了就**提交并推送**。本仓库默认分支是 `main`；本机直连 `github.com` 会被 TLS 重置，
push 必须走 Clash 代理 `127.0.0.1:7897`。

```powershell
.\.venv\Scripts\python.exe -m compileall -q pcb_art pcb_paint
.\.venv\Scripts\python.exe -m pytest                         # 527 passed, 1 skipped
node --check dsh-plugin/client.js                            # 动了插件必跑
git add <逐个列出改动文件>                                    # 不要 git add -A
git commit -m "feat: 改了什么 + 为什么"
git -c http.proxy=http://127.0.0.1:7897 -c https.proxy=http://127.0.0.1:7897 push origin main
git status -sb                                               # 期望 "## main...origin/main"
git log --oneline -1 origin/main                             # 必须是本次提交
```

- `git add` 前看 `git status --short`：`.test-out/`（约 60 MB 脚手架/截图）、`projects/`、`logs/`、`.dsh/`
  不进提交；有新增产物目录就补 `.gitignore`。代理故障、CRLF、写文件工具等细节见 `docs/PITFALLS.md`。
- 不 `--force` 推送；远端有新提交时带同样的代理参数 `git pull --rebase`。一次提交一件事。
- 体系或行为变化时同步更新相关文档与本文头部的日期 / 版本 / 测试数；**长内容放对应文档，不往本文堆**。

## 7. 边界（不要做）

- 不代签 `approve-preview` / `approve-layers`，不改审批哈希。
- 不删 `projects/` 下的产物；测试任务只删自己创建的 `job_id` 目录，删前打印清单。
- 不启动 / 关闭用户的 ComfyUI 与 EasyEDA；不在用户没要求时跑批量生成。
- 不 `--force-into-nonempty`；不对非空板写。
- 不把 Qwen 生成的图直接当制造文件（必须过量化 + 矢量 + 校验）。
- 不改 `~/.dsh/AGENTS.md` 等全局配置；没有书面要求时不改插件安装方式。

## 8. 去哪看（本文不展开的长内容）

| 内容 | 地址 |
|---|---|
| 最近交付记录、版本进展 | `docs/PROGRESS.md` |
| 已知陷阱（血泪，按踩坑概率排序） | `docs/PITFALLS.md` |
| 图像编辑模块数据模型 / 波点算法 / 视图与色系 | `docs/EDITOR.md` |
| CLI 命令、`/pcb/*` 路由、落盘结构速查 | `docs/QUICKREF.md` |
| 用户文档：功能、部署、设计决策、限制 | `README.md` |
| 模块契约、UI 优化契约 | `docs/CONTRACT.md`、`docs/UI-OPT-CONTRACT.md` |
| 平涂风格提示词反推与共性 | `docs/style-prompts/平涂风格.md` |
| 插件功能 / 接口 / 安全 / 排错 | `dsh-plugin/docs/{DETAIL,API,SECURITY,TROUBLESHOOTING}.md` |
| 旧交接记录、EDA 实测、全部文档索引 | `docs/HANDOFF.md`、`docs/EDA-FINDINGS.md`、`docs/EDA-SETUP.md`、`docs/README.md` |

本文只写长期有效的约定。新增踩坑写 `docs/PITFALLS.md`，新增交付记录写 `docs/PROGRESS.md`，细节写到对应的专门文档。
