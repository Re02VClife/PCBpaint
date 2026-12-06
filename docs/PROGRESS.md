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
