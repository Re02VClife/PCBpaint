# 安全

## 边界

- `/pcb/*` 只注册在 DSH 的 webServer 上；默认回环。**回环不等于可信**：路由层自己做 Origin / CSRF / 路径 / 大小校验。
- 插件不读其他插件的 DOM、样式或状态；客户端只通过 `/pcb/*` 与本插件通信。

## CSRF

- 插件激活时生成随机 token（`randomBytes(18)`），`GET /pcb/health` 下发。
- 所有写请求要求 `X-PCB-Token`；缺失或不匹配 → `403 bad_token`。
- 请求带 `Origin` 时必须等于 `webServer.getOrigin()`；否则 `403 bad_origin`。
- body 上限 1 MiB（`requestBodyLimitBytes`），只接受 JSON。

## 路径

`PathGuard`：

1. 绝对化并 `realpath`；
2. 按路径分隔符判断是否位于 `allowRoots`（不是字符串前缀）；
3. 已存在路径 `lstat` 拒绝符号链接；
4. 不存在路径先解析父目录；
5. 可选扩展名白名单（图片：png/jpg/jpeg/webp/bmp/heic/heif）；
6. 输出目录要求不存在或为空。

`/pcb/file` 只返回通过上述校验的图片，单文件 ≤ 20 MiB。

例外（2026-12-21）：单张生成可从文件选择器选 `allowRoots` 之外的原图（例如 `D:\Pictures\ai\…`）。
`JobService.isKnownImagePath()` 只对当前任务记录里真实出现过的 `item.source` / `request.image` 放行
`/pcb/file`，并要求图片扩展名 + 真实文件存在；用于运行记录与成品图库的原图缩略图。
其他越界路径（哪怕同目录）仍返回 403；不放宽 `allowRoots`，也不把目录加入图库扫描范围。

## 工作流

- 只输出白名单字段：节点 id / class_type / title / seed / steps / resolution / prompt 等。
- 不返回模型绝对路径、自定义节点内部配置、任意文件路径。
- 运行前校验 node_mapping 的节点是否存在；映射无效时 `/pcb/run` 仍允许，但 UI 标红。

## 任务

- 每个任务独立输出目录；非空目录默认拒绝（`--no-overwrite`）。
- 任务记录与事件落盘，重启不自动重跑。
- 子进程取消走 `taskkill /T /F`（Windows 进程树）。

## 已知限制

- `Origin` 校验只在浏览器带 Origin 时生效；命令行/脚本请求靠 token。
- `api/file`（DSH 内置图片接口）不受本插件路径守卫约束；本插件 UI 用 `/pcb/file`。
- token 在插件重载后轮换，已打开页面会在下一次 health 轮询后恢复。
