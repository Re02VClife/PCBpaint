# 命令 / 路由 / 落盘速查

> 2026-12-21 从 `AGENTS.md` §9 移交。接口字段以 `dsh-plugin/docs/API.md` 为准。

## `pcb_art` 命令

`init` `status` `doctor` `source` `analyze` `prompt` `preview` `approve-preview` `layers`
`approve-layers` `projects` `to-eda` `audit-gerber` `measure` `gates` `risks` `eda`

## `pcb_paint` 命令

`one <图> -p <slug> -o <目录>` ｜ `batch -i <目录> -o <目录> --start --count --palettes --default-palette`
｜ `art <图> -o <目录>` ｜ `remap <目录> --mapping-json '{"c1":"silk",...}'`
｜ `palettes list|show|set|add|remove|preview|prompt`
｜ `edit-state <目录>` ｜ `edit-apply <目录> --request-file <json>` ｜ `edit-suggest <目录> [--band N --limit N]`

## `/pcb/*` 路由

`probe` `health` `palettes`(GET/PUT) `prompt` `prompts`(GET/PUT) `presets`(GET/PUT) `workflows`
`gallery` `comfy` `file` `open`(POST) `import`(POST) `run`(POST) `remap`(POST) `edit`(GET/PUT) `edit/suggest`(POST) `jobs` `jobs/:id`(GET/DELETE) `jobs/:id/cancel`

> `DELETE /pcb/jobs/:id?purge=1` 是软删记录（可选连产物一起删，服务端只允许删 `outputDir/<id>` 这一层）；
> 运行中的任务返回 409 `job_active`。`POST /pcb/open` 调资源管理器打开/选中，
> 文件一律只「选中」不「执行」，且刻意不套 `allowRoots`（预设图库是任意本地目录）。
> `POST /pcb/import` 的 body 是图片二进制（不是 JSON），落盘到 `stateDir/imports/`。
> `/pcb/file` 对任务记录里的 `item.source` / `request.image` 额外放行（见 `docs/EDITOR.md`）。

## 落盘结构

```
projects/<name>/           source/ prompts/ previews/ final/ layers/ eda/ reports/ project_state.json
<palette outputDir>/<job_id>/<NN>_<stem>/
  00_转换图.png 01_分层_丝印.png 02_分层_铜.png 03_分层_露铜.png 04_分层_基材.png
  _work/{generated.png,fitted.png,prompt.md,color_regions.json,layers/}
  编辑后：_work/editor/{state.json,base_labels.png,labels.png}（generated.png 不变；旧 layers/*.svg / layer_manifest.json 删除）
stateDir/jobs/<job_id>/   job.json  events.jsonl  stdout.log  stderr.log
stateDir/imports/         <时间戳>_<原文件名>   （浏览器形态 / 剪贴板截图的兜底副本）
stateDir/prompts.json     用户自存的多套提示词
stateDir/presets.json     收藏的固定图库目录
```
