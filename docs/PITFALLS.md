# 已知陷阱（血泪，按踩到概率排序）

> 2026-12-21 从 `AGENTS.md` §8 移交。改相关代码前按需查阅。

1. **别再给品牌色块写死 `color:#fff`**：深色主题 brand 是近白 `#F9FAFB`，写死白字 = 1.045:1 空白条。
   2026-12-09 起主 CTA 走 `C.primary(brandOn)` 自动算对比色（实测 18.07:1）。
   新增品牌色块请复用同一个 `brandOn`，并且记住**变量读 `<body>`**——
   读 `:root` 会拿到空串、静默退回白字，症状和"没修"一模一样。
2. **批量任务全失败仍记 `done`**：`cmd_batch` 不因单张失败退非零，job 状态是 green「已完成」+ 红条；
   还会被幂等键锁住，修好 ComfyUI 也重跑不了。单张失败则是 `failed`，两者终态不一致。
3. **CLI 与文件不一致**：`pcb_paint palettes list` 固定 12 套（默认集含 `orange`），文件/UI 是 11 套
   （`orange` 已从 JSON 删除）。CLI 任意 `set` 会把 `orange` 注回文件。改色号库优先走 UI/HTTP，或先修
   `PaletteLibrary.load()`（存在文件时应完全以文件为准，而不是在默认 11 套上覆盖）。
4. **`/pcb/*` 没有会话认证**：不带 cookie 可读 health（含 CSRF token）/palettes/jobs/gallery/file；
   服务同时监听局域网地址，且不校验 Host。公网隧道可达性未实测，但路由层确实无鉴权。
5. **图库色系筛选会吞掉数字目录**：`paletteOf()` 只匹配 `job_\d+_\d+_[0-9a-f]+`，22 个 `01_…22_…`
   目录被过滤成 0 组，UI 显示"暂无作品"。原图/生成图分类下这个筛选是装饰。
6. **空目录被当成当前目录**：`input` 传空串时 `String("" ?? default)` 不会回退，Python `Path("") == "."`，
   会去扫 `D:\vscode\PCBpaint`。
7. **EDA 有两套通道**：`doctor` 检查的是 **easyeda-agent daemon**（60832，要窗口连上）；
   真正写板走 **EdaBridge / Run API Gateway**（4962x 自动发现）。doctor 的 `connector_missing`
   不等于写板不可用，别据此改 `eda_bridge.py`。
8. **DSH 重启会换端口**：不要写死 `127.0.0.1:57131`；用 `$env:DSH_WEB_URL` 或 `dsh web` 打印的 URL。
   重启后插件内存里的 job 记录会清空（`/pcb/jobs` 从 20 条回到磁盘的 5 条），这是正常的。
9. **`/pcb/jobs` 有内存态**：删掉 `stateDir/jobs/<id>` 后接口仍会返回该任务（幽灵数据），重启才消失。
10. **`projects/` 不进 git**：`.gitignore` 里是 `projects/*`。不要 `git add -f` 产物；要归档就打包到 `docs/` 或发布页。
11. **写文件用 read/write 工具**，不要 `Set-Content` 改 `config.yaml` / `pcb_colors.json`（CRLF + 编码会炸）。
    Git 警告 `LF will be replaced by CRLF` 是仓库既有状态，不要顺手批量转换换行符。
12. **`window.prompt()` 在 DSH Desktop 里不弹窗，直接返回 `null`**：Electron 不实现 prompt 的 UI，
    DSH 的 `main.js` / `preload-app.cjs` 也没有重写它。所以 `if (!name) return` 会**静默退出**，
    表现为"按钮点了没反应"（2026-12-09 用户报「提示词管理无法写入」就是这个）。
    **取名一律用内联输入框**（提示词弹层底部、色系「新增」展开行都是这么做的）。
    `alert` / `confirm` 在 Electron 里有原生实现，但本插件也刻意不用：任务删除用行内确认条，不用 confirm。
    ⚠️ 这个坑**在浏览器里测不出来**（Edge/Chromium 有 prompt），验收必须注入
    `window.prompt = () => null` 模拟 Electron，见 `.test-out/qa_electron_write.py`。
13. **`.test-out/` 已进 .gitignore**（约 60 MB 截图与测试脚手架）：`git add -A` 前仍要 `git status --short` 扫一眼，
    新增类似产物目录时同步补 `.gitignore`，否则一次 `add -A` 就会把它们推上 GitHub。
    另：跑 e2e 会真实读写 `palettes/pcb_colors.json` / `prompts.json` / `presets.json`，
    收尾要还原（色号库是 git 跟踪文件，`git checkout -- palettes/pcb_colors.json` 即可复位 revision）。
14. **旧产物没有五色映射**：2026-12-18 前的任务 / `projects/` 产物没有 `_work/color_regions.json`，
    `/pcb/remap` 会报错，前端也不显示「五色 → 板层」入口（只有新链路任务才有 `color_regions`）。
    旧任务要走新流程必须重新生成（或 `reuse` 重跑会补识色，但旧 pytest 里的 4 PNG 断言要改成 5 张）。
15. **`/pcb/file` 单张原图可能越界**（2026-12-21 起已修复）：单张文件选择器可把 `allowRoots` 外的绝对路径
    写进 `job.request.image` / `item.source`。`sendFile` 在 `PathGuard` 拒绝后只放行
    `JobService.isKnownImagePath(path)` 为真的路径（仍需图片扩展名、`realpath` 后存在）；
    其他越界路径保持 403，不放宽 `allowRoots`。
16. **`pcb_paint` 提示词与文档逐字一致**：`docs/style-prompts/平涂风格.md` 的共性提示词代码块必须与
    `pcb_paint/palette.py` 的 `FREE_COLOR_PROMPT` 一致（`tests/test_pcb_paint.py` 锁住）；改默认提示词
    还要把 `JobService.PIPELINE_REVISION` 升一版，否则同参数会命中旧幂等键不真跑。
17. **自动边界过渡不要用多边形填充环形带**：`cv2.findContours(..., RETR_EXTERNAL)` 丢掉内孔，再把 contour
    填成 polygon 会把带圈住的整个内部涂满；自动建议也不该把所有相邻边界 dilate 后全用，复杂插画上能覆盖
    约 57% 的画面（2026-12-21 用户实测成「糊成一坨」）。现在自动过渡只存 `fromRegion/toRegion/band`，
    每次用 `_auto_band_mask` 取真实细带并限制局部连通域总面积；交接角色随当前 bindings 动态派生，
    旧 state 会在 `editor_snapshot` 自动迁移。改这块先读 `docs/EDITOR.md`「波点过渡」并跑
    `tests/test_editor.py`（含多对一 bindings / 旧 state 迁移用例）。
