# 排错

## DSH 主进程崩溃（fatal load failure）

2026-12-07 发生过一次：`JobService._onEvent` 并发写 `job.json`，Windows 上 `rename` 报 `EPERM`，未捕获的 promise rejection 被 Electron 主进程当成 fatal。

修复：

- `_persist` / `_onEvent` 按 job 串行化（promise 链）；
- `writeJsonAtomic` 对 `rename` 重试 5 次（40–200ms）；
- `_pump` / `_onEvent` / `init` 的所有 fire-and-forget 都 `.catch`，单任务失败只标 `failed`。

**原则：插件里任何 `void asyncFn()` 都必须 `.catch`。**

## ComfyUI 离线

面板底部显示「ComfyUI 离线」，`/pcb/health` 的 `comfy.online=false`。

```powershell
Start-Process 'E:\comfyui\ComfyUI\.venv\Scripts\python.exe' `
  -ArgumentList 'main.py','--vram-headroom','1','--output-directory','E:\comfyui\pics' `
  -WorkingDirectory 'E:\comfyui\ComfyUI' -WindowStyle Hidden
```

（实际输出目录以你的启动脚本为准。）

## 写请求 403

- `bad_token`：先 `GET /pcb/health` 拿 `token`，再带 `X-PCB-Token`；插件重载后 token 会变。
- `bad_origin`：用浏览器访问，或去掉脚本里的 `Origin` 头。

## 任务一直是 interrupted

DSH 重启时 `running` / `queued` 会被标为 `interrupted`（不自动重跑）。检查：

```powershell
Get-Content "D:\Pictures\二\_PCB成品\.pcb_paint\jobs\<job_id>\job.json"
Get-Content "D:\Pictures\二\_PCB成品\.pcb_paint\jobs\<job_id>\stderr.log" -Tail 40
```

确认 Python / ComfyUI 正常后，用同样参数重新提交（或带 `force: true` 忽略幂等键）。

## 色号冲突 409

UI 与 CLI 同时改色号库时，`revision` 不匹配会 409。UI 会自动重载；CLI 重新读取后再改。

## 面板空白

1. 确认 bundle 已启用：Settings → Plugins 里 `dsh-pcb-paint`。
2. 刷新页面（客户端模块在页面加载时注册）。
3. 打开开发者工具看 `slot entry crashed`：若组件抛错，该槽位会留空。
