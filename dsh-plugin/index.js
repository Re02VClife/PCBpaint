/**
 * dsh-pcb-paint · Host 入口
 *
 * 装配顺序固定：config → services → routes/tools。
 * routes 与 tools 只调用 Service，不实现业务逻辑。
 */
import { randomBytes } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { resolveConfig } from './lib/config.js'
import { PythonRunner } from './lib/runtime/python-runner.js'
import { ComfyService } from './lib/services/comfy-service.js'
import { EditorService } from './lib/services/editor-service.js'
import { FsService } from './lib/services/fs-service.js'
import { GalleryService } from './lib/services/gallery-service.js'
import { ImportService } from './lib/services/import-service.js'
import { JobService } from './lib/services/job-service.js'
import { PaletteService } from './lib/services/palette-service.js'
import { PresetService } from './lib/services/preset-service.js'
import { PromptLibraryService } from './lib/services/prompt-library-service.js'
import { PromptService } from './lib/services/prompt-service.js'
import { RegionsService } from './lib/services/regions-service.js'
import { WorkflowService } from './lib/services/workflow-service.js'
import { PathGuard } from './lib/security/path-guard.js'
import { registerRoutes } from './lib/routes.js'
import { registerTools } from './lib/tools.js'

const HERE = dirname(fileURLToPath(import.meta.url))
const VERSION = JSON.parse(readFileSync(join(HERE, 'package.json'), 'utf8')).version

export function apply(ctx, rawConfig) {
  const config = resolveConfig(rawConfig)
  const paths = new PathGuard(config.allowRoots)
  const services = {
    config,
    version: VERSION,
    // CSRF token：/pcb/health 下发，所有写请求必须带 X-PCB-Token
    token: randomBytes(18).toString('hex'),
    clientProbe: null,
    paths,
    fs: new FsService({ paths, logger: ctx.logger }),
    palette: new PaletteService(config),
    prompt: new PromptService(config),
    // 用户自存的多套提示词 / 预设图库（与跑 Python 取默认值的 prompt 无关）
    promptLibrary: new PromptLibraryService(config),
    presets: new PresetService(config),
    workflow: new WorkflowService(config),
    gallery: new GalleryService({ config, paths }),
    imports: new ImportService(config),
    comfy: new ComfyService(config),
    regions: new RegionsService({ config, paths }),
    editor: new EditorService({ config, paths }),
    jobs: new JobService({ config, runner: new PythonRunner(config), logger: ctx.logger }),
  }

  // 启动恢复：running/queued 标为 interrupted，绝不自动重跑
  void services.jobs.init().catch((error) => ctx.logger?.warn?.(`pcb-paint: 任务恢复失败 ${error?.message ?? error}`))

  ctx.inject(['webServer'], (scope) => {
    const dispose = registerRoutes(scope, services)
    scope.effect(() => dispose, 'pcb-paint: /pcb routes')
    ctx.logger?.info?.(`pcb-paint ${VERSION} 已激活（/pcb/* 路由）`)
  })

  ctx.inject(['tools'], (scope) => {
    registerTools(scope, services)
    ctx.logger?.info?.('pcb-paint: 工具 pcb_palettes / pcb_render 已注册')
  })
}
