# dsh-pcb-paint · PCB 工坊

DSH 右侧栏插件：编辑 PCB 工艺色号库、批量把插画转成 PCB 艺术画（每张 5 个 PNG），带持久化任务与可恢复运行记录。

## 安装

1. 确认 `cordis.patch.yml` 里的路径指向本机：
   - `pythonExe`：`<仓库根>\.venv\Scripts\python.exe`
   - `projectDir`：本仓库根
   - `inputDir` / `outputDir`：原图与成品目录
   - `allowRoots`：允许访问的根目录
2. 在 DSH 里用 `plugin_manager` 的 `install_bundle` 指向本目录，或 Plugins → Add plugin 选择本地目录。
3. 刷新页面，右侧栏「指南」页出现「PCB 工坊」卡片，点击打开。

## 能力

| 分区 | 内容 |
|---|---|
| 色号库 | 5 套实物色卡 × 5 个语义色；每个色号前有启用勾选框（默认全选，取消后成品不再显示该色）；改色 / 勾选立即写回 `palettes/pcb_colors.json`；revision 乐观锁；新增 / 删除自拟色系 |
| 生成参数 | 批量 / 单张、目录、起始、数量、成品色号库、seed、复用；默认提示词为「平涂风格 · 自由五色」（不限色号、与色系无关）并可覆盖；工作流白名单节点 + 映射校验 |
| 作品图库 | 原图 / 生成图 / 成品三类；成品按组显示 5 件套（含基材分层）；灯箱查看 |
| 运行记录 | 任务列表、每张状态、失败原因、日志尾部、取消；每个作品有「五色 → 板层」映射（自动匹配，可手动调整并立即重渲） |
| 图像编辑（生成后） | 运行记录成功作品 →「✎ 图像编辑」：生成色区 ↔ PCB 色卡一对多绑定；柳叶笔 / 圆头笔 / 橡皮改色块（可撤销）；波点过渡区（沿边界自动建议 / 矩形框选）可调交接图层、波点大小、点距、角度、渐变率；按两层灰度生成程序化波点并重渲成品（不重新生图） |

顶部常驻当前任务（状态 / 进度 / 取消），底部显示 ComfyUI、Python 与目录。

## 结构

```
index.js              # 装配：config → 6 个 Service → routes / tools
client.js             # 右侧栏面板 + 指南入口
lib/services/         # Palette / Job / Prompt / Workflow / Gallery / Comfy / Regions / Editor
lib/runtime/          # Python 子进程 + JSONL 事件解析
lib/security/         # path-guard / request-validator
lib/routes.js         # /pcb/*
lib/tools.js          # pcb_palettes / pcb_render
docs/                 # DETAIL / API / SECURITY / TROUBLESHOOTING
```

## 任务模型

- 任务落盘 `stateDir/jobs/<job_id>/`：`job.json`、`events.jsonl`、`stdout.log`、`stderr.log`。
- 输出 `outputDir/<job_id>/<NN>_<stem>/`，默认不覆盖非空目录。
- 同参数有幂等键；`force: true` 忽略幂等。
- 重启后 `running` / `queued` 标为 `interrupted`，不自动重跑。

## 配置

`cordis.patch.yml` 的 `config`：

| 键 | 说明 |
|---|---|
| `pythonExe` | Python 解释器 |
| `projectDir` | 仓库根（色号库、工作流） |
| `inputDir` / `outputDir` | 原图 / 成品目录 |
| `comfyUrl` | ComfyUI 地址 |
| `allowRoots` | 允许访问的根目录 |
| `stateDir` | 任务记录目录（默认 `outputDir/.pcb_paint`） |
| `maxConcurrentJobs` | 并发上限（默认 1） |

## 限制

- 色号取样自实物照片，存在色差；下单前以板厂打样为准。
- 工作流页只读；`seed` / `maxPixels` 是运行参数，不写回工作流 JSON。
- 批量任务串行；单张约 40 秒（ComfyUI 缓存命中时更快）。
- 客户端面板依赖 DSH 右侧栏 slot；DSH 升级后如入口消失，见 `docs/TROUBLESHOOTING.md`。
