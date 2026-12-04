# 交接文档 — PCB Art 自动化

> 写于 2026-12-03 16:00；**16:55 大修**（补阻焊开窗、跑通 DRC、修两个致命 bug、
> 把三次调用固化成 `pcb-art to-eda`）；**17:20** 查出"预览和原画差太多"的元凶
> 是丝印明度网点并关掉；**18:05 按 V1.1 落地 P0**（专用 PCB 文档、非空板拒绝、
> 清理回读与幂等、Gerber 逐层数值审计、Gate A–D）。
> 规范以 `docs/PCB-Art-Automation-V1.1-实测驱动版.md` 为准，本文只写**实测状态**。

## 〇、先看这里：当前真实状态

`project_002` 现在画在**专用艺术板 PCB2** 上（本轮按 V1.1 §3.3 新建并登记）：

| 项 | 值 |
|---|---|
| 工程 | `测试‘` / `a8db112da04d43f1be75272313dc7b55` |
| 艺术板 | **PCB2** / `0a0687a88e5fba7f`（业务对象 0：无器件/走线/焊盘/过孔） |
| 旧板 | PCB1 / `bddccb8520c9b402` —— 上一轮的图还留在上面，**已不是写入目标** |

板上的几何（Gerber 逐层核验通过）：

| 层 | 内容 | 板上数量 | Gerber 区域数 |
|---|---|---|---|
| 11 板框 | 54×86mm，用 `'L'` 闭合多边形画 | 1 条 | GKO `0..54 × 0..86` |
| 3 顶层丝印 | `white_silkscreen` | 306 | GTO 306 |
| 1 顶层铜 | `purple_top_art` + `gold_exposed_copper` | 335+77 | GTL 412 |
| 5 顶层阻焊**开窗** | 金色那一份（露铜靠它） | 77 | GTS 77 |

### 闸门状态（`pcb-art gates -p project_002`）

| 闸门 | 状态 | 关键数值 |
|---|---|---|
| A 分层产出 | **PASS** | 覆盖率偏差 0.60 / 0.80 / 0.54 / 1.94 pp（阈值 3pp） |
| B EDA 写板 | **PASS** | 身份一致、清理回读 795→0、写后 412/306/77 全中、两次执行计数一致 |
| C Gerber | **PASS** | 各层 bbox 与源几何逐项吻合、区域数 412/306/77 全等 |
| D 可制造性 | **FAIL** | 窄面积占比 0.574/0.862/0.490%（<1% 通过）；**铜到板边 0.000mm** |

### 还原度（6 张图实测，详见 `docs/还原度基准.md`）
**⚠️ 那次的测法是错的**：把 `bench/images/*` 这类**参考图**直接喂进了分层阶段，
跳过了项目真正的第 2–5 步（分析 → 提示词 → Qwen 生图 → 确认）。
参考图本来就不是四色稿，所以"还原度低"是必然的，且与系统无关。
结论只能用来说明"四色介质的上限"，不能评价系统还原度。

其中仍然成立的两条：

- 管线在四色基础上的后处理损失**恒定在 0.082–0.089 SSIM**，不随图变——管线本身没问题。
- **SSIM 高不代表还原好**：`03_liz` 白色占 93.9%，两张图都接近纯白，SSIM 仍 0.80。

**已回滚的错误**：曾经在 Gate A 加"单一颜色不超过 90%"的硬判据。
线稿白底天然 90% 白，会被误杀。判断应该发生在**分析阶段**，结论写进**提示词**
（详见 `docs/还原度基准.md` 的"正确的位置"）。

### 按正确链路重测（已跑通）

`pcb-art risks` 在出图前算四色风险（白压白 / 浅色缺层次），产出
`prompts/prompt_addendum.md`，由 Director 拼进提示词；生图后再评估一次。

判据**不看绝对占比**，看白区**内部**的明度跨度（腐蚀掉边缘再算 p90−p10）——
线稿白占比再高，内部是平的，不会误判。

| 图 | 参考白% | 生成白% | 参考风险 | 生成风险 |
|---|---|---|---|---|
| `03_liz` | 93.9 | **10.8** | 白压白 + 缺层次 | 无 |
| `01_miku`（对照） | 29.5 | 28.6 | 无 | 无 |

对照图 `tmp/e2e/contact_sheet.png`。端到端脚本 `scripts/e2e_generate.py`。

### exact 模式：细节丢失的根因与修复（2026-12-03 晚）

用户发现"成板材质图比生成图丢了很多细节"。定位：**处理链多余**，不是碎片本身。
生成图本来就是干净四色，管线却还在做开闭运算、填孔、孤立块过滤、0.35mm 加粗、
轮廓简化——每一步都在啃边（把眼睛糊成黑块、领结啃断、边界冒杂点）。

新增 `pipeline.style: exact`（已设为默认）：
- 开闭运算 → 0，填孔 → 关，加粗/降噪/内缩/纹理/网点 → 全关
- 轮廓简化 → 0，min_area → 1px
- **小孤岛不合并**：原样交给嘉立创内置程序处理（用户要求，2026-12-03 定）

实测（`tmp/e2e/03_liz/generated.png`）：

| 模式 | 与理想四色逐像素一致 | 碎片合计 | 窄面积（白/紫/金） |
|---|---|---|---|
| `flat` | 97.28%（网点图上只有 94.11%） | 429 | 0.26 / 0.25 / 0.91 % |
| `exact`（无合并） | **100.00%** | 约 6400 | 0.92 / 0.91 / **1.51 %** |

详细对比：`tmp/e2e/03_liz/detail_compare.png`（左=理想四色，中=flat，右=exact）。
带网点的那张图转成 SVG 后是 **5836 个子路径**，写 EDA 要几分钟。

**代价要说清楚**：exact 保留细线，窄于 5mil 的面积比上升，
金色 1.51% 已超 Gate D 的 1% 阈值。保真与可制造是正面冲突，不是 bug。

⚠️ `project_002` 板上现有图形是 `lineart` 模式生成的。切到 exact 后
**需要重跑 `layers` → 重新 `approve-layers` → 重写板**才会生效，本轮没有动它。

**唯一没过的就是 Gate D 的板边间距**，这是设计取舍不是代码 bug：这张图满幅出血。
`board.edge_strategy` 必须显式选一种（`leave_margin` / `non_copper_bleed` /
`manufacturing_waiver` + `waiver_note`），选了才能过闸门。

> `--copper-inset 0.3` 一把梭**不可行**：实测紫色多边形 335→105、金色 77→47，
> 因为图上大量特征细于 0.6mm。

成板观感看 `projects/project_002/previews/materials.png`；
验收报告看 `projects/project_002/reports/final_acceptance.md`。


## 一、这个项目在做什么

把一张动漫插画变成**可以真的打样出来的 PCB 艺术画**。

- 板子：**54 × 86 mm**（竖版），`dpi = 542` → 画布 **1152 × 1835 px**
- 四种视觉颜色 → 只用 **3 个可制造层**：

  | 视觉色 | 物理层 | 说明 |
  |---|---|---|
  | 白 `#F5F3ED` | **top_silkscreen** | 丝印 |
  | 金 `#D9A43B` | **top_copper** | 露铜/沉金 |
  | 紫红 `#A34A82` | **top_copper** | 阻焊下的铜 |
  | 黑紫 `#292333` | **无铜** | 基板本色 |

- **核心语义（原始 spec 写错了）**：4 个视觉色 ≠ 4 个层。`top_copper` 同时承载金和紫红。
- **PCB 是"深色板 + 亮色丝印"，不是"白纸 + 黑墨"**。这是所有 prompt 设计的第一原则。

## 二、现在到哪一步了（重要）

### ✅ 已经跑通：图 → 层 → 真实板子 → Gerber

2026-12-03 实测，`project_002`（三玖）完整写进了 EasyEDA：

| 层 | SVG 子路径 | 画上 | 用时 |
|---|---|---|---|
| `white_silkscreen` → 层 3 | 462 | **462** | 20.3s |
| `purple_top_art` → 层 1 | 335 | **335** | 14.7s |
| `gold_exposed_copper` → 层 1 | 77 | **77** | 3.0s |
| 板框 54×86mm | — | ✅ 读回 54.000 × 86.000 | — |

**Gerber 导出成功**：

```js
await eda.pcb_ManufactureData.getGerberFile('pcbart_test')
// → { name:'pcbart_test', size:305806, type:'application/zip' }
```

> ⚠️ **这次"验证通过"是不完整的。** 当时只确认了"能导出、文件有 300KB"，
> 没有核对坐标。后来做整板 Gerber 核验才发现：那一版板框在
> `Y = -86..0`、艺术图在 `Y = 0..86`，**图整体在板框外面 86mm**（原因见第三节 ④）。
> 教训：Gerber 能不能导出 ≠ 几何对不对；必须逐层比坐标范围。

### 关键突破：通道换了

原来打算走 `easyeda-agent` CLI（`eda_adapter.py`，2457 行）。
**那条路在这台机器上彻底不通**：EasyEDA 4.1.93 上连接器握手后立即 EOF 断开。

现在走的是 **EasyEDA 自带的 `Run API Gateway` 扩展 + `easyeda-api` skill 的 bridge**：

```
C:\Users\24628\.dsh\skills\easyeda-api\scripts\bridge-server.mjs
端口 49620-49629，SERVICE_ID = "easyeda-bridge"
POST http://127.0.0.1:49620/execute  {"code": "<js>"}  ->  {"success":true,"result":...}
```

**用它的两个前提**（缺一不可，11-30 失败就是因为这两点）：
1. **必须在 EasyEDA 里打开一个 PCB 文档**（停在主页连不上；打开后 `EDA Agent` /
   `API Gateway` 会变成顶层菜单，而不是藏在「高级」子菜单里）
2. **bridge 进程必须活着**（普通 node 进程，父 shell 退出会带走它；端口被占时
   EasyEDA 会往 49621 顺延，客户端不能写死 49620）

## 三、三个致命坑（都踩了很久，不要再踩）

### ① `L` 模式多边形必须显式闭合

```
[0,0,'L',20,0,20,20,0,20]       → createPolygon 成功，fill 报「无法创建填充图元」
[0,0,'L',20,0,20,20,0,20,0,0]   → 成功（首点重复一次）
```

错误**只在 fill 阶段暴露**，`createPolygon` 一脸正常。极易误判成"越界""太小"
"必须在板框内"——**都不是**，对照实验证过。

### ② 数据单位是 mil，不是 mm

传 `['R',0,0,54,86,0,0]` 画板框，读回 `2125.98 × 3385.83`。
`2125.98 / 54 = 39.37` = mm→mil 系数。54 被当成 **54 mil = 1.37mm**。

后果隐蔽：图形**确实画出来了**，只是缩到 1/39，满板上根本看不出来。
`eda_bridge.py` 里 `mm2mil()/mil2mm()`，`poly_rect`/`poly_line`/`board_bbox` 已全部自动换算。

### ③ `fill_count(layer)` 的层过滤参数不生效

`getAll(undefined, layer)` 传了层号仍返回全部，会让人以为"一个都没画上"。
改成 `getAll()` 再 `.filter(f => f.layer === N)`。

### ④ 板框必须用 `'L'` 画，不能用 `['R',…]`

```
['R', 0, 0, 54, 86]        → Gerber 导出 Y = -86 .. 0
'L' 闭合多边形 (0,0)…(0,0) → Gerber 导出 Y =   0 .. 86   ✅
```

画布上两种画法看着一模一样，但 **`R` 的 y 被当成"上边缘、向下延伸"**，
而艺术图用 `'L'` 绝对坐标原样保留。结果板框在 Y 负半轴、图在 Y 正半轴，
**差整整 86mm**：板子做出来图会落在板框外面。

这个坑一直是存在的，之前"Gerber 导出成功 299KB"就当验证通过了，
**没核对过坐标**。教训：Gerber 能不能导出 ≠ 几何对不对，必须比对各层
坐标范围是否落在板框内。

### ⑤ `dmt_EditorControl.getCurrentRenderedAreaImage()` 会给过期帧

EasyEDA 窗口**不在前台**时它返回缓存的旧画面——实测连续两次调用
（中间明明新增了图元）返回**字节完全相同**的 PNG，差点据此判定"板子是空的"。

要取证就用 `scripts/capture_window.py`（`PrintWindow` + `PW_RENDERFULLCONTENT`），
它把指定窗口画进我们给的 DC，**不改变 Z 序、不激活窗口**，符合"不要抢前台"。

### ⑥ `clear_all` 曾静默删不掉填充

旧代码里删除折线和删除填充**共用同一个过滤条件字符串**，而填充那段回调
形参是 `f`，条件里写的却是 `p.layer` → `p is not defined` 抛在 `filter` 里，
被外层 `catch` 吞掉，返回值永远是 `fills: 0`。

后果：看起来"清干净了"，其实一个没删，再画一遍就把整张图**叠在旧图上**。
本项目曾叠成 3 套（层 1 = 1236 = 412×3），是 Gerber 区域数从 77 变 154 才暴露的。

已修（两份条件分开生成，内层错误现在会抛出来），并有回归测试
`tests/test_eda_bridge.py::test_clear_all_uses_matching_callback_names`。

### ⑦ DRC 通过是**假绿灯**（对纯填充艺术图）

`eda.pcb_Drc.check()` 对本项目图返回 0 违规，但**这不代表可制造**：

- 所有填充的 `net` 都是空，EasyEDA 的间距/线宽规则按"不同网络之间"判定，
  netless 填充互相之间**根本不检查**
- 对照实验：两个 5×5mm 铜填充相隔 **0.02mm**（远小于 0.127mm），
  `check(true,false,true)` 仍返回空数组
- 填充也不参与线宽规则（`strokeWidthMin` 只对 track 生效）

真正能抓问题的只有 `scripts/measure_features.py`（自己按距离变换量）。
它能抓到的 11 条 DRC 违规**只有**"板框到铜"这一类——因为板框是 polyline，
走的是另一套检查。

### ⑧ bridge 不能并发调用

两个 `POST /execute` 同时打过去，后一个会报
`指定的主题消息在对应的画布内没有相关订阅`（HTTP 500）。
所有调用串行发。另外**必须停在 2D PCB 标签页**（doctype 3）：
3D 预览标签（doctype 15）激活时 `pcb_Drc` 找不到 2D 画布，报同样的错。
切回 2D：`eda.dmt_EditorControl.openDocument('<pcbUuid>')`。

### ⑨ 栅格化 SVG 做预览时**不要翻 Y**

SVG 的 y 本来就是"自上而下"，和图片数组同向，直接 `y * px_per_mm` 就行。
翻一次会得到上下镜像——头像这种构图一眼看不出来是镜像，容易漏。
（写进 EasyEDA 时才需要翻，因为 EDA 的 y 向上。）

### ⑩ 丝印「明度网点」是画质杀手，默认已关

`pipeline.tonal_screen` 会让 `_silk_tonal` 把白色区按明度分三档：
**只有最亮的 22% 保留实心**，中间 40% 打网点，最暗 38% 用 45° 排线**直接挖掉**。

后果（project_002 实测）：白层 29.5% → 17.4%（-12pp），脸和手从浅色块变成
"网点 + 排线"，眼睛被吃成黑斑；碎片数 540。关掉后白层回到 30.1%，
碎片 227，与"理想四色"（只量化不清理）的像素一致率 **84.8% → 95.9%**。

而且它**顺带恶化可制造性**：白层"窄于 5mil 的面积占比" 0.15%（关）vs 0.70%（开）
—— 网点本身就在制造大量细结构。

`min_line_mm: 0.35` 要**保留**：关掉它紫层该指标从 0.22% 涨到 1.33%。两件事分开看。

诊断方法（可复用）：拿原画只做 `quantize_lab`、不做任何清理，得到"理想四色"，
再和成品逐像素比。差得多就说明是后处理吃掉的，不是介质不行。
脚本：`tmp/diag_preview_gap.py`（三联对照）、`tmp/diag_ablate.py`（开关消融）。



## 四、`/execute` 的硬约束

1. **必须写字面 `return`**：服务端用 `new Function(code)` 执行，`1+1` → `null`，`return 1+1` → `2`
2. **async 可用**：`return (async () => { … })()`，bridge 会等 resolve
3. **多边形是"命令+数字"扁平数组**，不是点对象数组：

   ```
   ['R', x, y, w, h, rot, round]        矩形
   [x0, y0, 'L', x1, y1, x2, y2, …]     折线（**必须闭合**）
   ['CIRCLE', cx, cy, r]                圆
   ```

   传 `[[x,y],…]` / `{points:[…]}` 一律返回 undefined（四种写法全试过）

4. **Fill 与 Polyline 参数顺序相反**：

   ```
   pcb_PrimitiveFill.create(layer, polygon, net?, …)         # 先层
   pcb_PrimitivePolyline.create(net, layer, polygon, width)  # 先 net 后层
   ```

5. **SVG 的 Y 轴向下、EasyEDA 向上**：`y_eda = board_h - y_svg`，别忘了

## 五、文件清单

### 新写的（这条通道的核心）

| 文件 | 作用 |
|---|---|
| `pcb_art/eda_bridge.py` | `EdaBridge` 类，封装 `/execute`：读层/画框/画填充/清空 |
| `pcb_art/svg_layers.py` | **SVG 解析 + 坐标换算的唯一事实来源**（原来只长在 `scripts/svg_to_eda.py` 里），含 `LAYER_TARGETS` 落层规则 |
| `pcb_art/eda_write.py` | `pcb-art to-eda` 的实现：整板一次画完（含阻焊开窗、板框、Gerber 核验） |
| `pcb_art/cli.py` | `pcb-art` 入口，新增 `to-eda` 子命令 |
| `scripts/svg_to_eda.py` | 单层调试入口（现在只是 `svg_layers` 的薄包装） |
| `scripts/capture_window.py` | 不抢前台截指定窗口（`PrintWindow`）——取证用 |
| `scripts/measure_features.py` | 量最小线宽/间隙/**窄于 5mil 的面积占比**——DRC 抓不到就靠它 |
| `scripts/verify_mask_alignment.py` | 验证阻焊开窗与铜在 Gerber 里逐点对齐（下单前跑） |
| `scripts/preview_materials.py` | 按真实材质合成预览图（基板/阻焊/露铜/丝印） |
| `scripts/fidelity_bench.py` | 多图还原度基准：拆成"介质上限 / 端到端 / 管线代价"三个数 + 对照图 |

### V1.1 落地的 P0 模块

| 文件 | 作用 |
|---|---|
| `pcb_art/eda_preflight.py` | 目标身份核验 + 空板检查 + 专用艺术板登记 + **新建 PCB 文档**（`dmt_Pcb.createPcb`） |
| `pcb_art/eda_idempotency.py` | 清理前后双回读、残留即失败、写后计数校验、幂等指纹 |
| `pcb_art/manufacturing.py` | 距离变换量线宽/间隙、**窄于 5mil 的面积占比**、铜到板边距离 |
| `pcb_art/gerber_audit.py` | 逐层解析 Gerber：区域数、bbox、板框包含、金铜/开窗配对 |
| `pcb_art/gates.py` | Gate A–D 判定（PASS/FAIL/UNKNOWN/WAIVED）+ 报告落盘 |

### 命令一览（V1.1 流程）

```powershell
python -m pcb_art eda target -p project_002          # 看当前板是否就是登记的艺术板
python -m pcb_art eda new-target --yes -p project_002  # 新建专用 PCB 并登记（P0）
python -m pcb_art eda register-target -p project_002  # 登记当前打开的板
python -m pcb_art risks -p project_002               # 出图前：四色风险 + 提示词补强
python -m pcb_art to-eda --yes --verify-idempotency -p project_002 --gerber-out <zip>
python -m pcb_art audit-gerber -p project_002        # Gate C
python -m pcb_art measure -p project_002             # Gate D 数据
python -m pcb_art gates -p project_002               # 汇总 A–D + 出报告
```

`to-eda` 现在**默认拒绝**写到非登记板；`--yes` 不能绕过身份检查，
`--force-into-nonempty` 只放宽"空板"这一条。



### 已有的、仍然有效的（不要动）

| 文件 | 状态 |
|---|---|
| `pcb_art/pipeline.py` | 核心：4 色 → 3 层、开闭运算、明度网点 |
| `pcb_art/thicken.py` | 自适应加粗（距离变换） |
| `bench/evaluate.py` + `bench/strategies/` | 加粗方案横向评测 |
| `projects/project_002/layers/*.svg` | 三层的成品 SVG |
| `scripts/batch_stress.py` | 随机抽 10 张图的压力测试 |
| `scripts/style_test.py` | 批量风格测试 |

### 关于 `eda_adapter.py`（之前写"作废"是错的，这里更正）

它**没有删，也不该删**。2462 行里真正依赖坏通道的只有执行部分：

| 部分 | 状态 |
|---|---|
| `build_plan` / `dry_run` / `preflight` / 几何计算（bbox、面积、分类） | **纯计算，与传输无关，仍然可用**——241 个任务的计划就是它产出的 |
| `health()` | **已改成 bridge 优先**，`pcb-art doctor` 现在能正确报告就绪 |
| `execute` / `readback` / `verify`（`cli.py` 的 `eda build` / `eda verify`） | 依赖 `easyeda-agent` CLI，**不可用**；实际落板改用 `scripts/svg_to_eda.py` |

`EDAAdapter.prefer_bridge`（类属性）控制探活走哪条路；测试里的 `StubAdapter`
把它设成 `False` 以固定 CLI 行为。**458 个测试通过，1 跳过。**

### 真正删掉的东西

- `tmp/` 下 150+ MB 临时产物（pipeline_smoke*、style_*、thick_ai、tonal_* 等）
- `tmp/connector/*.eext`（连接器已作废，且可重新下载）
- 保留了归档 `tmp/_archive_20261203/`（5 MB：stress10 结果、明度对比、极限还原样本）

## 六、下一步（按优先级）

1. ~~看效果~~ ✅ 已看过：几何正确、方向正确、材质观感见
   `projects/project_002/previews/materials.png`。参考实拍/预览：
   `tmp/eda_view/window_final.png`（EasyEDA 里）、`board_final_zoom.png`（放大）。
2. ~~补 DRC~~ ✅ 跑过了，结论是 **11 条 `Board Outline to Fill Region`**
   （最小间距 0mm，要求 ≥0.3mm），另有"DRC 是假绿灯"的完整证据（第三节 ⑦）。
3. ~~阻焊开窗~~ ✅ 已验证：层 5 画填充 → GTS 里出现对应 `G36/G37` 区域，
   且与铜层**逐点一致**（`python scripts/verify_mask_alignment.py`，会自己画
   一对测试矩形→导出→比对坐标→删掉测试件）。
   已固化进 `to-eda`：金色自动同时落层 1 和层 5。
4. ~~固化成一条命令~~ ✅ `python -m pcb_art to-eda --yes -p project_002`
   （`--dry-run` 只解析；`--gerber-out` 存 Gerber；`--copper-inset` 见下）。
5. ~~预览和原画差太多~~ ✅ 已定位并修好：元凶是 `pipeline.tonal_screen`
   （见第三节 ⑩），已设 false 并整板重建。一致率 84.8% → 95.9%。
6. ~~专用 PCB 文档 / 非空板拒绝 / 清理回读 / Gerber 数值审计~~ ✅ V1.1 的四个
   P0 全部落地（`eda new-target`、`eda_preflight`、`eda_idempotency`、
   `gerber_audit`），Gate A/B/C 通过，Gate D 只卡在板边间距。

**接下来真正的活：**

7. **选边界策略**（唯一挡住 Gate D 的东西）。在 `config.yaml` 把
   `board.edge_strategy` 改成下列之一，然后重跑 `pcb-art gates`：
   - `leave_margin`：改设计，铜让开板边 0.3mm（需重新出层，会掉细节）
   - `non_copper_bleed`：只让背景/装饰出血，铜不越界（需改 golden/purple 的生成逻辑）
   - `manufacturing_waiver` + `waiver_note`：确实要满幅出血，且已和板厂书面确认
   - **不要**用 `--copper-inset 0.3` 一把梭：实测把 335 个紫色多边形削到 105。
8. **补一轮加粗**：0.862% 的紫层面积窄于 5mil（发丝尖/细线末端/小点）。
   虽然已过 1% 阈值，但更稳的做法是挑一个 `bench/strategies/` 策略重跑。
   注意：`min_line_mm` 0.35 已接近"不伤图"的上限，再往上会粘连。
9. **板子颜色**：EasyEDA 属性里"板子颜色"要设成 **紫色**，"焊盘喷镀"金色
   ——这两个是板厂选项，不影响 Gerber，但影响预览和下单填写。
10. 真正下单前：把 `reports/final_acceptance.md` 作为附件送板厂确认
    0.05mm 级特征能否接受。
11. **灰度层次**（可选）：现在白层是纯实心，裙子的浅阴影没了。如果确实想要
    "白里透灰"的层次，正确做法是重写 `_silk_tonal`——只对**大面积浅色块**
    （裙子、背景留白）打网点，**不要碰脸和手**，且实心范围要放到 ~60% 以上。
    不要直接把 `tonal_screen` 开回来。
12. **尚未实现**：V1.1 §9.4 的"开窗处无铜**面积**"目前用 bbox 包含关系近似
    （`gold_mask_within_copper`），换成逐像素/多边形求交集更严谨；
    §5.4 的纹理区域限制（保护 Mask）也还没做，所以 `tonal_screen` 只能整体关闭。



## 七、环境事实

- Python：`D:\vscode\PCBpaint\.venv`（3.11.4），numpy / opencv / shapely / svgwrite / scikit-image
- 测试：`.venv\Scripts\python.exe -m pytest -q` → **458 passed, 1 skipped**
- ComfyUI：`http://127.0.0.1:8188`，Qwen-Image-2.1，RTX 3080 10GB
- EasyEDA Pro **V4.1.93**，`E:\lceda-pro\lceda-pro.exe`，当前 PID 32384
  （PID 每次重启都会变，用 `Get-Process -Name lceda-pro | Where-Object MainWindowTitle` 认）
- EasyEDA 层号（实测）：1=顶层铜 2=底层铜 3=顶层丝印 4=底层丝印
  **5=顶层阻焊开窗** 6=底层阻焊开窗 11=板框
- 当前打开的工程：`测试‘`（注意是**左单引号 U+2018**，不是 ASCII 撇号），
  PCB uuid `bddccb8520c9b402`，2D 标签 doctype=3，3D 预览标签 doctype=15
- `easyeda` CLI v1.22.0（`C:\Users\24628\.local\bin\easyeda.exe`）——**只用于查离线 API 索引**
  （`easyeda api show pcb_Document`），它的执行通道不可用
- API 参考（比 CLI 快，直接读文件）：
  `C:\Users\24628\.dsh\skills\easyeda-api\references\_quick-reference.md`
  和 `references/classes/*.md`
- bridge：`C:\Users\24628\.dsh\skills\easyeda-api\scripts\bridge-server.mjs`，端口 49620
- 启动 bridge：
  ```powershell
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = "C:\Program Files\nodejs\node.exe"
  $psi.Arguments = "scripts\bridge-server.mjs"
  $psi.WorkingDirectory = "C:\Users\24628\.dsh\skills\easyeda-api"
  $psi.UseShellExecute = $true; $psi.WindowStyle = "Hidden"
  [System.Diagnostics.Process]::Start($psi)
  ```

## 八、工作方式（用户偏好）

- **回答用简体中文**，推理也用中文；代码/路径/变量名保留原文
- 用户会直接说"跑"——意思是执行，不要反问确认
- **不要抢前台焦点**：用户会切到别的窗口（游戏/浏览器）。截图前先确认 EasyEDA
  是不是真的在前台，否则会抓到别人的画面（已经发生过两次）
- **失败要如实说并留证据**，不要用"已完成"掩盖
- **同一路径连续三次失败就换方法**，不要原样重试
- 用户对我"思维链退化、原地打转"有明确不满。诊断问题时**先做对照实验定位变量**，
  不要连续试参数

## 九、已知的坑（非技术）

- 用 `repr()` 生成 JS 字面量会产出单引号 `'L'`，JSON/JS 都不认 → 整批静默返回
  undefined。**必须用 `json.dumps()`**
- 用 `SendKeys` 往文件对话框粘路径会**吞掉反斜杠**（`D:vscode…`）→ 改用剪贴板粘贴
- PowerShell 默认 DPI-unaware，模拟点击前必须 `SetProcessDPIAware()`，
  且坐标要从"已知原点的裁剪截图"反推
- 下载 GitHub 资产时若报 `CRYPT_E_REVOCATION_OFFLINE`，用 `curl --ssl-no-revoke`
