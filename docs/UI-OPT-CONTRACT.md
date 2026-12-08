# UI 优化契约（2026-12-09 / V1.4）

> 本轮 7 个 UI 需求的**唯一接口契约**。三个执行面（后端 / 布局 / 功能）按本文写作，
> 不得自行改字段名、路由名、state 名。改契约先改本文件并通知 lead。

## 0. 需求 → 归属

| # | 需求 | 归属 | 写入白名单 |
|---|---|---|---|
| 1 | 色卡卡片限宽 + 自动多列 | 布局 | `client.js` |
| 2 | 主按钮深色主题白底白字 | 布局 | `client.js` |
| 3 | 提示词管理（多套，全局库 + 可选色系标签） | 后端 + 功能 | `lib/services/prompt-library-service.js`(新) / `routes.js` / `client.js` |
| 4 | 图库「打开文件所在位置」 | 后端 + 功能 | `lib/services/fs-service.js`(新) / `routes.js` / `client.js` |
| 5 | 图库预览完整展示 + 筛选栏吸顶 + 宽屏分栏 | 布局 | `client.js` |
| 6 | 运行记录任务增删 | 后端 + 功能 | `job-service.js` / `routes.js` / `client.js` |
| 7 | 预设图库 + 打开文件夹 | 后端 + 功能 | `lib/services/preset-service.js`(新) / `routes.js` / `client.js` |

**用户已确认的取舍**（不要再改）：

- 提示词：全局一库，每条可选标注适用色系（可留空）。
- 任务删除：软删记录（从列表移除 `job.json` + 事件/日志），可选同时删产物目录；运行中禁止删。「增」= 「新建任务」跳到生成参数页，**不伪造记录**。
- 预设图库：预设只是收藏的目录路径，点一下 = 设为当前原图目录（可另点 ▶ 用该目录立即开跑）；不搬文件。
- 主按钮：保留实心品牌色块，运行时算对比度自动选黑/白文字；只有 disabled 态用浅底。
- 宽屏：网格自适应多列 + 筛选栏吸顶 + 表单按宽度分栏；**不做**宽屏双栏重排。

---

## 1. 后端新增（写入白名单：`dsh-plugin/lib/**`、`dsh-plugin/index.js`、`docs/API.md`）

通用约定（与现有代码一致）：

- 成功信封 `{ ok: true, value }`，失败 `{ ok: false, error: { code, message } }`（`ok()` / `handleError()` 已就绪）。
- 抛错用 `HttpError(status, code, message)`，从 `../security/request-validator.js` 导入。
- 所有写操作（PUT / POST / DELETE）在 `routes.js` 里先调 `assertWrite()`（CSRF + Origin）。
- 所有落盘用 `readJson` / `writeJsonAtomic`（`../storage.js`），不要直接 `fs.writeFile`。
- 文件位置：`join(config.stateDir, 'prompts.json')`、`join(config.stateDir, 'presets.json')`。

### 1.1 提示词库 `/pcb/prompts`

**GET `/pcb/prompts`** → `{ ok:true, value: { revision, updatedAt, prompts } }`

```jsonc
{
  "schema_version": 1,
  "revision": 1,              // 无文件时首次 GET 落盘 revision=1
  "updated_at": "ISO",
  "prompts": [
    {
      "id": "p-m0abc1",       // ^[A-Za-z0-9_-]{1,64}$，唯一
      "name": "蓝板·赛博夜景",  // 非空，≤80 字符
      "palette": "blue",      // '' 表示不绑色系；否则须匹配 ^[a-z0-9][a-z0-9_-]*$
      "text": "……",           // ≤20000 字符，非空
      "created_at": "ISO",
      "updated_at": "ISO"
    }
  ]
}
```

**PUT `/pcb/prompts`** body `{ prompts: [...], expectedRevision: number }`

- 整体替换（新增/改名/删除都走它，和 `/pcb/palettes` 同一模式）。
- 校验：数组；`id` 唯一且匹配正则；`name` trim 后非空 ≤80；`text` 非空 ≤20000；`palette` 为 `''` 或合法 slug。
- `expectedRevision !== 当前 revision` → `HttpError(409, 'revision_conflict', '提示词库已被修改（当前 revision=N）')`。
- 成功：`revision + 1`，写盘，返回新快照（含 `revision`）。
- 单条补丁**不做**，前端自己合并后整体提交。

新文件 `lib/services/prompt-library-service.js`：

```js
export class PromptLibraryService {
  constructor(config) { this.file = join(config.stateDir, 'prompts.json') }
  async read()      // → { revision, updatedAt, prompts }
  async save({ prompts, expectedRevision })  // → 新快照
}
```

> 注意：现有 `PromptService`（`prompt-service.js`，跑 Python CLI 取**色系默认提示词**）保持原样、路由 `GET /pcb/prompt?palette=x` 不动。新的库是**用户自存的多套提示词**，两者共存。

### 1.2 打开文件位置 `/pcb/open`

**POST `/pcb/open`** body `{ path: string, select?: boolean }`

- `assertWrite()`；`services.paths.check(path)` 过路径守卫（不限定扩展名）；不存在 → `HttpError(404, 'not_found', '路径不存在')`。
- `select: true` 且目标是文件 → 资源管理器**选中**该文件；目录或 `select:false` → 直接打开目录。
- 实现（新文件 `lib/services/fs-service.js`）：

```js
import { spawn } from 'node:child_process'
// win32: explorer.exe  '/select,<path>'  或  '<path>'
// darwin: open -R <path> / open <path>   linux: xdg-open <dir>
const child = spawn(cmd, args, { detached: true, stdio: 'ignore', windowsHide: false })
child.unref()
```

> explorer.exe 退出码非 0 是常态，**不要 await 退出码**、不要因非 0 抛错。spawn 本身失败才抛 500。
> 打开是"发射后不管"，所以返回值只表示"已发出打开请求"。

- 成功 → `{ opened: true, path: <realpath>, select: <bool> }`。

### 1.3 预设图库 `/pcb/presets`

**GET `/pcb/presets`** → `{ revision, presets: [{ id, name, path, exists }] }`

- `exists` 由 `stat` 探测（离线盘/已删目录 → false，UI 标灰）。
- 无文件时**不落盘**，返回 `{ revision: 0, presets: [] }`。

**PUT `/pcb/presets`** body `{ presets: [{ id?, name, path }], expectedRevision }`

- 校验：数组（允许空数组 = 清空）；`name` 非空 ≤60；`path` 必须绝对路径（`isAbsolute`），≤260 字符；`id` 缺省由服务端生成 `d-<base36 时间><随机 3 位>`，唯一。
- `expectedRevision` 与当前 `revision` 不一致 → 409 `revision_conflict`（`revision` 0 起步，无文件时任何 `expectedRevision: 0` 应通过）。
- 成功：`revision + 1`，落盘，返回带 `exists` 的新快照。

新文件 `lib/services/preset-service.js`，类名 `PresetService`，方法 `read()` / `save({ presets, expectedRevision })`。

### 1.4 任务删除 `DELETE /pcb/jobs/:id`

- `assertWrite()`；query `purge=1|true` 表示同时删产物目录。
- `JobService` 新增 `async remove(jobId, { purge = false } = {})`：
  - 不存在 → `HttpError(404, 'not_found', '任务不存在')`。
  - 状态 ∈ `queued / running / cancel_requested` → `HttpError(409, 'job_active', '任务仍在运行，先取消再删除')`。
  - 从 `this.jobs` 删、从 `this.queue` 过滤、删 `this.writeChains` / `this.eventChains` 里的键。
  - 删 `join(config.jobsDir, jobId)` 整个目录（`rm(dir, { recursive: true, force: true })`）。
  - `purge` 时**额外**删产物：**只允许** `resolve(job.outDir) === resolve(join(config.outputDir, jobId))` 才删；不满足就跳过并返回 `purged: false`（绝不删 `outputDir` 本身或上层目录）。
  - 返回 `{ id, removed: true, purged: <bool> }`。
- 路由：现有 `/pcb/jobs/:id` 的 `jobMatch` 分支从 `['GET']` 扩到 `['GET','DELETE']`；DELETE 分支调 `remove`。
- ⚠️ 已知坑：`/pcb/jobs` 列表有内存态，删了磁盘还会返回幽灵记录 —— 所以必须同时从 `this.jobs` 删，别只删目录。

### 1.5 index.js 装配

`services` 里新增 `promptLibrary`、`presets`、`fs`（或 `files`），顺序无关；`routes.js` 通过 `services.promptLibrary` / `services.presets` / `services.fs` 访问。

`docs/API.md` 追加这 5 条路由的说明（现有格式照抄）。

---

## 2. 前端布局面（问题 1 / 2 / 5）

**只改 `dsh-plugin/client.js`，只动样式与布局，不新增任何 API 调用、不改任何 state 名、不改 `Panel` 的回调签名。**

### 2.1 问题 1：色卡网格

- `PalettePane`：`sampled.map(...)` 与 `custom.map(...)` 外层各包一个 `h('div', { style: C.cardGrid })`。
- `C.cardGrid = { display:'grid', gridTemplateColumns:'repeat(auto-fill, minmax(230px, 1fr))', gap:10, alignItems:'start' }`
  - `auto-fill` 会自动增加列数，窄侧栏 1 列、宽窗口 3~6 列；卡片宽度落在 230px ~ ~470px，**不要**再加 `maxWidth`。
- `PaletteCard` 根样式补 `minWidth: 0`、`alignSelf: 'start'`（否则 grid 会把它拉高对齐）。
- 头部的说明卡（`revision` 那一块）保持单列全宽。

### 2.2 问题 2：主按钮对比色

- 目标：`C.primary` 仍是 `background: var(--dsw-alias-brand-primary)` 实心块，文字颜色**运行时**决定。
- 新增工具（放在 `Icon` 附近）：

```js
function readVar(name, el = document.documentElement) {
  return getComputedStyle(el).getPropertyValue(name).trim()
}
function parseRgb(text) { /* 支持 #RGB/#RRGGBB/rgb()/rgba()，解析失败返回 null */ }
function luminance({ r, g, b }) { /* 线性化后 0.2126R+0.7152G+0.0722B */ }
function onColor(hex) { /* lum > 0.55 → '#111111'，否则 '#ffffff' */ }
function useBrandOnColor() { /* useState + useEffect：读 --dsw-alias-brand-primary，
  并用 MutationObserver 监听 document.documentElement 的 class/style/data-theme 变化 + 
  matchMedia('(prefers-color-scheme: dark)') 变化时重算；返回 '#111111' | '#ffffff' */ }
```

- `C.primary` 改成函数 `C.primary = (on) => ({ ...原样式, color: on })`，调用点改成 `style: { ...C.primary(brandOn), ...(canRun ? {} : C.primaryDisabled) }`。
- 同时修这几处硬编码 `#fff`：
  - 批量/单张模式切换按钮（`form.mode === 'batch' / 'one'` 那两处）→ `color: brandOn`。
  - 顶部 tab 的「运行中」badge（`color: badge === '运行中' ? '#fff' : faint`）→ `brandOn`。
  - 「复用生成稿」开关的滑块 knob（`background:'#fff'`）：品牌色近白时白 knob 不可见 → 改成 `background: brandOn`（深色主题变黑滑块）。
- `C.primaryDisabled` 保持浅底 + `faint` 文字，不动。
- `brandOn` 通过 props 从 `Panel` 下发，或各组件内直接调 `useBrandOnColor()`（语义更内聚，推荐后者，但**同一组件内只能调一次**，注意 Hooks 规则）。

### 2.3 问题 5：图库预览 + 吸顶 + 宽屏

- **预览完整展示**：`C.thumb` 从 `{ width:'100%', aspectRatio:'1/1', objectFit:'cover' }` 改为
  `{ width:'100%', height:'auto', maxHeight:'62vh', objectFit:'contain', display:'block', background: base }`。
  - 卡片不再等高等比裁切，改为跟随原图纵横比。
  - 成品分组内 4 件套 与 原图/生成图 共用同一个 `C.thumb`；如需分开可加 `C.thumbWide`。
- **网格**：
  - 原图/生成图：`C.thumbGrid = { display:'grid', gridTemplateColumns:'repeat(auto-fill, minmax(180px, 1fr))', gap:8, alignItems:'start' }`
  - 成品每组 4 件套：`C.groupGrid = { display:'grid', gridTemplateColumns:'repeat(auto-fill, minmax(150px, 1fr))', gap:8, alignItems:'start' }`
  - 替换 `C.grid2`（`1fr 1fr`）在这两处的用法；`C.grid2` 保留给表单的「起始序号 / 生成数量」两列。
- **吸顶**：图库第一张卡（原图/生成图/成品 + 色系筛选）改成 `C.galleryBar = { ...C.card, position:'sticky', top:0, zIndex:5, background: surface, boxShadow: '0 1px 0 var(--dsw-alias-border-l2)' }`。
  - 父容器 `C.body` 已是 `overflow:auto`，`sticky` 直接生效；给 `C.body` 加 `position:'relative'` 更稳。
  - 吸顶时卡片四周不要圆角漏出滚动内容：`borderRadius: 0` 或加背景覆盖（用 `boxShadow` 分隔即可）。
- **表单分栏**：`ParamsPane` 最外层 `C.body` 换成 `C.bodyGrid = { ...C.body, display:'grid', gridTemplateColumns:'repeat(auto-fit, minmax(320px, 1fr))', alignItems:'start', gap:10 }`。
  - 三张卡（运行参数 / 提示词配置 / ComfyUI 工作流）自动 1→2→3 列；窄侧栏仍是 1 列。
  - 工作流卡里节点很多时可能很高，让每张卡 `alignSelf:'start'`。
- 色号库的 `C.body` 保持原样（说明卡要全宽）。

### 2.4 禁止

- 不改 `Panel` 的 `useState` 名字、不删现有 props、不新增 `api.get/post` 调用（那是功能面的活）。
- 不改 `paletteOf` 里的正则（已知缺陷另案处理）。
- 不引入任何构建依赖，仍是 `React.createElement` 单文件。

---

## 3. 前端功能面（问题 3 / 4 / 6 / 7）

**只改 `dsh-plugin/client.js`，在布局面完成后开工。前提：先用 read 读一遍最新 client.js，不要基于旧记忆改。**

### 3.1 问题 3：提示词管理

- 提示词卡片（`SectionTitle` 为「提示词配置」那张）标题行右侧，在「恢复默认」左边加按钮 `[管理]`（`Icon name="layers"` 或新增 `book`）。
- 点击 → 打开 modal（`C.lightbox` 同款遮罩，内层白/主题卡片，宽 `min(720px, 92vw)`，最大高 `78vh`，内部滚动）。
- Modal 内容：
  - 标题「提示词库」+ 条数 + 「关闭」
  - 列表：每条一行 → `name`（加粗）、`palette` 标签（空则不显示）、`text` 前 80 字摘要（`C.mono`，单行省略）
  - 每行右侧按钮：「套用」（把 `text` 写进 `form.prompt`，关闭 modal）、「覆盖」（把当前文本框内容存回该条）、「删除」
  - 底部：「＋ 把当前文本框存为新提示词」→ `window.prompt` 取名（默认 `未命名提示词`）+ 用当前 `form.palette` 作为标签 → 入列
  - 保存策略：每次改动后统一 `PUT /pcb/prompts { prompts, expectedRevision }`；冲突（`error.code === 'revision_conflict'`）→ `showAlert('error', …)` + 重新 GET。成功后更新本地 `promptLib`。
- `Panel` 新增 state：`promptLib`（快照或 null）、`promptLibBusy`、`promptLibOpen`（bool）。
- 首次进入 `params` tab 时 `GET /pcb/prompts`（仿现有 workflows 的懒加载 `useEffect`）。
- `ParamsPane` 新增 props：`promptLib, promptLibBusy, promptLibOpen, setPromptLibOpen, onPromptLibSave, onPromptLibDelete, onPromptLibApply`。
  - `onPromptLibApply(text)` = `setForm(prev => ({ ...prev, prompt: text }))`
  - `onPromptLibSave({ id?, name, palette, text })` 与 `onPromptLibDelete(id)` 都在 `Panel` 里实现（纯前端合并后 PUT）。
- 切色系时**不要**清空用户已输入的提示词（现有 `loadPrompt` 会 `setForm(prompt:'')`，那是已知缺陷 P1-7，本轮顺手改成：仅当文本框为空或内容等于上一色系默认值时清空，否则保留）。若判断麻烦，保守做法：保留现有行为但在 banner 里提示。

### 3.2 问题 4：打开文件所在位置

- `GalleryPane` 每张缩略图卡片内右下角加一个小图标按钮（`Icon name="folder"`，`title="在资源管理器中显示"`）：
  - `e.stopPropagation()` 后再调 `onOpenLocation(file.path, true)`，避免触发 lightbox。
  - 按钮绝对定位在卡片右下（`position:'absolute', right:4, bottom:4`），卡片 `position:'relative'`；图标加半透明底保证在图片上可见。
- 成品分组卡标题行加「打开文件夹」按钮 → `onOpenLocation(group.dir, false)`。
- lightbox 底部工具条加「打开位置」按钮 → `onOpenLocation(当前图.path, true)`。
- `Panel` 实现 `openLocation = useCallback(async (path, select) => { await api.post('pcb/open', { path, select }); showAlert('success','已打开', path, 2000) }, [])`，失败 `showAlert('error','打开失败', …)`。
- `GalleryPane` 新增 props：`onOpenLocation`。

### 3.3 问题 6：任务列表增删

- `RunsPane` 任务列表标题行：
  - 「新建任务」按钮（`Icon name="play"` + 文案「新建」）→ `onNew()`（`Panel` 里 `() => setPane('params')`）。
  - 现有「刷新」保持不变。
- 每条任务行右侧加「删除」图标按钮（`Icon name="trash"`，`C.iconBtn`，`color: TONE.error`）：
  - 点击 `e.stopPropagation()`，展开该行下方的内联确认条（不要 `window.confirm`，也不要嵌套弹窗）：
    `[确认删除记录] [连产物一起删] [取消]`
  - 状态不是终态（`queued/running/cancel_requested`）→ 按钮 `disabled`，`title="任务仍在运行，先取消"`。
  - 确认后调 `onDelete(job.id, purge)`。
- `Panel` 实现 `deleteJob = useCallback(async (jobId, purge) => { await api.delete?... })`。
  - ⚠️ `createApi()` 目前只有 `get/post/put`，**需要新增 `del: (path) => call(path, { method: 'DELETE' })`**。
  - 成功后 `refreshJobs()`；若删的是当前 `selectedJob`，置 `null`。
- `RunsPane` 新增 props：`onNew, onDelete`。

### 3.4 问题 7：预设图库 + 打开文件夹

**运行参数卡**（`ParamsPane` 第一张卡）：

- 批量模式的「原图目录」输入框：
  - 变成 `row`：`input`（flex:1）+ 图标按钮「打开文件夹」（`Icon folder`，`onOpenDir(form.input)`）+ 图标按钮「存为预设」（`Icon plus`，`onSavePreset(form.input)`）。
  - 输入框下方一行 chip 预设：`form.input` 命中哪个预设就高亮哪个。
    - chip 单击 → `setForm(prev => ({...prev, input: p.path}))`
    - chip 右侧 ▶ → `onRunWith({ input: p.path })`（用该目录立即开跑）
    - chip 右侧 × → `onDeletePreset(p.id)`
    - `exists === false` 的预设整体降透明度 + `title="目录不存在"`，但仍可点（可能刚插上移动盘）。
  - 行尾一个虚线 chip `＋ 存为预设`。
- 单张模式的「图片路径」右侧加「打开所在文件夹」（取 `form.image` 的目录部分，路径分隔符两种都兼容）。
- `Panel` 实现：
  - `presets` state + `refreshPresets()`（`GET /pcb/presets`），首次进 `params` tab 拉一次。
  - `savePreset(path)`：`window.prompt` 取名 → 合并 → `PUT /pcb/presets`（带 `presets.revision`）。
  - `deletePreset(id)`：过滤 → `PUT`。
  - `openDir(path)`：`api.post('pcb/open', { path, select:false })`。
- ⚠️ `run` 目前是 `useCallback(async () => {...}, [form, ...])` 读闭包里的 `form`。为支持「用预设目录立即开跑」，改成接受可选覆盖：`const run = useCallback(async (overrides) => { const payload = { ...form, ...(overrides ?? {}) }; ... })`，现有 `onRun={run}` 调用点保持兼容（React 会把事件对象传给 handler！必须包一层 `onClick={() => onRun()}` 或在 `run` 里忽略非对象参数 —— **首选在 ParamsPane 的按钮上改成 `onClick: () => onRun()`**）。
- `ParamsPane` 新增 props：`presets, onOpenDir, onSavePreset, onDeletePreset, onRunWith`。

### 3.5 禁止

- 不碰 `C.cardGrid` / `C.thumb` / `C.galleryBar` / `C.bodyGrid` 等布局面新增的样式键的**语义**（可以往里加功能需要的字段，但不要改列宽/吸顶行为）。
- 不加依赖、不改 `inject` 列表、不改插件注册逻辑。

---

## 4. 验收

```powershell
node --check dsh-plugin/client.js
node --input-type=module --check < dsh-plugin/index.js
node --check dsh-plugin/lib/routes.js            # 注意：routes.js 是 ESM，用 --input-type=module
.\.venv\Scripts\python.exe -m pytest -o addopts=""
```

分面自检：

- 后端：`node --input-type=module -e "import('./dsh-plugin/lib/services/prompt-library-service.js').then(m=>console.log(typeof m.PromptLibraryService))"`（在 `D:\vscode\PCBpaint` 下跑），三个新服务都要能 import 成功。
- 布局：肉眼确认 `C` 里新增的键都被用到；`grep -n "aspectRatio" client.js` 应为 0（缩略图不再裁切）。
- 功能：`grep -n "api.del\|pcb/prompts\|pcb/open\|pcb/presets\|pcb/jobs/" client.js` 覆盖 4 个需求。

**不要 git commit、不要 push、不要重启 DSH**（lead 统一提交；DSH 由用户重启）。
