# EDA 接入调研结论（easyeda-agent v1.20.0 × 嘉立创 EDA Pro 4）

> 本文是**实测 + 目录取证**的结论汇总，服务于 `pcb_art/eda_adapter.py` 与方案 §14。
> 采集时间：2026-11-30。全部结论绑定下列环境事实，换版本必须重新取证。
>
> | 事实 | 值 | 取证方式 |
> |---|---|---|
> | CLI | `easyeda-agent v1.20.0` | `easyeda --version` |
> | daemon | `v1.20.0`，端口 60832，`status: ok` | `easyeda health` |
> | connector | **未连接**（`没有 EasyEDA 窗口连上 daemon`） | `easyeda health` |
> | 上游最新版 | `v1.22.0`（CLI/daemon 均落后 2 个小版本） | `easyeda update --check` |
> | action 目录 | 202 个 typed action（10 个域） | `easyeda actions` → `docs/easyeda-actions.json` |
> | eda.* API 索引 | 93 namespace / 742 method（离线） | `easyeda api ls` |
>
> ⚠️ 因为 connector 未连接，**所有需要 editor 的动作本次都无法执行**。下文把结论分成
> 「已取证」和「待实机」两类，不含猜测。凡未实机验证的，一律写明验证命令。

---

## 0. 取证产物

| 文件 | 说明 |
|---|---|
| `docs/easyeda-actions.json` | `easyeda actions` 全量目录（202 条，合法 JSON 数组，字段：`access/name/domain/phase/mutates/needsWindow/needsConfirm/description/inputs/outputs/verifyWith`）。adapter 查表用它。 |
| `tmp/eda_probe/actions_raw.txt` | CLI 原始 stdout（留证） |
| `tmp/eda_probe/probe_actions.py` | 按域/关键词检索目录的探针 |
| `tmp/eda_probe/probe_detail.py` | 导出指定 action 的完整定义 |
| `tmp/eda_probe/probe_*.svg` | dry-run 用自造 SVG（细线/圆环/框/锚点等 11 个） |
| `tmp/eda_probe/DRYRUN-RESULTS.md` | dry-run 原始输出与换算核对 |

重新生成目录：

```powershell
easyeda actions | Out-File -Encoding utf8 tmp\eda_probe\actions_raw.txt
.\.venv\Scripts\python.exe tmp\eda_probe\dump_actions.py
.\.venv\Scripts\python.exe tmp\eda_probe\dump_actions.py check   # 校验落盘与原始一致
```

CLI 变版本后必须重跑这三条；`eda_adapter.health()` 也会把 CLI/daemon 版本号记进报告。

### 0.1 目录统计（`tmp/eda_probe/stats_actions.py`）

```text
总 action           = 202
  mutates=True      = 124      只读 = 78
  needsWindow=True  = 201      ← 只有 1 个（system.health）不需要窗口
  needsConfirm=True = 28
  artifact 3 / board 10 / debug 1 / document 10 / library 31 / pcb 90 / project 9 / schematic 45 / system 3
access.verification 分布：none 65 / dedicated 58 / save-reload 79
```

> **这就是为什么现在几乎什么都做不了**：202 个 action 里 201 个 `needsWindow: true`，
> 而 daemon 当前没有窗口连接。唯一还能跑的是 `--dry-run`（CLI 侧解析）与 `easyeda api`（离线）。

---

## 1. 方案 §14 的七个问题

### Q1 是否存在「独立的新建 PCB 文档」动作？——**typed action 层没有；SDK 层有 `createPcb`（纯包装缺口）**

逐域查证（`docs/easyeda-actions.json`）：

- **`document` 域 10 个 action**：`document.current`、`document.source.get`、
  `document.source.roundtrip`、`document.source.restore`、`document.open`、
  `document.close`、`editor.panels`、`view.fit`、`view.zoom`、`view.region`。
  **没有 create/new**；`document.open` 只打开已存在的文档。
- **`board` 域 10 个 action**：`board.list`、`board.current`、`board.create`、
  `board.new`、`board.new_pcb`、`board.copy`、`board.rename`、`board.delete`、
  `board.rebind`，加 `pcb.document.delete`（域标注为 board）。
  **没有「只建一个 PCB 文档」的 action**。
- **`pcb` 域**：`pcb.docs` 只能列；`pcb.doc-delete` 只能删；**没有 `pcb.new` / `pcb.doc-create`**。
- **SDK 层其实有**（`easyeda api show dmt_Pcb`）：

  ```text
  eda.dmt_Pcb.createPcb(boardName?: string): Promise<string | undefined>
  eda.dmt_Pcb.copyPcb(pcbUuid: string, boardName?: string): Promise<string | undefined>
  eda.dmt_Pcb.deletePcb / getAllPcbsInfo / getCurrentPcbInfo / getPcbInfo / savePcb
  eda.dmt_Board.createBoard(schematicUuid?, pcbUuid?)  @beta
  eda.dmt_Board.copyBoard(sourceBoardName)
  ```

  即：**平台能直接建 PCB 文档，缺的是 easyeda-agent 的包装**（和阻焊层是同一类缺口）。
  但要注意 `board.new_pcb` 的描述给了一个实测结论：「createBoard shell → createPcb into that board —
  **a one-shot createPcb is a silent no-op**」——单独调 `createPcb` 会静默失败，必须先有 board 壳子。

CLI 侧同样没有：

```text
$ easyeda doc --help
Available Commands:
  ls  open  ready  reload  source  switch        ← 没有 create
$ easyeda pcb --help | Select-String "new"
  new-board   Create a NEW board (板) with a fresh empty PCB page, bound to an UNBOUND schematic
```

**结论：typed action / CLI 层面不存在"只创建一个 PCB 文档"的动作**（这是本项目的执行边界，
因为禁止 JS 注入）；SDK 层的 `dmt_Pcb.createPcb` 说明这是**包装缺口**，不是平台做不到。
要拿到新 PCB，只能走 `board.*` 的建板路径（会连带建/绑原理图），或者人工在 UI 里建。

### Q2 `board.new` / `board.create` / `board.new_pcb` 各自语义，能否用于已有非空工程？

| action | 真实语义（action 描述的原文要点） | 输入 | 输出 | 对现有工程的影响 |
|---|---|---|---|---|
| `board.create` | 把**已存在**的原理图和/或 PCB 绑成一个 Board（组合）。「Unlike board.create (which only links existing docs)」 | `schematicUuid?`、`pcbUuid?` | `boardName` | 只建立分组，**不产生任何新文档**；对「拿到新 PCB」无帮助 |
| `board.new_pcb` | 新建一个 board + **一块全新的空 PCB 页**，绑到某个原理图（= UI 的「新建PCB / 原理图转PCB」）。内部两步 `createBoard shell → createPcb`，带回滚 | `schematicUuid?`（默认当前 board 的原理图）、`name?` | `boardName`、`pcbName`、`pcbUuid`、`schematicUuid` | **有硬前提：目标原理图必须尚未绑定 board**。`easyeda pcb new-board --help` 原文：「a schematic can belong to only ONE board … If the target schematic is ALREADY bound to a board, this command refuses (it would otherwise MOVE the schematic into the new board and leave the old board with just its PCB)」→ 已有正常 board 的工程**会被拒绝**；`--force` 会把原理图搬走、原 board 只剩 PCB，属于破坏性操作 |
| `board.new` | 在**当前工程**里建一整套：新原理图（≥1 页）+ 新 PCB + 绑定好的 board。内部 `createSchematic → createBoard(schematic) → createPcb(board) → 首页 → 可选改名`，任一步失败回滚 | `projectUuid`（必须**精确等于**当前工程）、`name?` | `boardName`、`schematicUuid`、`schematicPageUuid`、`pcbUuid`、`pcbName`、`partial`、`verified` | 前置条件只有两条：`projectUuid` 精确匹配 + 名字不冲突。**action 目录里没有声明"工程必须为空"**，但描述把它定位成「The bootstrap for an EMPTY project」。**能否用于非空工程 = 待实机验证**（见 §6 清单 A1） |

`board.copy`（复制 board 及其原理图+PCB）也能凭空多出一块 PCB，但它是**原 PCB 的副本**，
内容不干净，不适合做艺术图承载体。

### Q3 能否在指定工程中创建独立 PCB 文档，而不破坏原原理图 / 原 PCB？

**没有一条"纯文档级"的安全路径。** 按风险从低到高，实际可选：

**路径 A（推荐，待实机确认）：`easyeda board new --project <工程UUID> --name <板名>`**

- 语义上它**只新增**"新原理图 + 新 board + 新 PCB"，不碰任何已存在的文档；
  失败会自己回滚它本次创建的东西（「any failure deletes what this call created」）。
- 副作用：工程里会多一个原理图文档和一块新 board（对 PCB Art 场景可接受——
  艺术图不需要原理图，多出来的空原理图不影响制造）。
- 未定事项：非空工程是否被接受（目录未声明该前置条件，但描述建议空工程）。
- 取证命令（有窗口后先做，**只读判断在前**）：
  ```powershell
  easyeda board list --project <工程名或UUID>     # 先摸清现有 board
  easyeda board new --project <工程UUID> --name ART-01
  ```

**路径 B（有前提）：`easyeda pcb new-board --schematic <未绑定 board 的原理图UUID>`**

- 前提「存在未绑定 board 的原理图」在正常设计工程里几乎不成立。
- 若工程里**恰好**有未绑定的原理图，这条路最干净：只加 board + 空 PCB。
- **绝不允许**为了走通它而加 `--force`（会把原原理图搬进新 board，原 board 残废）。

**路径 C（零风险兜底，明确推荐给当前阶段）：人在 UI 里建 PCB，我们只做路由**

- 用户自己在 EasyEDA Pro 里「新建 PCB 文档」，然后把 `project` / `document`
  传给我们（`--project` / `--doc` 已经是 CLI 的全局 flag，`--doc` 会做
  「先切换并用 live `document.current` 确认，再编辑」的校验，不会写错文档）。
- 这条路不依赖任何未验证的建板语义，且完全符合「不允许自动创建未经确认的工程结构」。
- 代价：需要用户点一次鼠标。

**被明确排除的做法**（会破坏原结构，禁止使用）：

| 做法 | 后果 |
|---|---|
| `easyeda pcb new-board --force` | 原原理图被搬进新 board，原 board 只剩 PCB（原理图↔PCB 绑定被打断） |
| `easyeda board delete` / `pcb doc-delete` | 删除文档无 undo |
| `easyeda pcb clear` | 清空当前 PCB 的铜/丝印/器件（保留板框），是破坏性重置 |
| `easyeda project create` + 从头建 | 违背「在现有工程中操作」的项目约束 |

> **当前工具链的硬边界**：想要"程序化地在现有工程里凭空多一块干净 PCB 且零副作用"，
> v1.20.0 **的 typed action 做不到**。要么接受 `board.new` 附带一个空原理图（路径 A，待验证），
> 要么由人建（路径 C）。
>
> 但这不是平台限制：SDK 有 `eda.dmt_Pcb.createPcb(boardName?)`（还有 `copyPcb`），
> 只是没被包装成 action/CLI。要彻底消除限制，需要给 Connector 加一个
> `pcb.create` 类型的 action（内部 = `createBoard` 拿壳子 → `createPcb` 进去，
> 注意单独 `createPcb` 是 silent no-op）。这属于扩展 Connector，不是等上游加平台能力。

### Q4 `pcb.silk.import_svg` 能否返回 object id？——**能**

action 定义（`docs/easyeda-actions.json`）：

```json
"name": "pcb.silk.import_svg",
"mutates": true, "needsWindow": true,
"access": {"scope": "document", "effect": "write", "confirmation": "design",
           "verification": "save-reload", "batch": "allowed"},
"inputs": ["polygons (required: complex polygon … in mil)", "x (mil, required — artwork top-left)",
           "y (mil, required)", "layer optional (3|4, default 3)",
           "width optional (mil — image width hint)", "height optional (mil — image height hint)",
           "rotation optional (deg, default 0)", "mirror optional (bool, default false …)"],
"outputs": ["primitiveId", "layer", "x", "y", "rotation", "mirror", "contours", "bbox"],
"verifyWith": ["pcb.silk.list", "pcb.snapshot"]
```

所以：**返回 `primitiveId` + 渲染后 `bbox` + `contours`**，并且该 action 自带
`verification: save-reload`（easyeda-agent 会自己做一次保存-重载级验证）。

CLI 的 `--dry-run`（纯 CLI 侧解析，不碰 editor）输出的是另一个小 JSON
（`bbox/contours/vertices/width/height/minFeature/layer/x/y/mirror/rotation[/dfmWarning]`），
**不含 primitiveId**（它还没真正创建）。

### Q5 是否存在真正的铜层 / 阻焊层几何导入接口？

**铜层：有，三种。阻焊层：typed action 层没有（但 SDK 层有，缺的是包装）。**

铜层（都可落真实铜）：

| 用途 | action | 关键约束（原文） |
|---|---|---|
| 异形大块静态铜 | `pcb.fill.create` | `points`(mil, y-up 闭合多边形)、**`net` 可选**、`layer` 默认 1=TOP（2=BOTTOM，内层用 `pcb layers` 查 id）、`fillMode` solid/mesh/inner、`lineWidth` **仅接受 0.2 mil**。`layer=MULTI(12)` 变成挖槽。CLI：`easyeda pcb fill create --points '[[x,y],…]' --layer 1 [--net …]`，另有 `--force-large` 守护（单块 >25% 板框面积时要求显式放行） |
| 覆铜（会绕开障碍重新浇筑） | `pcb.pour.create` | **`net required (nonempty)`** —— 与 fill 不同，pour 必须绑网 |
| 导线 / 过孔 | `pcb.line.create`、`pcb.via.create` | 铜层 TOP=1/BOTTOM=2，坐标 mil y-up |

**阻焊开窗：没有 typed action。** 逐层取证：

```text
$ easyeda actions | (关键词全文检索 name+description+inputs+outputs)
/solder/i  → 只有 pcb.silk.align（文本里偶然出现），无 solder mask 动作
/mask/i    → 0 命中
/阻焊/i     → 0 命中
/开窗/i     → 0 命中
$ easyeda api search solder
  eda.pcb_PrimitivePad.create   … solderMaskAndPasteMaskExpansion（焊盘自带的阻焊扩张参数）
  eda.pcb_PrimitiveVia.create   … solderMaskExpansion（过孔自带）
  2 match(es)
```

即：SDK 里"阻焊"只以**焊盘/过孔的阻焊扩张参数**形式存在，没有"往阻焊层画一块图形"的公开方法。

但底层类型里有：

```text
$ cat references/types/TPCB_LayersOfImage.md
type TPCB_LayersOfImage = | TPCB_LayersOfCopper | TPCB_LayersOfCustom
  | EPCB_LayerId.TOP_SILKSCREEN | EPCB_LayerId.TOP_SOLDER_MASK | EPCB_LayerId.TOP_ASSEMBLY
  | EPCB_LayerId.BOTTOM_SILKSCREEN | EPCB_LayerId.BOTTOM_SOLDER_MASK | …
$ cat references/types/TPCB_LayersOfFill.md
type TPCB_LayersOfFill = | TPCB_LayersOfCopper | TPCB_LayersOfCustom
  | EPCB_LayerId.TOP_SILKSCREEN | EPCB_LayerId.TOP_SOLDER_MASK | EPCB_LayerId.TOP_PASTE_MASK
  | … | EPCB_LayerId.MULTI;
$ cat references/enums/EPCB_LayerId.md
  TOP = 1, BOTTOM = 2, TOP_SILKSCREEN = 3, BOTTOM_SILKSCREEN = 4,
  TOP_SOLDER_MASK = 5, BOTTOM_SOLDER_MASK = 6, TOP_PASTE_MASK = 7, BOTTOM_PASTE_MASK = 8,
  BOARD_OUTLINE = 11, MULTI = 12, DOCUMENT = 13 …
```

**所以能力边界是"包装缺失"，不是"平台做不到"**：

- `eda.pcb_PrimitiveImage.create(x, y, polygon, layer, …)` 与 `eda.pcb_PrimitiveFill.create(layer, …)`
  的 layer 类型**包含 5/6（阻焊层）**；
- 但 `pcb.silk.import_svg` 的 action 定义把 layer 写死成 `3|4`；
- `pcb.fill.create` 的 inputs 只写 `layer optional (default 1=TOP)`，**没有写死白名单**，
  CLI 的 `--layer int` 也没有白名单 —— 这意味着 `--layer 5` / `--layer 6`
  **有可能已经能落阻焊**，但**未经实机验证，不得假设**（见 §6 清单 B1）。

因此当前实现必须：
- 「金色裸铜 / 紫色主体」→ 落 `top_copper`（fill），**不含阻焊开窗**；
- 在 manifest / preflight / 执行结果里如实写「阻焊开窗无接口，露铜需人工处理」，
  不许把"铜画上去了"当成"露铜做好了"。`dark_purple_negative` 不落层。

### Q6 能否读取导入后的几何对象？

**分类型，结论是"能读一半"：**

| 对象 | 能否回读 | 依据 |
|---|---|---|
| 铜填充 `fill` | ✅ 能 | `pcb.fill.list` → `fills[].primitiveId/net/layer/fillMode/lineWidth/locked/geometryAvailable/source`，`includeBBox` 还能给 bbox。**注意 CLI 的 `pcb fill list` 只有 `--layer/--net`，没有 bbox 开关**，要 bbox 必须走 `easyeda call pcb.fill.list --payload '{"includeBBox":true}'` |
| 覆铜 `pour` | ✅ 能 | `pcb.pour.list`、`pcb.poured.list`（浇筑后的实际铜） |
| 禁区 `region` | ✅ 能 | `pcb.region.list` |
| 导线/过孔 | ✅ 能 | `pcb.line.list`、`pcb.via.list` |
| 整板快照 | ✅ 能 | `pcb.dump --include-copper --out <file>`：器件/板框/丝印/DRC 规则/铜层数，`--include-copper` 额外含 track/arc/via/pour/poured/region/static fill，每类带 `available/unknown`，不可观测的列进 `unsupported[]`。单位 mil、y-up |
| **丝印 SVG 图形（`eda.pcb_PrimitiveImage`）** | ❌ **没有直接通道** | `pcb.silk.list` 只列**文字**（`texts[]`：designator/value 属性 + 自由 STRING）；`pcb.image.list` 明确写「Read embedded PCB objects by ID or all … **Does not enumerate polygon images**」——它走的是 `pcb_PrimitiveObject`（DOCUMENT 层 13 参考图），不是 `pcb_PrimitiveImage` |

> 注意：CLI **没有** `pcb silk list` 子命令（`easyeda pcb --help` 里只有 `silk-add`/`silk-set`/`silk-align`/
> `silk-plan` 这些写/算命令）。要读丝印文字只能 `easyeda call pcb.silk.list`。
| 参考图（DOCUMENT 层 13） | ✅ 能 | `pcb.image.list`（`pcb.image.create` 的 `verifyWith`） |

SDK 层其实有 `eda.pcb_PrimitiveImage.get(ids)` / `getAll(layer?)` / `getAllPrimitiveId(layer?)`，
**能力在，但没有对应的 typed action**，而我们禁止 JS 注入 → 用不上。

所以丝印层的回读只能靠三条间接证据链：

1. **创建返回值**：`primitiveId` + `bbox` + `contours`（立即、权威，但不证明持久化）；
2. **action 自带的 `save-reload` 验证**（easyeda-agent 内部会做一次保存-重载级校验）；
3. **间接复核**：`pcb dump`（看 silk 段是否包含该图元 —— 待实机确认）、
   `pcb snapshot`（PNG 出图做视觉/像素级比对）、`pcb check`（DFM）。

> 这条限制必须写进 `verification.json` 的 `unverified[]`，不能宣称"回读通过"。

### Q7 是否支持保存 + 重新加载后的回读验证？——**支持，是四段式**

| 步骤 | 手段 |
|---|---|
| 保存 | `pcb.save`（= `easyeda pcb save`；PCB 编辑在内存里，必须显式 save） |
| 重载 | `easyeda doc reload [name|uuid]`：「save, close, and reopen a document — refreshes per-doc engine state」；另有 `easyeda doc ready` 做"只读身份校验不导航" |
| 回读 | `pcb.dump --include-copper`（几何）、`pcb.silk.list`（文字）、`pcb.fill.list`（铜填充）、`pcb.outline-get`（板框）、`pcb.layers`（层表） |
| 判定 | `pcb check`（DFM：锐角/悬空铜/坏过孔/颈缩/3W 耦合，只读）、`pcb drc`（native DRC 违规清单） |

`pcb.silk.import_svg` 的描述原文就写着「**Persists across doc reload + pcb save
(probe-verified)**」，以及「follow the reload → pcb.silk.list / pcb check → pcb save workflow」。

**待实机确认**：reload 之后 `primitiveId` 是否保持稳定（文档只说图形持久化，没说 id 不变）。
所以 `verify()` 比对时不能用 primitiveId 相等当唯一判据，必须同时比 bbox/contours。

---

## 2. dry-run 实测（`pcb silk-import-svg --dry-run`，纯 CLI 侧，不碰 editor）

原始记录：`tmp/eda_probe/DRYRUN-RESULTS.md`。全部命令形如

```powershell
easyeda pcb silk-import-svg --file <svg> --x 0 --y 0 --width <mil> --dry-run
```

### 2.1 单位：**1 SVG 用户单位 = 1 mil（默认），与 `width="54mm"` 属性无关**

同一份 `viewBox="0 0 54 86"` + `width="54mm" height="86mm"` 的 SVG，不给 `--width`：

```json
{"bbox": {"minX": 0, "maxX": 54, "minY": -86, "maxY": 0},
 "width": 54, "height": 86, "minFeature": 10, "contours": 2, "vertices": 10}
```

→ 输出 54×86 **mil**（不是 mm）。**`width="54mm"` 这种物理尺寸属性被完全忽略**，
只有 viewBox 的用户单位数值参与运算，且默认换算系数是 **1 unit = 1 mil**。
若把它当成 mm 直接导入，54×86 mm 的图会变成 54×86 mil（1.37×2.18 mm），小 39.37 倍。

无 viewBox 的 SVG 也一样：内容 20×30 用户单位的图 → `width:20, height:30`（mil）。

### 2.2 `--width` 的语义：**缩放"墨迹 bbox 宽度"，不是 viewBox 宽度**（关键发现）

`--width <mil>` 让 CLI 把**内容的包围盒宽度**缩放到该值，然后**把内容 bbox 的左上角
平移到 `(--x, --y)`**。两个推论都有实测：

| 探针 | 内容 bbox（mm） | 命令 | 输出 bbox（mil） |
|---|---|---|---|
| `probe_thin02.svg`（0.2mm 线 + 10×20 矩形，内容 20×60mm，起点 (10,10)） | 20 × 60 | `--width 2125.984 --x 0 --y 0` | `0..2125.984` × `0..-6377.953` → 高宽比 3.0 = 60/20 ✔ |
| 同上 | 20 × 60 | `--width 600 --x 0 --y 0` | `0..600` × `0..-955.556`（= 600×86/54 是**巧合**，实际是 600×3） |
| `probe_small.svg`（只有 10×10 方块，起点 (20,30)） | 10 × 10 | `--width 2125.984 --x 0 --y 0` | `0..2125.984` × `0..-2125.984`（正方形，**不是** 54×86） |
| `probe_54mm.svg`（内容正好满版 54×86） | 54 × 86 | `--width 2125.984 --x 0 --y 0` | `0..2125.984` × `0..-3385.827` ✔ |

→ **只要内容 bbox 不等于 viewBox，`--width 54mm` 就会把那一小块内容拉成 54mm 宽**，
并且**丢掉它在画布中的位置**（锚到 0,0）。这会让每个图层各自被裁剪+缩放+贴到板角，
**图层之间彻底失配**。

**正确做法（adapter 里已实现）**：先求出该 SVG 的墨迹 bbox（用户单位 = mm），然后

```
scale      = 39.37007874015748 mil/mm         # 1mm 转 mil，固定
--width    = (u1 - u0) * scale                # 内容宽（mm）× 39.3700787
--x        = board_x0_mil + u0 * scale        # 补偿内容左侧偏移
--y        = board_y0_mil - v0 * scale        # 补偿内容上侧偏移（注意 y 翻转）
```

实测验证（`probe_thin02`，内容 x∈[10,30] y∈[10,70] mm，未补偿前会被拉成 54mm 宽）：

```powershell
easyeda pcb silk-import-svg --file probe_thin02.svg `
  --width 787.4015748031496 --x 393.7007874015748 --y -393.7007874015748 --dry-run
# → bbox {minX: 393.700787401575, maxX: 1181.102787401575,
#         maxY: -393.7007874015748, minY: -2755.905787401575}
# 即精确落在 10..30mm × 10..70mm 的位置，1:1 mm 比例，minFeature 7.874 = 0.2mm ✔
```

### 2.3 坐标原点与 y 方向：`(x, y)` = **图形左上角**，PCB 坐标 **y 向上**

- `--x/--y` 就是 bbox 的 `minX` / `maxY`：`--x 1000 --y -1000` → `minX=1000, maxX=3125.984, maxY=-1000, minY=-4385.827`。
- 图形从 `y` **往下**（负方向）长：`minY = y - height`。
- 与 SVG 的 y 向下相反 → adapter 里必须显式翻转（`--y = board_y0 - v0*scale`）。
- **板子的数据坐标原点（板框左上角？中心？）未实测**：`pcb origin` 只管显示偏移
  （原文「This changes the coordinates displayed by the editor only; every primitive keeps
  the same API/data coordinates」），所以还得靠 `pcb outline-get` 读出板框 bbox 再推算。
  adapter 不写死原点：`board_frame()` 从 `outline-get` 取，取不到就把
  `origin_confirmed=false` + `blocked_reason` 写进 preflight.json。

### 2.4 min-feature 报警阈值

- CLI 参数：`--min-line-width`（mil），**默认 6**，帮助原文「JLCPCB silk minimum ≈ 6 mil」。
- 低于阈值时**不失败**（exit 0），在 JSON 里多一个字段：

```json
"dfmWarning": "min-feature 7.09 mil < 20.00 mil (JLCPCB silk minimum) — thin features may be clipped in fab",
"minFeature": 7.087
```

- 实测（`tmp/eda_probe/DRYRUN-RESULTS.md` 第 7/8 例）：0.1mm 的线按 1:1 落时 `minFeature=3.937`，
  默认阈值下就报 `min-feature 3.94 mil < 6.00 mil`；把阈值抬到 20 时报
  `min-feature 7.09 mil < 20.00 mil`（第 8 例的 7.09 是因为那张图被 `--width 54mm` 放大过）。
  **比较的是缩放后的 mil 值**，所以同一条线在不同 `--width` 下报警结论会变。

- `minFeature` 是**缩放后**的 mil 值（0.2mm 的线在 1:1 缩放下报 7.874；被拉到 54mm 宽时报 21.26）。
  圆环这种非矩形几何的 `minFeature` 是启发式（`flatten-tol` 会改变它），**不要当精确几何量用**。
- 本项目 `config.validation.min_feature_mm = 0.25`（= 9.842519685 mil），比嘉立创的 6 mil 更严 →
  adapter 显式传 `--min-line-width 9.842519685`，让 CLI 的 DFM 报警与我们自己的校验口径一致。
- `--flatten-tol`（曲线展平容差，mil，默认 2）：会改变顶点数与 `minFeature`，adapter 保持默认并记录，
  需要复现时在 plan 里显式给值。

### 2.5 「54mm 的 SVG 要给多少 `--width`」——确切数字

| 量 | 值 |
|---|---|
| 1 mm | `39.37007874015748` mil |
| **54 mm（板宽）** | **`2125.984251968504` mil ≈ `2125.984`** |
| 86 mm（板高） | `3385.8267716535435` mil ≈ `3385.827` |
| dry-run 若给 `--width 2125.984251968504` 且内容正好满版 | `bbox.maxX = 2125.984`，`height = 3385.827` ✔ |
| 取整到 `2125.98` | 误差 0.0043 mil ≈ 0.11 µm（可接受） |
| CLI 内部精度 | 输出/回显保留 3 位小数（`2125.984`），实测 bbox 与入参误差 <0.0005 mil |

**但注意 §2.2**：只有当**内容 bbox 宽度正好是 54mm** 时，`--width 2125.984` 才等于"54mm 宽"。
通用公式是 §2.2 那条 `(u1-u0)*39.3700787`。

### 2.6 其他实测要点

| 项 | 结论 |
|---|---|
| 填充规则 | **even-odd**，孔洞靠嵌套轮廓实现（圆环探针 → `contours: 2`，内外圆各一条） |
| `fill="none"` / `fill-opacity="0"` | **不参与"无墨"判断**：这类"框"会被当成真图形 → 探针 `probe_frame_none`/`probe_frame_alpha0` 都报 `contours: 2`、`minFeature 393.7`。**不要用透明框来给 bbox 撑边** |
| 零长度线段锚点（`M0,0 L0,0 M54,86 L54,86`） | 能撑开 bbox 到 54×86，但 `contours: 3`、`minFeature: 0` → 会多出退化图元，**不采用** |
| 只有 move 的空子路径（`M0,0 M54,86`） | 被完全忽略（contours 仍 1），撑不开 bbox |
| `<line>` 无填充 | 会生成一条零面积轮廓（contours +1），能撑 bbox，但同样引入退化图元，**不采用** |
| `stroke` | 不描边：只有 fill 进几何。**细线必须用填充矩形/多边形表达**（方案 §10.7 的判断正确） |
| `--layer 4` | 自动 `mirror: true`（底层丝印），bbox 不变 |
| `--height` 单独给 | 同样按内容 bbox 高缩放，等比 |
| XML 注释 | 注释里**不能出现 `--`**（`parse svg: XML syntax error … invalid sequence "--"`）——我们的 SVG 生成器要注意 |
| 输出格式 | 全部输出是**单个 JSON 对象**（缩进 2），失败时是纯文本错误到 stderr（如 `parse svg: …`），exit code 非 0 |

---

## 3. 对 adapter 的硬性要求（由上面结论推导）

1. **禁止**把 `--width 2125.984` 写死给所有图层。必须逐层算内容 bbox 并补偿 `--x/--y`
   （否则图层互相错位，这是会报废板子的错误）。
2. **禁止**用 `fill="none"`/透明元素给 bbox 撑边（会被当墨）。
3. 板框原点从 `pcb.outline-get` 读，不猜；读不到 → `blocked_reason` + `origin_confirmed=false`。
4. 丝印层回读只能给"间接证据"，`verification.json` 必须列 `unverified[]`。
5. `dark_purple_negative` → `unsupported` 且写明原因；阻焊开窗 → 在结果里写
   「露铜需人工处理」，不得宣称成功。
6. `pcb.fill.create` **没有 dry-run**，只能做几何自检并标 `dry_run_available=false`；
   且单块 >25% 板框面积会被 `--force-large` 守护拦下（艺术图整块铜很容易命中，需要显式放行策略）。
7. 失败即停、不重试（方案 §18.3）：任何 task 失败后，后续 task 一律标
   `skipped_after_failure`，并保留已完成记录。

### 3.1 铜层的孔洞表达不了（实现时才暴露的限制）

`pcb.fill.create` 的 `points` 是**一条简单多边形**（单环，`[[x,y],...]`），没有 `holes` 参数；
SDK 的 `create(layer, complexPolygon: IPCB_Polygon, …)` 同样是单个 `IPCB_Polygon`。
而 SVG 的 even-odd 孔洞是**多条轮廓**（示例圆环 → `contours: 2`）。

后果：金色/紫色区域里如果有"环"或"字腔"（典型如字母 O 的内孔、圆环logo），
铜会被填成实心——**这不会短路（无网铜），但会把该镂空处变成铜，视觉与制造意图不符**。

当前处理（adapter 已实现，如实上报）：
- 用 even-odd 嵌套深度把轮廓分成外环/孔洞；
- **只把外环出成 `fill.create` 任务**；
- 孔洞数量写进 `plan.warnings`，并在 `preflight.json` / `execution_log.json` 里保留，
  明确写「孔洞区域会被铜填满，需人工在 EDA 里挖空」。

要真正支持孔洞，需要以下之一（都不在 v1.20.0 里）：
`pcb.fill.create` 增加 `holes`/多环 payload；或暴露 `pcb.pour.create` 的 `source` 多环；
或一个 `pcb.fill.cut` 类的挖空 action。

### 3.2 板框原点未确认时的处理

`pcb origin` 只管显示偏移（原文「This changes the coordinates displayed by the editor only」
「every primitive keeps the same API/data coordinates」），所以真实落位必须来自
`pcb.outline-get` 的 bbox。adapter 的口径：

| 情况 | 处理 |
|---|---|
| `outline-get` 成功 | `board_origin_mil = [bbox.minX, bbox.maxY]`，`origin_confirmed = true`，并校验板框尺寸 vs manifest（容差 0.5mm） |
| 失败 / 无窗口 | **假设**板子数据原点在板框左下角（`frame = [0,0,w,h]`），`origin_confirmed = false`、`origin_source = "assumed_board_origin_bottom_left"`，并把"可能错位，需 outline-get 复核"写进 warnings 与 manual_actions |

绝不把假设当已验证——`preflight.json` 的 `origin_confirmed` 是外部可判据。

---

## 4. 图层 ↔ 制造层映射（与 `layer_specs.py` 一致，此处只记结论）

| 视觉层 | 制造目标 | 手段 | 当前是否可自动完成 |
|---|---|---|---|
| `white_silkscreen` | TOP_SILKSCREEN (layer 3) | `pcb.silk.import_svg` | ✅ 可（整层一个 SVG，一次导入） |
| `gold_exposed_copper` + `purple_top_art` | TOP_COPPER (layer 1) | `pcb.fill.create`，**每个连通块一次** | ⚠️ 铜可以，**阻焊开窗不行** → 露铜/覆盖的视觉差异无法自动实现 |
| `dark_purple_negative` | 不落层 | — | ❌ 负空间，`unsupported` |

---

## 5. 版本事实与升级建议（需用户决定，本次未执行）

```text
$ easyeda update --check
easyeda-agent v1.20.0  →  latest v1.22.0
  cli        behind   1.20.0 → 1.22.0
  daemon     mismatch 1.20.0  (port :60832)
  connector  no-window
→ NOT READY
```

- 现状 **CLI 与 daemon 同版 v1.20.0**（这一点是好的：`versionGate.verdict = ok`）。
- 上游 v1.22.0 可能存在**新增 action**（例如阻焊/文档创建）。升级会改变 action 目录，
  必须先重跑 `easyeda actions` 并 diff `docs/easyeda-actions.json`。
- 升级属于"改环境"，不在本次任务授权范围内 → 只记录，不执行。

---

## 6. 等 EasyEDA 窗口连上后必须补做的实机验证（按风险排序）

> 前提：`easyeda health` 的 `connector` 变 ok。所有验证都在**测试工程**里做，
> 先 `pcb dump --out` 存基线快照，改完再 dump 一次做 diff。

### A. 路由与建板（决定整体流程可行性）

| # | 验证项 | 命令 | 通过标准 |
|---|---|---|---|
| A1 | `board.new` 在**非空工程**是否被接受 | `easyeda board list --project <P>`（先存基线）→ `easyeda board new --project <UUID> --name ART-TEST` | 返回 `verified: true` 且**原有 board/原理图/PCB 一个不少**；失败则回落路径 C（人工建） |
| A2 | 新 PCB 的 `pcbUuid` / 文档名 | `easyeda pcb docs`、`easyeda doc ls --json` | 能拿到新 PCB 的 uuid+name，且 `document.current` 切过去后 uuid 一致 |
| A3 | `board.new_pcb` 的拒绝行为是否如文档所述 | `easyeda pcb new-board`（在已绑定的原理图上，**不加 --force**） | 期望被拒绝且**工程无变化**（用 A1 的 dump 对比）。**只验证拒绝语义，不验证 --force** |
| A4 | `--doc` 路由是否真的把写入钉在指定文档 | `--doc <新PCB> easyeda pcb fill create …` 后 `pcb docs` + `document.current` | 铜出现在新 PCB，原 PCB 无变化 |

### B. 阻焊层真实能力（决定"露铜"能不能自动做）

| # | 验证项 | 命令 | 通过标准 |
|---|---|---|---|
| B1 | `pcb.fill.create` 是否接受 layer 5/6 | `easyeda call pcb.fill.create --payload '{"points":[[…]],"layer":5}'`（只在测试 PCB 上） | 返回 `layer: 5` 且 `pcb.fill.list --layer 5` 能查到；若报错则确认"阻焊无接口"，回落到"人工处理" |
| B2 | `pcb.silk.import_svg` 的 layer 白名单 | `easyeda pcb silk-import-svg --layer 5 …`（先 `--dry-run` 看是否直接拒绝） | 期望 CLI 拒绝（action 定义只允许 3/4） |
| B3 | 阻焊层在制造输出里的表现 | 导入后 `easyeda pcb export-gerber` | gerber 里出现对应 GTS/GBS 层内容（这是"真的开窗了"的唯一硬证据） |

### C. 丝印导入与几何正确性

| # | 验证项 | 命令 | 通过标准 |
|---|---|---|---|
| C1 | 一次真实导入的返回值 | `easyeda pcb silk-import-svg --file <版面SVG> --x … --y … --width … --layer 3` | 返回含 `primitiveId`、`bbox`、`contours`；bbox 与 dry-run 预测一致（误差 <1 mil） |
| C2 | **图层配准**（最关键） | 用两块内容 bbox 不同的 SVG（如 `tmp/eda_probe/probe_small.svg` 与 `probe_thin02.svg`）各导入一次，`pcb dump` 后比 bbox | 两块的相对位置与 SVG 里一致；证明 §2.2 的补偿公式在真实导入路径上同样成立 |
| C3 | 板框原点 | `easyeda pcb outline-get` + `easyeda pcb origin get` | 得到板框 bbox（minX/maxX/minY/maxY）；确认"板框左上角"对应的 mil 坐标，回填 adapter 的 `board_frame()` |
| C4 | 回读通道 | 导入后 `easyeda pcb silk.list`、`easyeda pcb image list`、`easyeda pcb dump --include-copper --out` | 明确回答"哪个命令能看到这块图"；若都看不到 → 确认 Q6 的结论，verification 只能给间接证据 |
| C5 | save/reload 持久化 | `easyeda pcb save` → `easyeda doc reload` → `pcb dump` | 图形还在；记录 `primitiveId` 是否变化 |
| C6 | DFM | `easyeda pcb check`、`easyeda pcb drc` | 记录 0.2mm 线、丝印间距、无网铜（netless）的告警原文，用于校准 `validators` 阈值 |

### D. 铜层填充

| # | 验证项 | 命令 | 通过标准 |
|---|---|---|---|
| D1 | 无网 fill 是否合法 | `easyeda pcb fill create --points '[[…]]' --layer 1`（**不带 --net**） | 成功且 `pcb.fill.list` 能查到 net 为空；`pcb check` 报 netless 属预期 |
| D2 | `--force-large` 守护 | 用 >25% 板框面积的多边形 | 记录是否被拦、放行后是否成功 |
| D3 | 大量连通块（艺术图典型） | 用 20+ 个小多边形循环 create | 记录耗时与失败率，决定是否需要分批/限流 |
| D4 | 复杂多边形（带孔） | 用圆环 SVG 的轮廓点直接喂 `--points` | fill 是否支持多环（`points` 只是单环）→ 决定"带孔的铜"要不要拆成外环+挖空策略 |
| D5 | 多环 payload 能否被接受 | `easyeda call pcb.fill.create --payload '{"points":[[[外环…]],[[内环…]]],"layer":1}'` | 报错则确认 §3.1 的孔洞限制，回落到"人工挖空" |

### E. 端到端

| # | 验证项 | 通过标准 |
|---|---|---|
| E1 | 54×86mm 三层（丝印+铜）按 1:1 导入 | 与 PNG 预览叠加比对，偏差 <0.5mm |
| E2 | save → reload → dump → 比对 | `verification.json` 里 `verified[]` 有真实证据，`unverified[]` 只剩丝印图形一项（或已消除） |
| E3 | 原工程未被破坏 | 全程 `pcb dump` 基线 diff：原 PCB / 原原理图字节级不变 |

---

## 7. 已落地实现（本仓库）

| 文件 | 内容 |
|---|---|
| `pcb_art/eda_adapter.py` | `EDAAdapter` + `CliResult`，契约 C 节的方法全部实现；额外提供 `build_plan` / `board_geometry` / `inspect_action` / `execution_log`。纯 `subprocess` + `list[str]` 传参，无 JS 注入。 |
| `tests/test_eda_adapter.py` | 79 个离线用例（不需要 EasyEDA 窗口）。`pytest tests/test_eda_adapter.py` → 79 passed。 |
| `docs/easyeda-actions.json` | 202 个 action 的全量目录，adapter 用它查表判存在性/必填项/是否可变。 |

实现里刻意做的几件事（都对应上面的实测结论）：

1. **逐层算墨迹 bbox** 再算 `--width/--x/--y`（`parse_svg` → `placement_for_bbox`），
   不用固定 `2125.984`；自带一个最小 SVG 解析器（rect/circle/ellipse/polygon/polyline/
   path 的 M L H V C S Q T A Z、`<g>` 的 translate/scale/matrix），失败就明确报错而不是猜。
2. **y 轴翻转显式做**：`--y = 板框顶 - v0 * 39.3700787`。
3. **铜层按连通块拆任务**，孔洞只上报不出任务（§3.1）；>25% 板面积自动补 `--force-large`。
4. **健康状态三态**（`ok` / `connector_missing` / `daemon_down` / `unknown`），
   且明确不拿 exit code 当就绪信号（`easyeda health` 在 connector 坏掉时仍返回 0）。
5. **action 白名单**：`EXECUTABLE_ACTIONS` 只含 4 个落层/参考图 action；
   `board.new` / `board.new_pcb` / `pcb.page.clear` / `pcb.doc-delete` 等在
   `FORBIDDEN_ACTIONS` 里，执行前直接拒绝（整批拒绝，不写任何东西）。
6. **失败即停**：`execute` 遇到第一个失败就 `stopped_at`，后续 task 标
   `skipped_after_failure`，`execution_log.json` 里带完整 `argv/code/elapsed_s`。
7. **verification 的诚实性**：丝印图形一定进 `unverified[]`（因为确实没有读接口），
   只有铜层能在 `pcb.fill.list` 里按 bbox 命中才算 `verified[]`。
8. **命令行长度守护**：`pcb.fill.create` 只能把点写在 `--points` 里，Windows 单条命令行
   上限 32767 字符（一个顶点约 20 字符 → 单条轮廓上限约一千多点）。adapter 的
   `MAX_ARGV_CHARS = 30000`，超了在 dry-run 就报 problem、execute 直接判失败并停，
   不会让 OS 抛一个看不懂的错误。艺术图若轮廓点太多，需要在矢量化阶段简化。

> 已知与本次任务无关的噪声：仓库里 `tests/test_texture.py::test_texture_for_negative_space_is_skipped`
> 目前是红的（属图像处理组模块，不在 EDA 组改动范围内，未触碰）。
