---
name: pcb-eda-builder
description: >-
  把 PCB Art 图层写进嘉立创 EDA Pro。当用户说"导入 PCB""画到板子上""导进嘉立创EDA"
  "为什么 EDA 没反应""丝印导入失败"时使用。
  负责前置检查、批量计划、dry-run、逐层执行、保存、reload、回读验证。
  也负责如实报告哪些制造层当前根本做不到。
license: MIT
metadata:
  author: pcb-art-automation
  version: "1.0.0"
---

# PCB EDA Builder

**这是唯一会真正改动 PCB 文档的一层，也是最容易把板子搞坏的一层。**

## 铁律

1. **不修改原 PCB。** 目标必须是一个独立的新 PCB 文档；做不成就停下问人。
2. **不执行任意 JS。** 只用 `easyeda` CLI 的 typed 命令。`easyeda debug` 一律不用。
3. **不跳过 dry-run。** 每个任务都要先 dry-run 拿到 bbox/轮廓数/最小特征。
4. **不盲目重试。** 超时或失败后先读当前 PCB 状态，再决定继续还是回滚（方案 §18.3）。
5. **不伪报成功。** 做不到的层必须写进 `unsupported`，让用户知道。

## 前置条件

```powershell
& $PY -m pcb_art doctor
```

`eda.health` 必须同时满足：
- `daemon.ok = true`（`easyeda-agent` 服务在跑）
- `connector.ok = true`（**EasyEDA Pro 窗口已连上**）

connector 没连上 → 让用户：打开嘉立创 EDA Pro → 打开目标工程 →
`设置 → 允许外部交互` → 确认连接器 `.eext` 已导入。别自己去猜端口。

`status` 必须是 `LAYERS_APPROVED` 或之后。否则 `require_layers_approved()` 会拒绝。

## 当前工具链的能力边界（务必先读 `docs/EDA-FINDINGS.md`）

| 制造层 | 手段 | 状态 |
|---|---|---|
| 顶层丝印 | `pcb.silk.import_svg`（CLI `pcb silk-import-svg`） | ✅ 可用 |
| 顶层铜 | `pcb.fill.create`（CLI `pcb fill create`） | ✅ 可用，**逐多边形调用** |
| 阻焊开窗 | —— | ❌ **没有 typed action** |

**关键结论：**
- 金色（露铜）与紫色（阻焊覆盖）在制造上都是"顶层铜"。本项目把两者合并成
  `top_copper` 的几何导入。**"露铜"需要阻焊开窗，当前无法自动完成**，必须告诉用户：
  要么在 EDA 里手工用阻焊层工具补，要么接受板厂按默认阻焊处理。
- `pcb new-board` **不能用**：它会把原理图搬进新 board（一个原理图只能属于一个
  board），等于破坏原工程结构。要新建独立 PCB 文档，先查清 `doc` 域有没有安全的
  新建路径（见 `docs/EDA-FINDINGS.md` 的结论），查不到就停下来问用户，不要试。
- `pcb.silk.import_svg` 导入的是**单个填充图形**（`eda.pcb_PrimitiveImage`），
  even-odd 处理孔洞，**stroke 不描边**——所以我们的 SVG 只产出填充路径。
- 导入的丝印图形**不能**用 `pcb.silk.list` 回读（那只列文字）。回读手段见 findings 文档。

## 命令

```powershell
& $PY -m pcb_art eda preflight    # 只读检查：工程/文档/层/单位/板框
& $PY -m pcb_art eda plan         # 生成 eda/batch_plan.json（逐层逐块 + task id）
& $PY -m pcb_art eda dry-run      # 每个 task 的 dry-run（丝印走 --dry-run）
& $PY -m pcb_art eda build --yes  # 真正写（必须显式 --yes）
& $PY -m pcb_art eda verify       # 保存 → reload → 回读 → 比对
```

每个命令都把结果写进 `projects/<id>/eda/`：
`preflight.json` / `batch_plan.json` / `execution_log.json` / `verification.json`。

## 批次与失败隔离

`batch_plan.json` 里每个 task 有唯一 `task_id`、目标层、`argv`、`expected` 和
`dry_run` 证据。执行时：

- 每个 task 独立状态（`planned` → `running` → `ok` / `failed` / `skipped`）。
- **第一个失败就停止后续写操作**，把已成功的 task 与失败原因都记下来。
- 超时不是"没执行"，是"不知道执行没执行"。此时**只能读状态，不能重跑**。
- 中断后恢复：先 `eda preflight` 读当前 PCB 的已有对象，对照 `execution_log.json`
  判断哪些已经画上了，只为明确未执行的 task 续跑。

## 回读验证

`verify` 做三件事：
1. `easyeda pcb save`
2. reload（切走再切回，或重新打开文档）
3. 回读目标层的对象，比对 `batch_plan.json` 里的 `expected`（bbox、轮廓数、层号）

任何一项对不上 → `ok: false`，**不要**把阶段推到 `EDA_VALIDATED`。
特别地：`reload` 后对象消失 = 导入没真正持久化，这是最典型的假成功。

## 汇报模板

对用户要说清楚三件事：

```
✅ 已导入：
  - 顶层丝印（white_silkscreen）：N 个轮廓，bbox = ...
  - 顶层铜（copper_art）：M 个多边形，合计面积 ...

⚠️ 未自动完成，需要你处理：
  - 阻焊开窗：金色区域的露铜效果需要手工处理。当前工具链没有开窗接口。
  - 深紫负空间：不落层（它是布尔依据，不是图形）。

📋 验证：save ✅ / reload ✅ / 回读 ✅（对象数 N 一致）
```

## 不要做的事

- 不要跑 `easyeda pcb clear`、`pcb doc-delete`、`new-board --force`。
- 不要在 connector 没连上时反复重试——先让人去开 EDA。
- 不要相信"命令返回 0 就算成功"——必须回读。
- 不要把 `pcb.image.create`（DOCUMENT 层参考图）当成制造层导入。它只是参考底图。
