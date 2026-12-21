# API（/pcb/*）

所有响应是 `{ ok: true, value }` 或 `{ ok: false, error: { code, message } }`。

写请求（`PUT /pcb/palettes`、`PUT /pcb/prompts`、`PUT /pcb/presets`、`POST /pcb/open`、`POST /pcb/import`、`POST /pcb/run`、`POST /pcb/remap`、`DELETE /pcb/jobs/:id`、`POST /pcb/jobs/:id/cancel`）必须带：

- `X-PCB-Token: <health.token>`（先 `GET /pcb/health`）
- `Content-Type: application/json`（`POST /pcb/import` 例外：图片的真实 MIME）
- 若浏览器带 `Origin`，必须等于本机 webServer origin。

## 路由

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/pcb/health` | 服务 / 色号库 revision / ComfyUI / token |
| GET | `/pcb/palettes` | 色号库快照 |
| PUT | `/pcb/palettes` | `{slug, field, value, expectedRevision}` 改色号；`{slug, field, enabled, expectedRevision}` 勾选 / 取消颜色；`{palettes, expectedRevision}` 整体替换 |
| GET | `/pcb/prompt?palette=blue` | 默认提示词（自由五色；内容与 palette 无关，参数只为兼容旧客户端） |
| GET | `/pcb/prompts` | 提示词库快照 `{revision, updatedAt, prompts}` |
| PUT | `/pcb/prompts` | `{prompts, expectedRevision}` 整体替换 |
| GET | `/pcb/presets` | 预设图库 `{revision, presets}`（每条带 `exists`） |
| PUT | `/pcb/presets` | `{presets, expectedRevision}` 整体替换（允许空数组 = 清空） |
| GET | `/pcb/workflows` | 工作流白名单节点 + 映射校验 |
| GET | `/pcb/gallery?kind=source\|generated\|final` | 图库索引 |
| GET | `/pcb/comfy` | ComfyUI 探活 |
| GET | `/pcb/file?path=...` | 图片字节（允许根目录内图片扩展名；另放行任务记录里真实出现过的 source / request.image） |
| POST | `/pcb/open` | 在资源管理器中打开/选中 `{path, select}` |
| POST | `/pcb/import` | 上传图片二进制，落盘到 `stateDir/imports/`，返回绝对路径 |
| POST | `/pcb/run` | 创建任务，返回 `{jobId, status, outDir}` |
| POST | `/pcb/remap` | `{outDir, mapping}`：按新的五色 → 板层映射重渲成品（不重新生图） |
| GET | `/pcb/edit?outDir=...` | 图像编辑快照（首次调用会建立 `_work/editor/` 基线，不改成品） |
| PUT | `/pcb/edit` | `{outDir, bindings, strokes, transitions}`：保存手绘/绑定/波点过渡并重渲成品 |
| POST | `/pcb/edit/suggest` | `{outDir, band?, limit?}`：按相邻色区边界自动添加过渡区并重渲 |
| GET | `/pcb/jobs` | 最近任务 |
| GET | `/pcb/jobs/:id` | 单任务 + 日志尾部 |
| DELETE | `/pcb/jobs/:id?purge=1` | 删除任务记录，`purge` 为真时连产物目录 |
| POST | `/pcb/jobs/:id/cancel` | 取消 |

## `POST /pcb/run` 参数

```json
{
  "mode": "batch",          // batch | one
  "input": "D:\\Pictures\\你的原图目录",
  "image": "",              // mode=one 时必填
  "start": 1,
  "count": 3,
  "palette": "blue",         // 成品色号库（只决定最后的成品渲染颜色，不写进提示词）
  "palettes": { "3": "purple" },
  "reuse": false,
  "seed": 20261206,
  "maxPixels": 2000000,
  "prompt": "可选，覆盖提示词",
  "force": false            // 忽略幂等键
}
```

## 色卡勾选框（`enabled`）

`GET /pcb/palettes` 的每个 palette 都带 5 个布尔位（默认全 `true`）：

```json
{ "slug": "blue", "colors": { "substrate": "#AEAE67", "...": "..." },
  "enabled": { "substrate": true, "copper": true, "copper_mask": true, "mask": true, "silk": true } }
```

- 切换：`PUT /pcb/palettes` body `{ "slug": "blue", "field": "substrate", "enabled": false, "expectedRevision": 5 }`。
  成功后 `revision +1`；五个角色全部取消会被拒绝（至少保留一种颜色）。旧的色号库 JSON 没有 `enabled` 字段时按全选处理。
- 效果（`render_outputs`）：全选时与旧逻辑完全一致；有任一项被取消时，**新生成 / 重渲**的 `00_转换图.png`
  不再绘制该颜色——按「底色 → 基材 → 铺铜阻焊 → 露铜 → 丝印」的绘制顺序跳过该层，原区域露出下层颜色
  （例如取消基材：5 色变 4 色，基材区域露出阻焊底色）；底色 `mask` 被取消时回落到 Lab 最近的启用色。
  被取消颜色对应的分层 PNG 变全透明，图里不会残留该色。提示词不变（仍只限制 5 色，色号由模型自选）。
- 新生成结果的 `color_regions.disabled_roles` 记录当时的停用角色（如 `["substrate"]`），供「五色 → 板层」标注；
  `color_regions.mapping` 仍是 5 个色区到 5 个角色的完整映射，不受勾选影响。
- 任务幂等键包含色号库文件内容的哈希：改了勾选 / 色号后，同一请求不会命中旧色卡的已完成任务，会新开一个任务。

## 五色识别与 `POST /pcb/remap`

默认提示词只限定「严格 5 种颜色」，不再给具体色号；生成稿的 5 个颜色由模型自己挑。
worker 用确定性的 Lab k-means 找出 5 个主色区并自动匹配到 5 个板层角色，结果随任务写入：

```json
{
  "color_regions": {
    "regions": [
      { "id": "c1", "hex": "#F1E7D0", "share": 0.299 },
      { "id": "c2", "hex": "#335C67", "share": 0.251 }
    ],
    "mapping": { "c1": "silk", "c2": "copper_mask", "c3": "substrate", "c4": "copper", "c5": "mask" },
    "auto": true
  }
}
```

- `regions` 固定 5 个，`share` 是缩略图上像素占比。角色固定为
  `silk` 丝印 / `copper` 裸铜 / `copper_mask` 铺铜阻焊 / `mask` 阻焊（无铜区）/ `substrate` 基材。
- 每张成功产物的 `results.json` 条目和 `GET /pcb/jobs/:id` 的 `items[]` 都带 `color_regions`。
- 手动调整：`POST /pcb/remap`，body `{ "outDir": "…\\job_xxx\\01_xxx", "mapping": { "c1": "copper", … } }`。
  `mapping` 的键必须恰好是 5 个色区 id，值必须是 5 个互不相同的角色（一一对应）。
  成功后重新分层/渲染 5 张成品 PNG，并同步更新 `_work/color_regions.json`、`results.json`
  与 JobService 里引用该目录的任务条目（`auto` 变为 `false`）；**不会重新调用 ComfyUI**。
- 输出目录必须已有 `_work/color_regions.json`（新版本任务）；旧任务没有该字段，前端不显示编辑入口。

## 图像编辑模块（`/pcb/edit`）

生成完成后，从运行记录任务行右上角的「✎ 编辑」（或选中任务后详情底部的「✎ 图像编辑」）进入。它只重渲 PNG，不会重新调用 ComfyUI，也
不改 `_work/generated.png`。编辑状态存在 `<outDir>/_work/editor/`：
`state.json` + `base_labels.png`（基线色区图）+ `labels.png`（当前色区图）。

### `GET /pcb/edit?outDir=…`

返回快照（字段名前端原样使用）：`out_dir / revision / updated_at / width / height / fitted / labels /
base_labels / preview / regions[{id,hex,share,baseShare}] / bindings / defaultBindings / strokes /
transitions / palette / coverage / fragments / color_regions / warnings`。
首次调用会从当前分层蒙版 + `mapping` 还原基线色区图（旧任务也可用）；只建立 `_work/editor/`，不改成品和生成稿。

`bindings` 是 `{色区id: [role,...]}`：支持一个色区绑多个 PCB 色（一对多），也支持多个色区绑同一层；
至少保留一个绑定。`defaultBindings` 是初始一对一的恢复值。

### `PUT /pcb/edit`

```json
{
  "outDir": "D:\\out\\job_x\\01_art",
  "palette": "red",
  "bindings": { "c1": ["silk", "copper_mask"], "c2": ["mask"], "c3": ["substrate"], "c4": ["copper"], "c5": ["silk"] },
  "strokes": [
    { "id": "s1", "tool": "leaf", "region": "c1", "size": 24, "points": [[120, 40], [160, 80]] },
    { "tool": "round", "region": "c4", "size": 12, "points": [[100, 10], [160, 30]] },
    { "tool": "erase", "size": 20, "points": [[100, 10]] }
  ],
  "transitions": [
    { "id": "t1", "name": "过渡 1", "enabled": true,
      "fromRole": "copper_mask", "toRole": "mask",
      "polygons": [[[10, 200], [300, 200], [300, 240], [10, 240]]],
      "dotSize": 1.0, "pitch": 12, "angle": 45, "gradient": 1.0 }
  ]
}
```

- `strokes`：`tool` ∈ `leaf | round | erase`；`points` 是生成稿像素坐标（整数/有限数字，服务端 clamp 到画布）；
  `size` 是笔宽 px。柳叶笔只用首尾两个点，画两端尖中间胖的梭形；圆头笔用 polyline + 圆帽；erase 把
  该笔形状内的像素恢复为基线色区。每次 PUT 都从 `base_labels.png` 重放全部 strokes，所以撤销 = 去掉最后一笔。
- `transitions`：手动过渡用 `polygons`（像素坐标，可多个多边形）定义区域，`fromRole` / `toRole` 必须是两个不同的
  板层角色；手动框选没填时服务端会用框内面积最大的两个生成色区各自可见角色补上。`dotSize` 0.25–2.5、
  `pitch` 2–512px、`angle` 度数、`gradient` 0.1–8。`enabled:false` 可保留参数但暂不生效。
- **自动过渡**：`source:"auto-boundary"` 的项用 `fromRegion` / `toRegion` + `band`（2–80，边界细带半宽 px）定义，
  `polygons` 为空，由服务端每次按当前 `labels.png` 动态算真实栅格蒙版（只取少量局部连通斑块，总面积受限）；
  它的 `fromRole` / `toRole` **跟随两侧生成色区在当前 bindings 中的可见角色**，客户端无需也不会固定这两个字段。
  旧版带坏 `polygons` / 旧角色的自动过渡会在下一次 GET 或 PUT 时自动迁移并重渲一次（revision 递增）。
- `palette`（可选）：PCB 色系 slug（来自 `GET /pcb/palettes`）。服务端在色号库里取对应色号并重渲，随后把
  `palette_snapshot`（slug/name/colors/enabled）写回 `_work/color_regions.json`；不改 `bindings / strokes /
  transitions` 与 `labels.png`。不传 `palette` 的普通编辑沿用当前快照；未知 slug 返回 400 `edit_failed`。
- 重渲后：`labels.png`、`_work/layers/*.png`、5 张成品 PNG 更新；`_work/layers/layer_manifest.json` 与
  `*.svg` 被删除（手工编辑后旧制造矢量已失效；该模块只输出 PNG 预览）；`color_regions.json` / `results.json`
  和任务 item 写入 `color_regions.bindings`、`editor:true`；旧 UI 一对多映射编辑器看到 `bindings` 自动收起。
- 旧 `/pcb/remap` 在 `_work/editor/state.json` 存在时会返回错误，避免用旧 1:1 映射覆盖编辑状态。

### `POST /pcb/edit/suggest`

body `{outDir, band?, limit?}`。对当前色区图里相邻的色区对，按 `dilate(A,band) & dilate(B,band)` 生成真实细带，
再**只挑少量局部连通斑块**（过滤连成整片的边界网；默认 `band`≈短边 0.8%，`limit` 默认 6，总面积约 ≤3.5%），
追加为 `source:"auto-boundary"` 的过渡区后重渲。新项不存 `polygons`，带 `fromRegion` / `toRegion` / `band`；
`fromRole` / `toRole` 由当前绑定实时派生，改绑定后自动跟随。返回值同 GET 快照，并带
`suggested: [新过渡区 id...]`；没有新的局部边界时通过 `warnings` 返回说明（可改用矩形过渡区）。

### 波点过渡算法（`pcb_paint/editor.py::_apply_transitions`）

1. 两个交接角色蒙版分别算 `cv2.distanceTransform`，`s = dA - dB`；在过渡区 mask 内取 1%/99% 分位归一化
   得 `t∈[0,1]`（A 侧 0 → B 侧 1）；`tc = clip((t-0.5)*gradient + 0.5)`（渐变率）。
2. 取两个交接层色号的 sRGB 相对亮度 `ga,gb`；目标灰度 `g_mix=ga*(1-tc)+gb*tc`；**更深的一层做墨点**、
   更浅的一层做底，深色覆盖率 `cov=(亮-g_mix)/(亮-深)`（灰度差为 0 时按 from→to 方向用 `1-tc`）。
   `cov^(1/dotSize)` 调整点大小。
3. 旋转后点阵坐标 `u=(x cosθ + y sinθ)/pitch`（v 正交），阈值场 `field=(cos2πu+cos2πv+2)/4`；
   `field < cov` 的像素为墨点。过渡区 mask 内先清空所有角色，再把墨点写入深色角色、其余写入浅色角色。
4. 两个交接角色有一个在色卡里被停用、或框内没有同时覆盖两个角色 → 跳过该过渡区并写入 `warnings`。

### 错误与限制

- 请求由 `EditorService` 写临时 `--request-file` 后调 `python -m pcb_paint edit-apply`；错误消息走
  `HttpError(400, 'edit_failed', ...)`。body 仍受全局 `requestBodyLimitBytes`（默认 1MB）限制。
- 手工编辑不会写 EDA/矢量制造文件，只是 PNG 成品预览；重新生成制造终稿需从干净生成稿走原有 pipeline。
- `/pcb/file` 对**任务记录中真实出现过的** `item.source` / `request.image` 放行（即使它在 `allowRoots` 之外，
  例如单张文件选择器选的 `D:\Pictures\ai\…`），用于运行记录详情与图库成品组的原图缩略图；其他越界路径仍 403。

## `PUT /pcb/prompts` 参数

```json
{
  "expectedRevision": 1,
  "prompts": [
    {
      "id": "p-m0abc1",         // ^[A-Za-z0-9_-]{1,64}$，唯一
      "name": "蓝板·赛博夜景",   // 非空，≤80 字符
      "palette": "blue",        // '' = 不绑色系；否则 ^[a-z0-9][a-z0-9_-]*$
      "text": "……"              // 非空，≤20000 字符
    }
  ]
}
```

- 整体替换（新增/改名/删除都走它），空数组合法（= 清空）。
- `created_at` / `updated_at` 由服务端维护，回传的 `created_at` 会沿用。
- `expectedRevision` 与当前 `revision` 不符 → 409 `revision_conflict`；无文件时首次 GET 建库并落盘 `revision=1`。

## `PUT /pcb/presets` 参数

```json
{
  "expectedRevision": 0,
  "presets": [{ "id": "d-m0abcxyz", "name": "立创参考图", "path": "D:\\Pictures\\你的原图目录" }]
}
```

- `path` 必须是绝对路径（≤260 字符）；`name` 非空 ≤60 字符；`id` 可省略，服务端生成 `d-<base36 时间><随机 3 位>`。
- `expectedRevision` 从 0 起，无文件时任何 `expectedRevision: 0` 都通过；不符 → 409 `revision_conflict`。
- 返回的每条带 `exists`（`stat` 探测，离线盘 / 已删目录为 `false`）。

## `POST /pcb/import` 参数

无 JSON body，**body 直接是图片二进制**：

```
POST /pcb/import
Content-Type: image/png
X-PCB-Token: <token>
X-PCB-Filename: <encodeURIComponent(原文件名)>   # 可选
<bytes>
```

- 返回 `{ path, name, size }`，`path` 是落在 `stateDir/imports/<时间戳>_<安全文件名>` 的**绝对路径**，可直接当作 `POST /pcb/run` 的 `image`。
- 上限 20MB（超过 → 413 `too_large`）；空 body → 400；无 token → 403。
- 文件名只保留基名并清掉 Windows 非法字符，扩展名强制白名单（不在白名单内则按 `Content-Type` 回退，缺省 `.png`）；**永不覆盖**已有文件。
- 用途：桌面版会先用 `window.__DSH_HOST_PATHS__.pathFor(file)` 取原路径（零副本），只有浏览器形态 / 剪贴板截图这类拿不到本地路径的情况才走这里复制一份。

## `POST /pcb/open` 参数

```json
{ "path": "D:\\Pictures\\你的原图目录\\job_xxx\\01_x\\00_转换图.png", "select": true }
```

- 路径过路径守卫（不限定扩展名），不存在 → 404 `not_found`。
- `select: true` 且目标是文件 → 资源管理器选中该文件；目录或 `select: false` → 直接打开目录。
- 打开是「发射后不管」：返回 `{opened: true, path, select}` 只表示已发出请求（`select` 是实际是否选中，目录恒为 `false`），explorer 的退出码不参与判定。

## 工具

- `pcb_palettes`：`action=list|get|set`，`set` 需要 `slug/field/value`，可带 `expectedRevision`。
- `pcb_render`：`action=run|status|cancel|list`；`run` 参数同上，立即返回 jobId，用 `status` 轮询。

## 错误码

`bad_json` / `bad_request` 400、`bad_token` / `bad_origin` / `path_denied` 403、`not_found` 404、`method_not_allowed` 405、`body_too_large` 413、`revision_conflict` / `job_active` 409、`spawn_failed` / `internal` 500。
