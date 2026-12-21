# PCB 工坊

在 DSH 右侧栏里编辑 PCB 色号库、把插画批量转成 PCB 艺术画。每张图输出 5 个 PNG（转换图 + 丝印 / 铜 / 露铜 / 基材），尺寸严格等于原图。

## 结构

```
顶部：当前任务（状态 / 进度 / 取消）
标签：色号库 · 生成参数 · 作品图库 · 运行记录
底部：ComfyUI / Python / 当前目录 / 色号库 revision
```

- **色号库**：5 张实物色卡 × 5 个语义色（基材 / 裸铜 / 铺铜阻焊 / 阻焊 / 丝印）。每个色号前有勾选框（默认全选）；取消后新成品不再绘制该颜色，例如取消「基材」→ 5 色变 4 色（原区域露出下层颜色，至少要保留一种颜色）。点色块改 hex，立即写回 `palettes/pcb_colors.json`（含 `enabled` 字段）；CLI 与插件共用这一份。
- **生成参数**：模式（批量 / 单张）、目录与范围、成品色号库、复用生成稿、seed；默认提示词是「平涂风格 · 自由五色」（二次元平涂海报共性，不限色号、与色系无关，可覆盖）；ComfyUI 工作流节点（只读白名单）与映射校验。
- **作品图库**：原图 / 生成图 / 成品三类，缩略图 + 灯箱。
- **运行记录**：任务列表、每项状态、日志尾部、取消；每个成功作品带「五色 → 板层」折叠条，可查看自动识别的 5 个色区（id / hex / 占比）并手动改对应板层角色，改完立即重渲（`POST /pcb/remap`，不重新生图）。
- **图像编辑（生成后）**：成功作品点「✎ 图像编辑」打开全屏弹窗。包含：**色卡节点图**（左侧生成色区、右侧 PCB 色卡；从生成色右侧圆点拖到 PCB 色节点建立连线，支持一对多和多对一；点击连线断开）、柳叶笔 / 圆头笔 / 橡皮与撤销（`strokes` 从基线色区图重放）、波点过渡区（「自动挑局部过渡斑块」或矩形框选；每个区可调波点大小、点距、排列角度、渐变率，自动区另可调过渡带宽并跟随绑定角色，手动区可手选 A→B 交接层）。过渡按两交接层灰度与距离场生成阈值点阵；大图上方可切换「色块编辑 / 成品预览」，右侧「PCB 色系」下拉可切换色号库其他色系并重渲（不改色区与手绘）；保存走 `PUT /pcb/edit` 只重渲 PNG，不重新生图，`_work/generated.png` 不变。手工编辑会删除旧的 `layer_manifest.json` / SVG，不产出 EDA 终稿。生成参数页另有「让模型标出过渡区」提示词附加开关（生成引导，实际图层过渡区仍以编辑器圈定为准）。

## 任务模型

- 任务落盘在 `stateDir/jobs/<job_id>/`：`job.json`、`events.jsonl`、`stdout.log`、`stderr.log`。
- 输出在 `outputDir/<job_id>/<NN>_<stem>/`，每个任务独立目录，默认不覆盖非空目录。
- 同一请求（目录 / 范围 / 色系 / seed / 提示词 / pixels）有幂等键，重复提交返回原任务。
- 重启后 `running` / `queued` 标为 `interrupted`，不自动重跑；已完成的图片保留。

## 事件协议

Python `--jsonl` 每行：

```json
{"version":1,"job_id":"job_...","sequence":12,"timestamp":"...","event":"item_done","item":{"index":3,"status":"success","outputs":[...]}}
```

事件：`job_started` / `item_started` / `item_done` / `item_failed` / `job_done`（Host 另有 `job_queued` / `job_canceled` / `job_failed`）。

## 依赖

- ComfyUI：`http://127.0.0.1:8188`（Qwen-Image 2.1）
- Python：`<仓库根>\.venv\Scripts\python.exe`，`python -m pcb_paint` 可用
- 色号库：`<projectDir>/palettes/pcb_colors.json`

## 限制

- 色号取样自色卡照片，与实物存在色差；下单前仍以板厂打样为准。
- 工作流页只读节点白名单，不写回 `workflows/*.json`；`seed` / `maxPixels` 是运行参数。
- 白 / 黑板的铺铜与无铜几乎同色，分层几何正确但视觉对比弱（实物如此）。

## 单张图片来源（从 AGENTS §5.1.1 移交）

- 面板根 div 带 `data-pcb-panel="root"`，整块都是拖放目标；隐藏 input 带 `data-pcb-file-input="image"`（e2e 用这两个锚点，别靠文本猜）。
- **Desktop 窗口有 `window.__DSH_HOST_PATHS__.pathFor(file)`**（Electron `webUtils.getPathForFile`，
  由 `lib/preload-app.cjs` 注入），拖入 / 文件对话框选中的 File 能换回真实路径 → 零副本，Python 读的就是用户原图。
- **浏览器形态没有这个 bridge**，剪贴板截图也没有源文件 → 兜底 `POST /pcb/import` 把字节落一份到
  `stateDir/imports/`，用返回的绝对路径。UI 文案会随 `hasHostPathBridge()` 自动变（"不复制" / "会复制一份"）。
- 粘贴只在「焦点在面板内」或「最近 30 秒点过面板」时接管，且没有文件就完全放行——否则会抢走聊天框里粘贴图片的默认行为。
- 单张文件选择器可把 `allowRoots` 外的绝对路径写进任务；`/pcb/file` 只会额外放行任务记录中的
  `item.source` / `request.image`，其他越界路径仍 403。
