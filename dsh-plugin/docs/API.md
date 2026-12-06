# API（/pcb/*）

所有响应是 `{ ok: true, value }` 或 `{ ok: false, error: { code, message } }`。

写请求（`PUT /pcb/palettes`、`POST /pcb/run`、`POST /pcb/jobs/:id/cancel`）必须带：

- `X-PCB-Token: <health.token>`（先 `GET /pcb/health`）
- `Content-Type: application/json`
- 若浏览器带 `Origin`，必须等于本机 webServer origin。

## 路由

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/pcb/health` | 服务 / 色号库 revision / ComfyUI / token |
| GET | `/pcb/palettes` | 色号库快照 |
| PUT | `/pcb/palettes` | `{slug, field, value, expectedRevision}` 或 `{palettes, expectedRevision}` |
| GET | `/pcb/prompt?palette=blue` | 默认提示词 |
| GET | `/pcb/workflows` | 工作流白名单节点 + 映射校验 |
| GET | `/pcb/gallery?kind=source\|generated\|final` | 图库索引 |
| GET | `/pcb/comfy` | ComfyUI 探活 |
| GET | `/pcb/file?path=...` | 图片字节（仅允许根目录内图片扩展名） |
| POST | `/pcb/run` | 创建任务，返回 `{jobId, status, outDir}` |
| GET | `/pcb/jobs` | 最近任务 |
| GET | `/pcb/jobs/:id` | 单任务 + 日志尾部 |
| POST | `/pcb/jobs/:id/cancel` | 取消 |

## `POST /pcb/run` 参数

```json
{
  "mode": "batch",          // batch | one
  "input": "D:\\Pictures\\二",
  "image": "",              // mode=one 时必填
  "start": 1,
  "count": 3,
  "palette": "blue",
  "palettes": { "3": "purple" },
  "reuse": false,
  "seed": 20261206,
  "maxPixels": 2000000,
  "prompt": "可选，覆盖提示词",
  "force": false            // 忽略幂等键
}
```

## 工具

- `pcb_palettes`：`action=list|get|set`，`set` 需要 `slug/field/value`，可带 `expectedRevision`。
- `pcb_render`：`action=run|status|cancel|list`；`run` 参数同上，立即返回 jobId，用 `status` 轮询。

## 错误码

`bad_json` 400、`bad_token` / `bad_origin` / `path_denied` 403、`not_found` 404、`method_not_allowed` 405、`body_too_large` 413、`revision_conflict` 409、`internal` 500。
