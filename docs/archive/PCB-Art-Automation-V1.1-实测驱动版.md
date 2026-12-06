# PCB Art Automation V1.1 — 实测驱动版

> **文档版本：** V1.1  
> **基准日期：** 2026-12-03  
> **适用环境：** Windows、DSH、ComfyUI + Qwen Image 2.1、嘉立创 EDA Pro 4.1.93 及经验证兼容版本  
> **文档性质：** 工程实施规范 / 操作流程 / 验收标准  
> **升级依据：** 《基础方案 V1.0》实测评审（2026-12-03）及 `project_002` 实测反馈

---

## 0. 版本结论与适用边界

V1.1 以实际运行结果修订 V1.0，不再沿用已被实测推翻的 EDA 通道假设。

本轮评审报告给出的实测基线：

- `project_002` 已完成三层图形与阻焊开窗落板，并导出 Gerber。
- 自动化测试报告为 **458 项通过**。
- 当前可用 EDA 调用链为 EasyEDA 自带 **Run API Gateway 扩展 + bridge**。
- 已验证 `pcb_PrimitiveFill.create` 可将填充图形写入顶层铜层（层 1）和顶层阻焊开窗层（层 5）。
- 已验证金色区域必须由铜与阻焊开窗共同形成，不能只依赖阻焊开窗。

以上为本轮实测报告中的结果，并非本文作者重新执行测试后的独立结论。每个新项目仍须执行本文规定的数值验收。

### 0.1 V1.1 的核心原则

**调用成功不是验收成功。** 每次写板、清理、保存和 Gerber 导出，都必须有对应的数值回读或文件内容校验。

V1.1 将安全约束绑定到项目自有的 `EdaBridge`、审批闸门、幂等操作和审计日志，而不是绑定到某一种 API 传输协议。传输层可以替换，但不得绕开项目自己的封装和验证。

### 0.2 当前能力边界

| 能力 | V1.1 状态 | 说明 |
|---|---|---|
| DSH 对话与流程调度 | 已有链路 | 沿用现有 DSH 部署 |
| ComfyUI / Qwen Image 2.1 | 已有链路 | 沿用已打通的本地服务 |
| 图像量化与图层素材生成 | 已实现（按评审报告） | 458 项测试通过；新版本仍需回归测试 |
| EasyEDA Pro EDA 通道 | 已验证新通道 | Run API Gateway + bridge；旧 MCP 通道当前不可用 |
| 顶层铜填充 | 已实测 | `pcb_PrimitiveFill.create`，层 1 |
| 顶层阻焊开窗填充 | 已实测 | `pcb_PrimitiveFill.create`，层 5 |
| 顶层丝印 / 其他层 | 以当前项目脚本和实际 API 验证为准 | 不从旧方案推断未测试能力 |
| Gerber 导出 | 已有实测 | 导出成功不代表坐标、层内容和板框正确 |
| 独立 PCB 文档创建与隔离 | **P0 未完成** | 当前最大安全缺口；默认必须阻止对未确认目标板写入 |
| 生产级可制造性验收 | 正在补强 | 不得只依赖 EDA DRC |

---

# 1. 项目目标和工作流

## 1.1 目标

构建从参考图到可核验 PCB 制造数据的自动化流程：

1. 用户将参考图片和设计要求提交给 DSH。
2. Agent 分析主体、构图、文字、色彩与 PCB 表现约束。
3. Agent 生成提示词，调用本地 ComfyUI + Qwen Image 2.1。
4. 用户通过对话迭代预览，确认最终视觉稿。
5. Python 图像流水线生成对齐的 PNG、SVG 图层和 Layer Manifest。
6. 用户确认图层结果。
7. EDA Builder 检查目标工程和专用 PCB 文档。
8. `EdaBridge` 经 Run API Gateway 执行受控的批量写板操作。
9. 逐层回读几何并核对数量、BBox、板框关系。
10. 导出 Gerber，检查层区域数量、坐标范围、铜/阻焊关系和可制造性指标。
11. 保存验证报告与全部中间产物。

## 1.2 不变的用户确认闸门

必须保留两个独立的人工确认点：

- **视觉稿确认：** 用户确认预览图片后，才允许生成正式图层。
- **图层确认：** 用户确认 PNG/SVG 和 Layer Manifest 后，才允许进入 EDA 写入。

如果配置、提示词、图片、图层参数、板尺寸、坐标变换或 EDA 目标文档发生变化，相应的审批记录必须失效并重新审批。

审批记录应绑定具体产物 SHA256，不得只记录一个布尔值。

## 1.3 系统架构

```text
用户
 │
 ▼
DSH 对话 Agent / PCB Art Director
 ├── 图片分析与提示词管理
 ├── ComfyUI API 调用与预览迭代
 ├── 两阶段用户审批
 │
 ▼
PCB Art Pipeline（Python）
 ├── 色彩量化与 Mask
 ├── 细节保护、形态学处理与纹理
 ├── PNG / SVG 输出
 ├── Layer Manifest
 └── 图像与几何数值校验
 │
 ▼
PCB EDA Builder
 ├── 目标工程与 PCB 身份校验
 ├── 空板/专用艺术板安全闸门
 ├── Dry-run 与批次计划
 ├── 幂等清理与清理结果回读
 └── EdaBridge（唯一写入入口）
       │
       ▼
EasyEDA Run API Gateway 扩展
       │ HTTP POST /execute
       ▼
嘉立创 EDA Pro
       │
       ├── PCB 对象回读
       ├── 保存与重新加载
       └── Gerber 导出与数值审计
```

---

# 2. 技术架构与 EDA 通道

## 2.1 当前实际 EDA 通道

V1.1 使用：

**EasyEDA 自带 `Run API Gateway` 扩展 + 项目自有 bridge（`EdaBridge`）**。

评审记录的 HTTP 入口：

```text
POST http://127.0.0.1:49620/execute
```

端口发现范围：

```text
49620–49629
```

实际运行前必须发现并确认本机正在监听的 Gateway 端口，不应将 `49620` 永久硬编码为唯一端口。

### 2.1.1 旧 MCP 通道状态

评审报告指出：在 EasyEDA Pro 4.1.93 上，原 `easyeda-agent MCP` 通道握手后立即 EOF，当前不可用。因此：

- 不得再将 `easyeda-agent MCP` 标记为当前生产写板通道。
- 可以保留其文档和代码作为独立参考或未来兼容选项。
- 只有在目标版本重新完成连接、读写、保存和回读测试后，才可重新启用。

## 2.2 EdaBridge：唯一写板入口

所有 PCB 写操作必须经过项目自己的 `EdaBridge`。其他模块不得直接向 Gateway 发送写板请求。

`EdaBridge` 至少负责：

- 连接检测和端口发现。
- 目标窗口、工程 UUID、PCB 文档 ID 校验。
- 请求参数 Schema 校验。
- 操作白名单和图层白名单。
- 坐标、单位、板尺寸和几何合法性检查。
- Dry-run 和批次计划生成。
- 幂等清理、清理结果核验。
- 写入批次日志和对象 ID 记录。
- 写入后回读与数量/BBox 比对。
- 保存、重新加载和 Gerber 验收。

### 2.2.1 安全约束

不再简单规定“禁止任何 JavaScript 执行”，而改为：

> 禁止绕过项目自有的类型化封装 `EdaBridge`、安全闸门、操作白名单和审计日志。无论底层传输采用哪种 API，每次写板都必须有 dry-run、批次记录、清理校验和回读验证。

Gateway 的底层请求格式和各 API 的精确参数应以本机扩展实际接口为准。本文不臆造 Gateway 请求体字段。

## 2.3 请求审计结构

每次任务建议生成唯一 `task_id`，并保存如下逻辑记录：

```json
{
  "task_id": "唯一任务标识",
  "project_id": "目标工程 UUID",
  "document_id": "目标 PCB 文档 ID",
  "action": "项目内白名单动作名",
  "layer_id": 1,
  "dry_run": true,
  "input_sha256": "输入文件 SHA256",
  "payload_sha256": "归一化请求 SHA256",
  "expected_count": 0,
  "actual_count": null,
  "status": "planned"
}
```

这是项目审计记录建议结构，不是 Gateway 的原生请求 Schema。

---

# 3. PCB 文档隔离与写板安全（P0）

## 3.1 当前最大安全缺口

评审实测指出，`project_002` 所在工程当时只有一个 PCB 文档（PCB1），`to-eda` 直接在该文档上绘制。该板恰好为空板（0 器件、0 走线、0 焊盘、0 过孔），因此没有破坏既有设计；但流程尚未保证目标 PCB 是专用艺术板。

同时，当前 `clear_all` 的清理范围可能涉及：

- 填充：层 1、3、5。
- 折线：层 1、3、5、11。

因此，若当前打开真实业务 PCB，盲目执行 `to-eda --yes` 可能删除其铜填充、丝印/其他折线或板框相关对象。`--yes` 不能绕过目标文档安全检查。

## 3.2 默认策略

**正常模式只允许写入明确指定的专用 PCB Art 文档。**

必须保存并校验：

- 工程 UUID。
- PCB 文档 ID。
- PCB 文档名称。
- 当前窗口 / 编辑器上下文（如果 API 提供）。
- 专用艺术板标记或项目登记信息。
- 板尺寸和板框范围。

不得只依赖“当前打开的 PCB”来识别目标。

## 3.3 新建独立 PCB 文档：P0

在生产流程中，应优先在现有工程中创建独立 PCB 文档，并登记为本项目的专用艺术板。

文档创建能力、具体 API 调用和创建后的读回字段必须在当前 Gateway 版本实测确认。V1.1 不假设存在某个尚未验证的 `pcb.document.create` 动作。

### 过渡策略

在独立 PCB 文档创建与登记功能尚未完成前：

- 默认拒绝写入未登记的 PCB 文档。
- 仅可在专门的测试工程中验证写入流程。
- 如确需在现有空白 PCB 上做临时测试，必须使用独立的显式开关（例如 `--allow-existing-empty-board`），并要求二次确认目标工程和文档身份。
- 该临时开关不得成为生产默认值。

## 3.4 非空板强制拒绝

写入前必须读取至少以下对象数量：

| 对象 | 安全检查 |
|---|---|
| 器件 | 数量 |
| 走线 | 数量 |
| 焊盘 | 数量 |
| 过孔 | 数量 |
| 填充 | 按层统计 |
| 折线 | 按层统计 |
| 板框 | 存在性、数量与坐标范围 |

如果 PCB 有任何业务对象，默认拒绝写入。

只有用户显式传入 `--force-into-nonempty`，并完成额外的二次确认后，才能进入例外流程。该参数不得被 `--yes` 隐式代替。

建议例外流程还必须要求：

1. 保存原始 PCB 备份或版本快照。
2. 展示将被清理的对象类型与层。
3. 展示清理前后对象数量预期。
4. 记录用户确认和目标文档 ID。

如果当前接口无法可靠识别或备份目标对象，应拒绝强制写入。

## 3.5 清理范围的明确化

`clear_all` 不得作为语义模糊的通用清理命令。

在使用前必须明确：

- 清理哪些对象类型。
- 清理哪些图层。
- 是清除全部对象还是仅清除当前任务创建的对象。
- 是否会影响板框、原有铜填充、走线、丝印或其他工程对象。

优先实现按任务归属或对象 ID 清理。若当前 API 只能按图层全量清理，必须将它视为破坏性操作，并仅允许在专用、已登记的艺术 PCB 上使用。

---

# 4. 图像与制造层语义

## 4.1 四色视觉调色板

| 视觉色 | HEX | 视觉意义 |
|---|---|---|
| 白色 | `#F5F3ED` | 白色细节、文字与丝印表现 |
| 红紫色 | `#A34A82` | 主体艺术色块 |
| 黑紫色 | `#292333` | 深色区域与负空间表现 |
| 金色 | `#D9A43B` | 裸铜视觉表现 |

视觉颜色不是 PCB 制造层本身。每种颜色必须由 Layer Manifest 映射到一种或多种实际制造几何。

## 4.2 金色区域的制造语义

金色裸铜区域必须满足：

\[
Gold = Copper \cap SolderMaskOpening
\]

含义：

- 铜层提供真实导电铜几何。
- 阻焊层开窗决定铜面暴露区域。
- 只有阻焊开窗而没有下方铜，不会产生裸铜。

硬校验：**开窗区域内没有对应铜的像素/几何数量必须为 0。**

评审报告记录：`project_002` 的 GTS 中 77 个 `G36` 区域与 GTL 顶层铜逐点一致。这是当前样例的基准结果；其他项目必须重新计算，不能将 77 作为固定期望数量。

## 4.3 已验证的填充图层

评审报告记录 `pcb_PrimitiveFill.create` 可创建：

- 层 1：顶层铜填充。
- 层 5：顶层阻焊开窗填充。

导出的 Gerber 中出现 `G36/G37` 区域。

其他图层的 API 能力和层编号必须从当前运行环境与项目实现中核实，不得照抄未经验证的旧假设。

## 4.4 几何闭合要求

已观察到：未闭合的 `L` 路径可能导致 fill 创建失败，而 `createPolygon` 操作可能正常返回对象。

因此：

- 所有用于填充的轮廓必须在送入 EDA 前验证闭合。
- SVG Path 必须检查闭合子路径；只依赖开放 `stroke` 不够。
- 对闭合状态、孔洞规则、自相交和重复顶点进行预检。
- 生成 EDA 填充几何前，将闭合轮廓转换为明确的 Polygon / MultiPolygon 数据。
- EDA 返回对象不代表填充已正确生成，必须回读几何并核验。

---

# 5. 图像处理与分层流水线

## 5.1 分辨率与 DPI

V1.1 默认分层栅格 DPI 调整为 **542 DPI**，取代 V1.0 的 300 DPI。

原因：评审报告指出 54 mm 宽的板在 300 DPI 下约为 638 px，发丝高光、眼白等 5–8 px 细节容易在抗锯齿和量化中破碎。

建议配置：

```yaml
image:
  dpi: 542
  preserve_original: true
  keep_shared_canvas: true
  preview_max_pixels: 1000000
  final_max_pixels: 3000000
```

说明：`final_max_pixels` 是工程配置建议，需结合显存、内存、ComfyUI 工作流和输出尺寸测试确定；不是评审报告给出的实测上限。最终像素宽高应按实际板尺寸和 DPI 计算并记录，不应固定写死某一组像素数。

## 5.2 分层总体流程

```text
最终批准图片
   │
   ▼
统一尺寸与坐标变换
   │
   ▼
Lab 色彩量化
   │
   ▼
四色 Mask
   │
   ├── 白色区域：细节保护后输出丝印候选
   ├── 紫色区域：生成顶层艺术/铜几何候选
   ├── 金色区域：生成铜与阻焊开窗的配对几何
   └── 深紫色区域：作为负空间/排除区域
   │
   ▼
分层独立形态学处理
   │
   ▼
纹理处理（仅允许区域）
   │
   ▼
轮廓提取与闭合验证
   │
   ▼
PNG + SVG + Manifest
   │
   ▼
覆盖率、碎片、最小特征和对齐数值验收
```

## 5.3 各层独立处理

不同层必须使用独立形态学参数，不允许对所有图层套用同一组 opening / closing 参数。

建议逻辑分组：

- Silkscreen：优先保留文字、五官和细线。
- Copper：优先保证闭合、最小线宽、最小间隙和连通区域质量。
- Solder Mask Opening：与铜层严格配准，检查开窗内有铜。
- Negative：作为布尔排除依据，不应无条件转成独立制造层。

具体 kernel size、阈值和最小面积应作为配置项，并通过测试图和制造数据校准，不在本文中臆造固定值。

## 5.4 网点与排线的区域限制

评审报告指出，旧 `pipeline.tonal_screen` 在白色区域中按明度分三档：最亮部分保留实心，中间部分网点化，较暗部分以 45° 排线挖空。结果使白层覆盖率从 29.5% 降到 17.4%，脸、手和眼睛等关键细节受损。

因此 V1.1 规定：

1. 网点/排线仅允许作用于明确标记的大面积浅色区域，例如裙子、背景留白或大块装饰面。
2. 禁止作用于五官、眼睛、嘴、手指、小面积高光和细线。
3. 人物主体关键区域必须有保护 Mask。
4. 纹理处理应以原图区域掩膜为边界，不得跨色块扩散。
5. 受纹理影响区域的实心保留比例不得低于 **60%**；比例的分母、统计区域和纹理前基准 Mask 必须写入报告。
6. 纹理开关关闭/开启时都要输出覆盖率、碎片数和窄特征面积占比对比。

评审样例中，窄于 5 mil 的面积占比从关闭纹理时的 0.15% 增至开启时的 0.70%，说明纹理也会改变可制造性，不只是视觉效果。

## 5.5 坐标系统一

所有 PNG、SVG、Layer Manifest、EDA 几何和 Gerber 对照必须共享明确的坐标变换。

每个项目需记录：

- 栅格宽高（px）。
- 板尺寸（mm）。
- DPI。
- 原点定义。
- X/Y 轴方向。
- 旋转/镜像状态。
- 栅格到毫米的比例。
- SVG viewBox 和单位。
- EDA 坐标变换矩阵或等价参数。

不得让板框和艺术图使用未经统一验证的不同坐标解释。

评审中出现过：板框 `['R',0,0,54,86]` 在 Gerber 中对应 `Y=-86..0`，而艺术图通过绝对坐标 `L` 落在 `Y=0..84`，导致板框和艺术图相差 86 mm、整幅图在板框外。后续必须由逐层 Gerber 坐标闸门拦截此类错误。

---

# 6. 板框、出血与安全间距

## 6.1 板边到铜的间距

评审报告按 JLCPCB 两层板能力给出的要求为：**板框到铜至少 0.3 mm**。

每个项目必须对照当前实际下单工艺和板厂规则确认该数值；如使用不同工艺或板厂要求，应保存对应规则来源和版本。

## 6.2 满幅艺术图的冲突

满幅出血艺术图可能自然延伸到板边，与铜到板框安全间距冲突。

评审报告记录：直接使用 `--copper-inset 0.3` 进行整体缩边不可行，样例中 335 个紫色多边形被缩减到 105 个，因为大量细节宽度小于 0.6 mm。

因此不得把统一缩边当作默认解决方案。

## 6.3 每个项目必须选择一种边界策略

- **留安全边：** 艺术铜区域在板框内缩，保证规定的边距；设计阶段必须检查缩边造成的细节丢失。
- **非铜出血：** 背景或装饰延伸到板边，但不让铜几何越过安全边界。
- **制造豁免：** 如果设计确实要求铜延伸到边缘，必须事先与板厂确认，并保存书面豁免或订单工艺确认。

没有明确策略时，不允许通过可制造性闸门。

---

# 7. 几何与可制造性测量

## 7.1 不得只依赖 DRC

评审中的对照实验：两个 5 × 5 mm 的 netless 铜填充之间相距 0.02 mm，DRC 仍返回空数组；但评审采用的 JLCPCB 规则为间距至少 0.127 mm。

因此：

- DRC 作为辅助检查。
- 独立几何测量作为艺术填充的强制检查。
- DRC 0 违规不得被描述为“制造检查通过”。

## 7.2 独立测量要求

沿用评审报告中已实现的 `scripts/measure_features.py` 思路：

- 使用距离变换。
- 提取局部中轴/骨架。
- 测量局部最小线宽。
- 测量相邻区域最小间隙。
- 统计窄于 5 mil 的面积占比。
- 按图层分别输出测量结果。

5 mil 换算为 0.127 mm。实现中应统一使用毫米或 mil，避免混合单位计算。

### 7.2.1 面积占比定义

建议统一定义：

```text
narrow_area_ratio = area(pixels_or_geometry_with_local_width < 5 mil)
                    / area(all_relevant_artwork_geometry)
                    × 100%
```

每个测量报告必须同时写入：

- 分子面积。
- 分母面积。
- 百分比。
- 测量图层。
- 测量单位。
- 像素/几何到 mm 的换算参数。
- 使用的算法版本。

不得仅输出一个百分比而不说明分母。

## 7.3 最小特征验收

V1.1 项目目标：窄于 5 mil 的面积占比 **小于 1%**。

这是本项目的工程闸门，不应被误解为对所有板厂、材料、铜厚和工艺均适用的通用制造保证。实际订单仍应以板厂规则为准。

## 7.4 其他必须测量的几何指标

- 最小线宽。
- 最小间隙。
- 最小孤立岛面积。
- 连通区域数量。
- 孔洞数量。
- 自相交路径数量。
- 超出板框的面积。
- 铜与阻焊开窗的配准偏差。
- 板边到铜最小距离。

指标若无法可靠计算，状态必须标为 `unknown`，不得默认通过。

---

# 8. EDA 写板流水线

## 8.1 写板前 Preflight

写板前必须完成以下步骤：

1. 检查 Run API Gateway 是否在线。
2. 发现端口并确认服务版本/能力。
3. 读取当前工程 UUID。
4. 读取明确指定的 PCB 文档 ID。
5. 核验该文档是否登记为当前项目的专用艺术板。
6. 读取器件、走线、焊盘、过孔数量。
7. 读取各目标层填充和折线数量。
8. 读取板框、尺寸和坐标范围。
9. 核对最终图层文件 SHA256。
10. 检查路径闭合与几何合法性。
11. 生成预期对象数量、每层 BBox 和批次计划。
12. 执行 Dry-run 并展示计划。
13. 用户确认后才能写入。

## 8.2 幂等性要求

所有写板命令必须满足：

**同一输入、同一目标文档、同一版本重复执行，最终结果一致，不得叠画。**

至少实现以下步骤：

1. 读取现有目标对象数量和标识。
2. 按受控规则清理旧任务对象。
3. 回读清理结果。
4. 清理数量必须符合预期，否则终止。
5. 执行新批次写入。
6. 回读实际对象数量和 BBox。
7. 将实际结果与期望值比较。
8. 写入任务完成标记和审计记录。

### 8.2.1 `clear_all` 静默失败防护

评审报告记录 `clear_all` 曾返回 `{fills: 0}`，但实际上没有删除任何对象，导致重画叠加三套图形，后续 Gerber 区域数从 77 增加到 154 才暴露。

因此：

- 不能仅凭函数返回值判断清理成功。
- 清理前后必须回读对象数量。
- 若期望删除 N 个对象，清理后实际数量必须符合清理计划。
- 返回数量与实际回读不一致时，立即失败。
- 不得吞掉异常或将清理失败降级成警告。
- 清理失败时禁止继续绘制。

## 8.3 批次写入

按图层或对象类别分批执行，记录：

- `task_id`。
- `batch_id`。
- 目标 PCB 文档 ID。
- 目标层 ID。
- 预期对象数。
- 实际返回对象数。
- 回读对象数。
- 每个对象 ID（若 API 可返回）。
- 请求与响应摘要。
- 执行时间和异常。

发生超时或连接中断时，必须先回读当前板状态，不得盲目重试。

## 8.4 保存、Reload 与回读

写板完成后：

1. 保存 PCB。
2. 重新加载或重新打开目标文档。
3. 再次读取对象列表。
4. 比较每层对象数量。
5. 比较每层 BBox。
6. 检查对象是否仍位于正确层。
7. 检查板框与图形位置。
8. 导出 Gerber。

保存成功、重新加载成功都只是中间步骤，不代表最终验收通过。

---

# 9. Gerber 数值验收

## 9.1 逐层验收

Gerber 导出后，必须对每个实际使用的制造层单独分析。不得只检查 ZIP 文件是否存在或文件大小是否大于零。

每层至少检查：

- 文件是否存在且可解析。
- Gerber 层类型是否正确。
- 区域数量。
- `G36/G37` 区域数量（适用时）。
- 源 SVG/几何子路径数量。
- Gerber 坐标最小值和最大值。
- BBox 是否在预期板框内。
- 与目标层的几何重叠关系。

## 9.2 坐标范围

对每层 Gerber，读取：

```text
Xmin, Xmax, Ymin, Ymax
```

并与板框实际 Gerber 坐标范围比较。

强制条件：**每一层的图形坐标范围必须落在板框范围内**，允许的数值容差必须由当前 Gerber 格式精度和坐标单位配置明确给出，不得临时忽略异常。

如艺术图设计本身需要非铜出血，出血部分也必须按对应层的允许范围检查，不能把铜层出框解释为正常出血。

## 9.3 区域数量一致性

每层 Gerber 区域数量应与对应源几何子路径数量一致，或有可解释的拓扑变化记录。

例如：

- 布尔合并可能减少区域数。
- 孔洞可能改变区域拓扑。
- 几何拆分可能增加区域数。

因此不能机械要求所有情况下“文件计数必须相等”；必须由 Pipeline 生成预期拓扑统计，EDA 写入和 Gerber 解析后再按同一统计定义比较。无解释的数量翻倍、减半或突然归零必须失败。

## 9.4 金铜/阻焊对应关系

金色区域至少执行：

- 由源金色 Mask 生成预期铜几何。
- 由源金色 Mask 生成预期开窗几何。
- 对 Gerber 解析结果做统一坐标变换。
- 验证开窗区域均有对应铜。
- 计算铜与开窗交集和差集。
- 报告不匹配面积和最大偏移。

评审报告中的“开窗处无铜 0 px”应在后续项目中继续作为硬校验目标。

---

# 10. 数值化验收闸门

任何阶段未达到条件，不得自动进入下一阶段。禁止用“API 返回成功”“文件已生成”“DRC 无违规”替代数值结果。

## 10.1 Gate A：分层产出

| 指标 | 通过条件 |
|---|---|
| 图层覆盖率偏差 | 每层相对理想四色基准 Mask 的偏差小于 3 个百分点（3 pp） |
| 碎片数量 | 与处理前基线对比下降；若增加必须有规则解释并经审批 |
| 关键细节保护 | 五官、眼睛、手部、小面积高光不得被纹理逻辑误处理 |
| 实心保留比例 | 纹理适用区域不低于 60% |
| PNG 对齐 | 所有图层画布、原点和变换一致 |
| SVG 几何 | 填充子路径闭合，无未处理自相交或非法几何 |

覆盖率偏差定义必须固定为：

```text
coverage_deviation_pp = abs(actual_coverage_percent - reference_coverage_percent)
```

参考基准应由最终批准图片量化得到，并记录算法版本。

## 10.2 Gate B：EDA 写板

| 指标 | 通过条件 |
|---|---|
| 目标身份 | 工程 UUID 和 PCB 文档 ID 与审批记录一致 |
| 文档安全 | 专用艺术板已登记；非空板默认拒绝 |
| 清理 | 清理前后数量符合计划；清理失败立即终止 |
| 对象数量 | 每层回读数量与预期数量一致，或存在经批准的拓扑映射说明 |
| BBox | 每层图形 BBox 均在板框范围内 |
| 图层归属 | 实际对象层 ID 与任务目标一致 |
| 幂等性 | 同任务重复执行不产生叠画、重复区域或对象数量累积 |

## 10.3 Gate C：Gerber

| 指标 | 通过条件 |
|---|---|
| 导出文件 | 每个预期制造层均有可解析 Gerber |
| 区域数 | 与源子路径/拓扑预期一致，异常必须有解释 |
| 坐标范围 | 每层 Gerber 的图形坐标在预期板框范围内 |
| 铜/开窗关系 | 开窗处无铜面积为 0，或符合项目明确批准的例外规则 |
| 重复区域 | 不得出现因重复写入造成的区域数翻倍 |

## 10.4 Gate D：可制造性

| 指标 | 通过条件 |
|---|---|
| 窄于 5 mil 的面积占比 | 小于 1% |
| 铜到板边距离 | 至少 0.3 mm，或具有书面制造豁免 |
| 最小线宽/间隙 | 满足当前板厂和工艺规则 |
| 孔洞/孤岛 | 数值在批准阈值内，无未解释孤立碎片 |
| DRC | 作为补充检查；不得替代独立几何测量 |

## 10.5 Gate 的结果状态

每一项结果必须为以下之一：

- `PASS`：实际测量值达到阈值。
- `FAIL`：实际测量值不达标。
- `UNKNOWN`：无法测量或证据不足。
- `WAIVED`：存在明确责任人、理由和书面豁免。

`UNKNOWN` 不得自动转换为 `PASS`。`WAIVED` 必须保留审计记录，不能伪装为通过。

---

# 11. Layer Manifest 与项目数据

## 11.1 Manifest 要求

每次正式分层必须生成 `layer_manifest.json`，至少记录：

- 项目 ID / 任务 ID。
- 最终批准图片路径与 SHA256。
- 图像画布尺寸。
- 板尺寸。
- DPI。
- 坐标原点和轴向。
- 完整坐标变换。
- 调色板。
- 每层文件路径、SHA256、视觉语义、实际 EDA 图层 ID。
- 每层覆盖率、碎片数、几何数量、BBox。
- 铜/阻焊开窗对应关系。
- 最小特征和制造测量结果。
- 算法版本和参数。

示例结构：

```json
{
  "schema_version": "1.1",
  "project_id": "project_002",
  "task_id": "task-unique-id",
  "board": {
    "width_mm": 54,
    "height_mm": 86
  },
  "raster": {
    "dpi": 542,
    "width_px": 0,
    "height_px": 0,
    "origin": "top_left",
    "x_axis": "right",
    "y_axis": "down"
  },
  "palette": {
    "white": "#F5F3ED",
    "red_purple": "#A34A82",
    "black_purple": "#292333",
    "gold": "#D9A43B"
  },
  "layers": [],
  "eda_target": {
    "project_id": null,
    "document_id": null,
    "dedicated_art_board": false
  },
  "validation": {
    "coverage": "UNKNOWN",
    "geometry": "UNKNOWN",
    "eda_readback": "UNKNOWN",
    "gerber": "UNKNOWN",
    "manufacturing": "UNKNOWN"
  }
}
```

上面是字段结构示例。`width_px`、图层数量、对象 ID、实际层 ID 等必须由程序真实填充。

## 11.2 项目状态机

```text
INIT
  ↓
ANALYZED
  ↓
PROMPT_READY
  ↓
PREVIEW_READY
  ↓ 用户批准（绑定图片 SHA256）
PREVIEW_APPROVED
  ↓
LAYERS_READY
  ↓ 用户批准（绑定 Manifest SHA256）
LAYERS_APPROVED
  ↓
EDA_TARGET_VERIFIED
  ↓
EDA_PREFLIGHT_PASS
  ↓ 用户确认写板
EDA_BUILDING
  ↓
EDA_READBACK_PASS
  ↓
GERBER_PASS
  ↓
MANUFACTURING_PASS / WAIVED
  ↓
DELIVERED
```

以下情况会使后续审批失效：源图变化、最终图变化、层文件变化、Manifest 变化、板尺寸变化、坐标变换变化、目标工程或 PCB 文档变化、EDA 绘制参数变化。

---

# 12. 推荐目录结构

```text
pcb-art-automation/
├── README.md
├── config.yaml
├── pyproject.toml
│
├── skills/
│   ├── pcb-art-director/SKILL.md
│   ├── pcb-art-pipeline/SKILL.md
│   └── pcb-eda-builder/SKILL.md
│
├── workflows/
│   ├── qwen_image_edit_api.json
│   ├── qwen_image_finalize_api.json
│   └── node_mapping.json
│
├── pcb_art/
│   ├── cli.py
│   ├── project.py
│   ├── state.py
│   ├── comfy_client.py
│   ├── image_process.py
│   ├── color_quantize.py
│   ├── mask_processor.py
│   ├── feature_protect.py
│   ├── texture.py
│   ├── vectorizer.py
│   ├── layer_mapper.py
│   ├── manifest.py
│   ├── validators.py
│   ├── measure_features.py
│   ├── eda_bridge.py
│   ├── eda_preflight.py
│   ├── eda_idempotency.py
│   ├── gerber_parser.py
│   └── report.py
│
├── schemas/
│   ├── project.schema.json
│   ├── layer_manifest.schema.json
│   ├── eda_task.schema.json
│   └── eda_bridge.schema.json
│
├── scripts/
│   ├── discover_gateway.ps1
│   ├── measure_features.py
│   ├── audit_gerber.py
│   └── verify_idempotency.py
│
├── projects/
├── logs/
└── tests/
    ├── test_quantization.py
    ├── test_masks.py
    ├── test_feature_protect.py
    ├── test_vectorizer.py
    ├── test_manifest.py
    ├── test_eda_preflight.py
    ├── test_eda_idempotency.py
    ├── test_gerber_coordinates.py
    └── test_manufacturing_metrics.py
```

目录是 V1.1 建议结构。若现有代码仓库已有等价模块，应在原结构中映射，不需要为了目录名称而重复实现功能。

---

# 13. 配置文件建议

```yaml
app:
  name: pcb-art-automation
  version: 1.1.0
  language: zh-CN

workspace:
  root: ./projects
  logs: ./logs

comfyui:
  base_url: http://127.0.0.1:8188
  timeout_seconds: 900
  poll_interval_seconds: 2
  edit_workflow: ./workflows/qwen_image_edit_api.json
  final_workflow: ./workflows/qwen_image_finalize_api.json
  node_mapping: ./workflows/node_mapping.json

image:
  dpi: 542
  preserve_original: true
  shared_canvas: true
  preview_max_pixels: 1000000
  final_max_pixels: 3000000
  max_coverage_deviation_pp: 3.0
  min_texture_solid_retention: 0.60

board:
  width_mm: 54
  height_mm: 86
  copper_edge_clearance_mm: 0.30
  min_feature_mil: 5.0
  max_narrow_area_ratio: 0.01
  edge_strategy: require_explicit_choice

eda:
  transport: easyeda_run_api_gateway
  endpoint_discovery:
    host: 127.0.0.1
    port_min: 49620
    port_max: 49629
    path: /execute
  bridge_module: pcb_art.eda_bridge
  require_target_document_id: true
  require_dedicated_art_board: true
  reject_nonempty_board: true
  allow_force_into_nonempty: false
  dry_run_required: true
  cleanup_readback_required: true
  idempotency_required: true
  save_required: true
  reload_required: true
  readback_required: true
  gerber_audit_required: true
  allow_unwrapped_gateway_write: false

approval:
  require_preview_approval: true
  require_layer_approval: true
  require_eda_preflight: true
  require_write_confirmation: true
```

配置中的 `final_max_pixels` 是初始建议值，应通过本机工作流测试调整。板边距和最小特征也需根据本次实际下单工艺确认。

---

# 14. DSH Skills 职责

## 14.1 `pcb-art-director`

职责：

- 接收用户图片和自然语言要求。
- 分析主体、构图、文字和色彩。
- 生成和管理提示词版本。
- 调用 ComfyUI 生成预览。
- 根据对话迭代。
- 展示预览并收集明确批准。
- 调用 Pipeline。
- 展示图层预览和 Manifest 摘要。
- 收集图层批准。
- 调用 EDA Builder。

限制：不得跳过预览审批或图层审批；不得直接写入 EDA。

## 14.2 `pcb-art-pipeline`

职责：

- 读取批准的最终图片。
- 统一画布、坐标和 DPI。
- 执行 Lab 量化与 Mask 分割。
- 保护五官、手部和细节。
- 只对允许区域使用网点/排线。
- 输出 PNG/SVG。
- 检查闭合、碎片、覆盖率、最小特征。
- 生成 Layer Manifest。

限制：不得调用 EDA Gateway；不得更改批准的源图片；输出变更后需重新审批。

## 14.3 `pcb-eda-builder`

职责：

- 发现 Gateway 并检查连接。
- 验证工程和 PCB 文档身份。
- 检查专用艺术板标记和空板状态。
- 展示清理范围。
- 生成 Dry-run。
- 经用户确认后调用 `EdaBridge`。
- 执行幂等写入和清理验证。
- 保存、Reload、回读。
- 导出并审计 Gerber。
- 生成最终报告。

限制：不得直接绕过 `EdaBridge`；不得默认写入当前 PCB；不得把 DRC 0 违规当作制造通过；不得在清理结果不明时继续写入。

---

# 15. 错误处理与恢复

## 15.1 Gateway 连接失败

- 检查扩展是否启动。
- 在 49620–49629 范围发现实际监听端口。
- 检查 `/execute` 是否可访问。
- 记录版本、端口和错误响应。
- 无法确认服务身份时停止写操作。

## 15.2 EDA 写入超时

不得直接重复提交。先读取目标 PCB：

1. 查询相关层对象数量。
2. 比对目标批次的预期对象数和 BBox。
3. 判断是否已经部分或全部落板。
4. 根据回读结果决定恢复方案。
5. 无法确认时停止并人工检查。

## 15.3 清理失败

- 清理 API 返回值与回读结果必须交叉校验。
- 不一致即失败。
- 禁止继续写入。
- 禁止把清理失败记为普通警告。

## 15.4 Gerber 异常

以下情况直接判定 Gate C 失败：

- Gerber 文件缺失或解析失败。
- 目标层没有预期区域。
- 区域数量异常且无拓扑解释。
- 坐标范围落在板框外。
- 重复执行后区域数明显翻倍。
- 金色开窗处缺铜。

## 15.5 失败后恢复原则

恢复操作必须先读当前状态，不能从上一次“计划执行到哪一步”推断板上真实状态。执行日志是辅助证据，实际 PCB 回读是判断依据。

---

# 16. 测试计划

## 16.1 图像处理测试

- Lab 颜色量化稳定性。
- 四色 Mask 覆盖率偏差。
- 形态学参数按层隔离。
- 五官/眼睛/手部保护。
- 网点和排线只在允许区域。
- 实心保留比例达到 60% 下限。
- 窄于 5 mil 面积占比。
- SVG 闭合、自相交和重复几何检查。
- PNG/SVG 坐标一致性。

## 16.2 EdaBridge 测试

- Gateway 端口发现。
- 错误端口与服务身份检测。
- 请求 Schema 检查。
- 工程 ID / PCB ID 不匹配时拒绝。
- 未登记 PCB 时拒绝。
- 非空 PCB 默认拒绝。
- `--force-into-nonempty` 独立确认。
- 清理成功时数量正确变化。
- 清理失败时停止。
- 同任务重复执行不叠画。
- 中途断线后先回读再恢复。

## 16.3 Gerber 测试

- 正常板框和图形坐标。
- Y 轴翻转错误。
- 86 mm 平移错误。
- 图形超出板框。
- 区域数量翻倍。
- 区域数量缺失。
- 铜与阻焊开窗不一致。
- 开窗处无铜。
- Gerber ZIP 可读但几何错误的负向测试。

## 16.4 回归基线

评审报告称上一轮共有 458 项测试通过。V1.1 应保留原有测试，并为新增 P0/P1 安全与数值验收要求补充测试。

测试数量不是唯一目标：必须报告测试覆盖的模块、通过/失败/跳过数量、运行环境和提交版本。

---

# 17. 端到端执行清单

## 阶段 A：视觉创作

- [ ] 创建项目目录。
- [ ] 保存原始图片及 SHA256。
- [ ] 完成图像分析。
- [ ] 生成提示词版本。
- [ ] ComfyUI 生成预览。
- [ ] 用户确认预览（记录 SHA256）。

## 阶段 B：图层生产

- [ ] 按 542 DPI 和板尺寸统一画布。
- [ ] 生成四色参考 Mask。
- [ ] 生成制造层候选 Mask。
- [ ] 保护五官、手部和关键细节。
- [ ] 仅在允许区域应用网点/排线。
- [ ] 输出 PNG/SVG。
- [ ] 验证路径闭合和几何有效性。
- [ ] 检查覆盖率偏差小于 3 pp。
- [ ] 检查纹理实心保留比例不低于 60%。
- [ ] 检查窄于 5 mil 的面积占比。
- [ ] 生成 Manifest 和 SHA256。
- [ ] 用户确认图层结果（绑定 Manifest SHA256）。

## 阶段 C：目标 PCB 安全检查

- [ ] Gateway 在线且端口确认。
- [ ] 工程 UUID 已确认。
- [ ] PCB 文档 ID 已确认。
- [ ] 目标文档登记为专用艺术板。
- [ ] 新建独立 PCB 文档流程已验证；如未完成，仅允许隔离测试工程。
- [ ] 读取器件/走线/焊盘/过孔数量。
- [ ] 读取填充/折线数量和图层分布。
- [ ] 非空板拒绝策略有效。
- [ ] 清理范围已展示。
- [ ] Dry-run 通过。
- [ ] 用户确认写板。

## 阶段 D：写入和回读

- [ ] 清理旧任务对象。
- [ ] 回读验证清理结果。
- [ ] 分批写入并记录对象数。
- [ ] 写入后回读数量等于预期。
- [ ] 每层 BBox 位于板框内。
- [ ] 图层归属正确。
- [ ] 重复执行无叠画。
- [ ] 保存成功。
- [ ] Reload 成功。
- [ ] Reload 后回读仍然一致。

## 阶段 E：Gerber 与制造验收

- [ ] 导出所有预期 Gerber 层。
- [ ] 每层 Gerber 文件可解析。
- [ ] 每层区域数量与源拓扑统计一致。
- [ ] 每层 Gerber 坐标范围落在板框内。
- [ ] 金铜与阻焊开窗匹配。
- [ ] 窄于 5 mil 的面积占比小于 1%。
- [ ] 铜到板边至少 0.3 mm，或已有书面豁免。
- [ ] 最小线宽、间隙满足当前板厂规则。
- [ ] 生成最终验证报告。

---

# 18. 当前项目状态与优先级

以下状态按 2026-12-03 实测评审报告整理：

| 编号 | 工作项 | 当前状态 | 优先级 |
|---|---|---|---|
| 01 | DSH 与 ComfyUI 链路 | 已打通 | 已完成 |
| 02 | 旧 easyeda-agent MCP 通道 | Pro 4.1.93 握手后 EOF | 不作为当前生产通道 |
| 03 | Run API Gateway + bridge | 已实测可用 | 已完成基础通路 |
| 04 | 图像分层代码 | 已实现；评审报告 458 项测试通过 | 已实现，需持续回归 |
| 05 | 铜层填充（层 1） | 已实测 | 已验证 |
| 06 | 阻焊开窗填充（层 5） | 已实测 | 已验证 |
| 07 | 铜与开窗关系校验 | 已有 0 px 硬校验 | 已验证 |
| 08 | SVG/填充闭合检查 | 必须作为硬约束 | P1 |
| 09 | 542 DPI 与细节保护 | 方案已调整 | P1 |
| 10 | 网点区域限制与实心保留 | 规则需落实/回归 | P1 |
| 11 | 数值化最小特征测量 | `scripts/measure_features.py` 已有实现 | P1 |
| 12 | 逐层 Gerber 坐标审计 | 必须作为强制闸门 | P0 |
| 13 | 写板幂等与清理回读 | 已发现缺陷，需修复和回归 | P0 |
| 14 | 专用独立 PCB 文档 | 尚未实现 | **P0** |
| 15 | 非空 PCB 硬拒绝 | 必须实现 | **P0** |
| 16 | 保存、Reload、回读 | 已有实测，但需全流程标准化 | P1 |
| 17 | 端到端制造验收报告 | 需整合 | P1 |

## 18.1 P0 交付定义

以下四项未完成前，不应把系统用于含有真实业务设计的 PCB：

1. 专用 PCB 文档创建/登记与目标身份锁定。
2. 非空板默认拒绝写入。
3. 清理结果回读验证与写板幂等性。
4. 每层 Gerber 坐标范围和对象数量的数值验收。

---

# 19. 最终交付物

每个项目至少交付：

```text
project_xxx/
├── source/
│   └── original.png
├── prompts/
│   ├── analysis.json
│   └── prompt_final.md
├── previews/
│   └── preview_final.png
├── final/
│   └── approved.png
├── layers/
│   ├── white_silkscreen.png
│   ├── white_silkscreen.svg
│   ├── purple_top_art.png
│   ├── purple_top_art.svg
│   ├── gold_copper.png
│   ├── gold_copper.svg
│   ├── gold_soldermask_opening.png
│   ├── gold_soldermask_opening.svg
│   ├── dark_purple_negative.png
│   └── layer_manifest.json
├── eda/
│   ├── target_preflight.json
│   ├── cleanup_audit.json
│   ├── batch_plan.json
│   ├── write_log.json
│   ├── readback.json
│   ├── gerber_audit.json
│   └── manufacturing_report.json
└── reports/
    ├── image_validation.md
    ├── eda_validation.md
    └── final_acceptance.md
```

实际使用哪些物理层由具体板设计确定；上面是建议交付结构，不代表所有项目都必须生成每一个视觉层文件。

---

# 20. 变更记录：V1.0 → V1.1

| V1.0 内容 | V1.1 修订 |
|---|---|
| EDA 接入为 easyeda-agent MCP | 改为 Run API Gateway + `EdaBridge`；旧通道当前不可用 |
| 禁止任意 JS | 改为禁止绕过项目类型化封装、闸门和审计 |
| 铜层/阻焊层待扩展 | `pcb_PrimitiveFill.create` 层 1/5 已实测可用 |
| 300 DPI | 默认调整为 542 DPI |
| 网点/排线泛化规则 | 限定大面积浅色区域，保护五官/手部，实心保留至少 60% |
| 仅检查极小几何是否存在 | 增加窄于 5 mil 的面积占比，小于 1% |
| 只写“回读一致” | 增加对象数量、逐层 BBox、Gerber 区域数量和坐标范围 |
| 未明确板边安全间距 | 增加铜到板边 0.3 mm 或书面豁免 |
| 清理后直接重画 | 增加清理前后回读和幂等性检查 |
| 新 PCB 文档为一般待办 | 提升为 P0；默认拒绝未登记目标板和非空板写入 |
| Gerber 导出成功即可作为结果依据 | Gerber 必须逐层解析与数值审计 |

---

# 21. 参考与实测依据

1. 用户提供的《方案评审.md》，标题为《基础方案 V1.0》评审 — 基于实测结果，写于 2026-12-03 17:30。
2. 评审中对 `project_002` 的三层与阻焊开窗落板、Gerber 导出、458 项测试结果的记录。
3. 评审中对 EasyEDA Pro 4.1.93、Run API Gateway、`pcb_PrimitiveFill.create`、`clear_all`、Gerber 坐标、DRC 和最小特征测量的实测描述。

本文把报告中的实测值与建议规范分开处理。除非明确标记为“已实测”，配置示例、目录、状态机和接口抽象均属于 V1.1 工程规范建议；具体实现仍须以当前本机软件版本和回归测试为准。

---

**文档结束 — PCB Art Automation V1.1**
