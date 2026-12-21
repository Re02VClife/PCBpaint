# 图像编辑模块（维护参考）

> 2026-12-21 从 `AGENTS.md` §5.4.1 移交。用户用法见 `README.md` §6.8；HTTP 字段见
> `dsh-plugin/docs/API.md`。这里只记改代码要用的数据模型与算法。

## 入口与调用链

- 「运行记录」成功作品任务行右上角的 `✎ 编辑`（`data-pcb-edit-quick`），或选中任务后详情底部
  `✎ 图像编辑`；全屏弹窗在 `dsh-plugin/client.js` 的 `ImageEditor`。
- `GET /pcb/edit?outDir=…` / `PUT /pcb/edit` / `POST /pcb/edit/suggest` → `EditorService`
  → CLI `pcb_paint edit-state | edit-apply --request-file | edit-suggest` → `pcb_paint/editor.py`。
- 测试：`tests/test_editor.py`（初始化 / 空改 == 原图、一对多、柳叶笔 / 圆头笔 / 擦除、自动建议、
  灰度波点、参数变化、warning、推断、切换色系）。

## 状态与文件

- 状态在 `<out>/_work/editor/`：`state.json`（`version/revision/updated_at/bindings/strokes/transitions`）、
  `base_labels.png`（从当前 `_work/layers` 蒙版 + mapping 还原的基线色区图，RGB = 色区 hex）、
  `labels.png`（当前）。
- `generated.png` 永远不动；首次 `GET /pcb/edit` 只建立状态和这两个 PNG，不改成品。
- 每次 `apply_editor` 都从 `base_labels.png` 重放；撤销 = 去掉最后一笔再重放。
- 手工编辑后删除 `_work/layers/layer_manifest.json` 与 `*.svg`（旧制造矢量已失效）；本模块**只重渲
  PNG 预览，不重出制造终稿**。`run_one` 重新分层时会清掉旧 `_work/editor/`。

## 绑定

- `bindings` 是 `{c1: [role,...]}`，不限唯一、不限个数（一个色区可绑多层，多个色区可同层；全空拒绝）。
- 角色蒙版 = 绑到该角色的所有色区标签并集。`color_regions.bindings` + `editor:true` 表示已进入编辑模式；
  `ColorMapEditor` 看到 `bindings` 自动收起。`mapping` 保留旧 1:1 记录只为兼容；`remap_one` 看到
  `_work/editor/state.json` 会拒绝再走旧映射。UI「恢复自动匹配的一对一绑定」用 `snapshot.defaultBindings`。
- UI 是两列节点图：`[data-pcb-source-node="c1"]` 在左，`[data-pcb-role-node="silk"]` 在右，端口是
  `[data-pcb-port="from:c1"]` / `[data-pcb-port="to:silk"]`，已连接线是 `[data-pcb-wire="c1:silk"]`
  （`<path>` 的透明宽 hit stroke 可点，点击走 `toggleBinding` 断开；从源端口 pointerdown 拖到角色节点
  走 `connectBinding` 新增）。SVG 线用 `wireGeometry` 测量端口坐标画贝塞尔；网格层
  `pointer-events:none`，只有节点和端口 `auto`，别让整层挡住线。

## 笔画

- `strokes[] = {id, tool:'leaf'|'round'|'erase', region?, points:[[x,y]...], size}`（像素坐标，`size` = 笔宽）。
- 柳叶笔只用首尾两点画 `sin(πt)^0.7` 梭形；圆头笔折线 + 圆帽；`erase` 用 `base_labels` 恢复。
- 每次 `apply_editor` 从头重放，所以顺序敏感；撤销只需去掉最后一笔。

## 波点过渡

`transitions[] = {id, name, enabled, fromRole, toRole, polygons:[[[x,y],...]], dotSize, pitch, angle, gradient, source?, fromRegion?, toRegion?, band?}`。

1. 对当前两个角色蒙版算 `cv2.distanceTransform`，`s = dA - dB`；在 mask 内按 1%/99% 分位归一化成 `t`。
   再 `tc = clip((t - 0.5) * gradient + 0.5)`。
2. 比较两个交接层 palette 色的 sRGB 相对亮度：深色 = 墨点、浅色 = 底；目标混合灰度
   `ga*(1-tc)+gb*tc`，深色覆盖率 `cov = (亮 - 混合)/(亮 - 深)`，`cov ** (1/dotSize)`。
3. 旋转点阵坐标 `u = (x cosθ + y sinθ)/pitch`（v 正交），阈值场
   `field = (cos2πu + cos2πv + 2)/4`；`field < cov` 为墨点。mask 内先清空所有角色，再把墨点写入
   深色角色、其余写入浅色角色。
4. 角色停用、或框内没有同时覆盖两层 ⇒ 跳过该过渡区并写入 `warnings`。
5. `suggest_transitions` 不再存多边形。`source:"auto-boundary"` 的过渡只存 `fromRegion` / `toRegion` +
   `band`（半宽 px，默认 `max(3, round(short_side * 0.008))`），`_apply_transitions` 每次从当前 labels 调
   `_auto_band_mask` 算**真实栅格细带**。该函数对 `dilate(A,k) & dilate(B,k)` 的连通域只留面积
   ≥0.015% 的小斑块，总面积约 ≤3.5%（若只有一个略大的紧凑连通域，可放宽到 ≤5%）；**不要再用
   `findContours(RETR_EXTERNAL)` + 多边形填充**——带孔洞的环形带会被填满整个内部，曾把 69.6% 的画面变成网点。
   默认最多 6 组，跳过已建议 pair；没有新局部边界时不添加并写 warning。
6. 自动过渡的 `fromRole` / `toRole` 不是用户固定值：`_normalize_transitions` 每次按当前
   `bindings` + `fromRegion/toRegion` 的 `_visible_role` 重算（同一个区绑多角色时按 `_PAINT_ORDER` 取可见者）。
   旧版带 `polygons` 或旧角色的 automatic state 由 `editor_snapshot` 检测并自动 `apply_editor` 迁移一次
   （revision +1）。`band` 在上限内可调；手动矩形才用 `polygons`、`fromRole/toRole` 与 `_infer_role_pair`。

## 视图与 PCB 色系

- 大图上方 `data-pcb-editor-view="labels|preview"`：`labels` 是色块编辑画布；`preview` 是只读
  `00_转换图.png`（随 `revision` 重载，切回色块编辑或点工具恢复画布）。
- 右侧 `data-pcb-editor-palette` 下拉来自 `GET /pcb/palettes`。`PUT /pcb/edit` 带可选 `palette: slug` →
  `apply_editor` 用 `PaletteLibrary.load().get(slug)` 重渲，并把 `palette_snapshot` 写回
  `_work/color_regions.json` 的 `palette`（不改 bindings / strokes / labels）；未知 slug 抛 `EditorError`。
  不传 `palette` 的普通编辑沿用当前快照。

## 模型标过渡

- `client.js` 的 `TRANSITION_PROMPT_APPEND` 只在勾选「让模型标出过渡区」时追加到本次生成 `prompt` 末尾。
  `form.markTransitions` 不发给 `/pcb/run`；append 后的 `prompt` 随请求进入幂等键。
- 提示只是生成引导，真正进入图层的过渡区仍靠编辑器「自动建议 / 矩形」圈定。

## 原图显示

- 单张文件选择器可给任务 `request.image` / `item.source` 传 `allowRoots` 外的绝对路径；`sendFile` 在
  `PathGuard` 拒绝后仅放行 `JobService.isKnownImagePath(path)` 为真的路径（仍需图片扩展名、`realpath`
  后存在），其他越界路径保持 403。
- 这样成品图库中原图缩略图、运行记录详情不会因 `D:\Pictures\ai\…` 越界而裂图。
