/** HTTP 路由层（/pcb 前缀）：只做方法/参数校验，业务全部转给 Service。 */
import { readFile, realpath, stat } from 'node:fs/promises'
import { extname } from 'node:path'

import { PathDenied } from './security/path-guard.js'
import { handleError, HttpError, ok, readJsonBody, readRawBody, requireMethod } from './security/request-validator.js'

const CONTENT_TYPES = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.bmp': 'image/bmp',
  '.heic': 'image/heic',
  '.heif': 'image/heif',
  '.json': 'application/json; charset=utf-8',
}

const IMAGE_EXT = ['.png', '.jpg', '.jpeg', '.webp', '.bmp', '.heic', '.heif']

async function sendFile(res, services, path) {
  let real
  try {
    real = await services.paths.check(path, { extensions: IMAGE_EXT })
  } catch (error) {
    // 单张原图可能来自允许根目录之外（文件选择器选的 D:\Pictures\ai\…）。
    // 只放行任务记录里真实出现过的 source / request.image，其他越界路径照旧 403。
    const knownSource = error instanceof PathDenied && services.jobs?.isKnownImagePath?.(path) === true
    if (!knownSource || !IMAGE_EXT.includes(extname(String(path)).toLowerCase())) throw error
    try {
      real = await realpath(path)
    } catch {
      throw new HttpError(404, 'not_found', '原图文件不存在')
    }
  }
  const info = await stat(real)
  if (!info.isFile()) throw new HttpError(404, 'not_a_file', '不是文件')
  if (info.size > 20 * 1024 * 1024) throw new HttpError(413, 'file_too_large', '文件超过 20MB')
  const bytes = await readFile(real)
  res.writeHead(200, {
    'content-type': CONTENT_TYPES[extname(real).toLowerCase()] ?? 'application/octet-stream',
    'content-length': info.size,
    'cache-control': 'private, max-age=60',
  })
  res.end(bytes)
}

function jobView(job) {
  return {
    id: job.id,
    status: job.status,
    mode: job.mode,
    outDir: job.outDir,
    createdAt: job.createdAt,
    startedAt: job.startedAt,
    finishedAt: job.finishedAt,
    stats: job.stats,
    items: job.items,
    error: job.error,
    request: {
      input: job.request?.input,
      image: job.request?.image,
      start: job.request?.start,
      count: job.request?.count,
      palette: job.request?.palette,
      seed: job.request?.seed,
    },
  }
}

async function dispatch(req, res, services, url, origin) {
  const path = url.pathname
  const method = req.method

  const assertWrite = () => {
    // 写操作：Origin 必须匹配本机 webServer；请求必须带 /pcb/health 下发的 token。
    const got = req.headers.origin
    if (got && origin && got !== origin) {
      throw new HttpError(403, 'bad_origin', `Origin 不匹配：${got}`)
    }
    const token = req.headers['x-pcb-token']
    if (!token || token !== services.token) {
      throw new HttpError(403, 'bad_token', '缺少或错误的 CSRF token（先 GET /pcb/health）')
    }
  }

  if (path === '/pcb/probe') {
    // 客户端模块加载自检：浏览器端 apply 时打一次，用来确认 client bundle 是否真的加载
    if (!requireMethod(req, res, ['GET'])) return
    services.clientProbe = Date.now()
    ok(res, { ok: true })
    return
  }

  if (path === '/pcb/health') {
    if (!requireMethod(req, res, ['GET'])) return
    const palette = await services.palette.read()
    ok(res, {
      service: 'pcb-paint',
      stage: 'P4',
      token: services.token,
      clientProbe: services.clientProbe ?? null,
      paletteRevision: palette.revision,
      comfy: await services.comfy.health(),
      config: {
        projectDir: services.config.projectDir,
        inputDir: services.config.inputDir,
        outputDir: services.config.outputDir,
        comfyUrl: services.config.comfyUrl,
        stateDir: services.config.stateDir,
      },
    })
    return
  }

  if (path === '/pcb/palettes') {
    if (method === 'GET') {
      ok(res, await services.palette.read())
      return
    }
    if (method === 'PUT') {
      assertWrite()
      const body = await readJsonBody(req, services.config.requestBodyLimitBytes)
      let snapshot
      if (Array.isArray(body.palettes)) {
        snapshot = await services.palette.save({ palettes: body.palettes, expectedRevision: body.expectedRevision })
      } else if (typeof body.enabled === 'boolean') {
        snapshot = await services.palette.setEnabled({
          slug: body.slug, field: body.field, enabled: body.enabled, expectedRevision: body.expectedRevision,
        })
      } else {
        snapshot = await services.palette.setColor({
          slug: body.slug, field: body.field, value: body.value, expectedRevision: body.expectedRevision,
        })
      }
      services.prompt.invalidate()
      ok(res, snapshot)
      return
    }
    requireMethod(req, res, ['GET', 'PUT'])
    return
  }

  if (path === '/pcb/prompt') {
    if (!requireMethod(req, res, ['GET'])) return
    const slug = url.searchParams.get('palette') ?? 'blue'
    ok(res, { palette: slug, prompt: await services.prompt.get(slug) })
    return
  }

  // 用户自存的多套提示词（与上面「取色系默认提示词」是两回事）
  if (path === '/pcb/prompts') {
    if (method === 'GET') {
      ok(res, await services.promptLibrary.read())
      return
    }
    if (method === 'PUT') {
      assertWrite()
      const body = await readJsonBody(req, services.config.requestBodyLimitBytes)
      ok(res, await services.promptLibrary.save({
        prompts: body.prompts,
        expectedRevision: body.expectedRevision,
      }))
      return
    }
    requireMethod(req, res, ['GET', 'PUT'])
    return
  }

  if (path === '/pcb/presets') {
    if (method === 'GET') {
      ok(res, await services.presets.read())
      return
    }
    if (method === 'PUT') {
      assertWrite()
      const body = await readJsonBody(req, services.config.requestBodyLimitBytes)
      ok(res, await services.presets.save({
        presets: body.presets,
        expectedRevision: body.expectedRevision,
      }))
      return
    }
    requireMethod(req, res, ['GET', 'PUT'])
    return
  }

  if (path === '/pcb/workflows') {
    if (!requireMethod(req, res, ['GET'])) return
    ok(res, await services.workflow.list())
    return
  }

  if (path === '/pcb/gallery') {
    if (!requireMethod(req, res, ['GET'])) return
    ok(res, await services.gallery.list({
      kind: url.searchParams.get('kind') ?? 'source',
      dir: url.searchParams.get('dir') ?? '',
    }))
    return
  }

  if (path === '/pcb/comfy') {
    if (!requireMethod(req, res, ['GET'])) return
    ok(res, await services.comfy.health())
    return
  }

  if (path === '/pcb/file') {
    if (!requireMethod(req, res, ['GET'])) return
    const target = url.searchParams.get('path')
    if (!target) throw new HttpError(400, 'bad_request', '缺少 path')
    await sendFile(res, services, target)
    return
  }

  if (path === '/pcb/open') {
    // 在资源管理器中打开/选中；发射后不管，返回值只表示「已发出打开请求」
    if (!requireMethod(req, res, ['POST'])) return
    assertWrite()
    const body = await readJsonBody(req, services.config.requestBodyLimitBytes)
    ok(res, await services.fs.openInExplorer({ path: body.path, select: body.select === true }))
    return
  }

  if (path === '/pcb/import') {
    // 浏览器 / 剪贴板截图没有本地路径时，把图片字节送过来落盘，返回绝对路径
    if (!requireMethod(req, res, ['POST'])) return
    assertWrite()
    const bytes = await readRawBody(req, 20 * 1024 * 1024)
    let filename = ''
    try {
      filename = decodeURIComponent(String(req.headers['x-pcb-filename'] ?? ''))
    } catch {
      filename = ''
    }
    ok(res, await services.imports.save({
      bytes,
      filename,
      mime: String(req.headers['content-type'] ?? ''),
    }))
    return
  }

  if (path === '/pcb/run') {
    if (!requireMethod(req, res, ['POST'])) return
    assertWrite()
    const body = await readJsonBody(req, services.config.requestBodyLimitBytes)
    const { job, reused } = await services.jobs.create(body)
    ok(res, { jobId: job.id, status: job.status, outDir: job.outDir, reused, stats: job.stats, items: job.items })
    return
  }

  if (path === '/pcb/remap') {
    if (!requireMethod(req, res, ['POST'])) return
    assertWrite()
    const body = await readJsonBody(req, services.config.requestBodyLimitBytes)
    const result = await services.regions.remap({ outDir: body.outDir, mapping: body.mapping })
    const updatedJobs = await services.jobs.updateItemByOutDir(result.out_dir ?? body.outDir, {
      color_regions: result.color_regions,
      coverage: result.coverage,
      fragments: result.fragments,
      fragment_notice: result.fragment_notice,
    })
    ok(res, { ...result, updatedJobs })
    return
  }

  if (path === '/pcb/edit') {
    if (method === 'GET') {
      const result = await services.editor.get({ outDir: url.searchParams.get('outDir') ?? '' })
      // 打开编辑器即视为切换到编辑模式：把 bindings 回写到任务条目，旧的 1:1 映射编辑器会自动收起
      await services.jobs.updateItemByOutDir(result.out_dir, { color_regions: result.color_regions })
      ok(res, result)
      return
    }
    if (method === 'PUT') {
      assertWrite()
      const body = await readJsonBody(req, services.config.requestBodyLimitBytes)
      const result = await services.editor.apply({
        outDir: body.outDir, bindings: body.bindings, strokes: body.strokes, transitions: body.transitions,
        palette: body.palette,
      })
      const updatedJobs = await services.jobs.updateItemByOutDir(result.out_dir, {
        color_regions: result.color_regions,
        coverage: result.coverage,
        fragments: result.fragments,
      })
      ok(res, { ...result, updatedJobs })
      return
    }
    requireMethod(req, res, ['GET', 'PUT'])
    return
  }

  if (path === '/pcb/edit/suggest') {
    if (!requireMethod(req, res, ['POST'])) return
    assertWrite()
    const body = await readJsonBody(req, services.config.requestBodyLimitBytes)
    const result = await services.editor.suggest({ outDir: body.outDir, band: body.band, limit: body.limit })
    const updatedJobs = await services.jobs.updateItemByOutDir(result.out_dir, {
      color_regions: result.color_regions,
      coverage: result.coverage,
      fragments: result.fragments,
    })
    ok(res, { ...result, updatedJobs })
    return
  }

  if (path === '/pcb/jobs') {
    if (!requireMethod(req, res, ['GET'])) return
    ok(res, { jobs: services.jobs.list().map(jobView) })
    return
  }

  const cancelMatch = path.match(/^\/pcb\/jobs\/([^/]+)\/cancel$/)
  if (cancelMatch) {
    if (!requireMethod(req, res, ['POST'])) return
    assertWrite()
    const job = await services.jobs.cancel(decodeURIComponent(cancelMatch[1]))
    ok(res, jobView(job))
    return
  }

  const jobMatch = path.match(/^\/pcb\/jobs\/([^/]+)$/)
  if (jobMatch) {
    if (!requireMethod(req, res, ['GET', 'DELETE'])) return
    const jobId = decodeURIComponent(jobMatch[1])
    if (method === 'DELETE') {
      assertWrite()
      // ?purge=1|true 表示连产物目录一起删（服务端还会校验 outDir 必须是 outputDir/<id>）
      const purge = ['1', 'true'].includes(String(url.searchParams.get('purge') ?? '').toLowerCase())
      ok(res, await services.jobs.remove(jobId, { purge }))
      return
    }
    const job = services.jobs.get(jobId)
    if (!job) throw new HttpError(404, 'not_found', '任务不存在')
    ok(res, { ...jobView(job), logTail: await services.jobs.logTail(job.id, 40) })
    return
  }

  throw new HttpError(404, 'not_found', `未知路由：${path}`)
}

/**
 * 注册 /pcb 前缀路由。
 * @param {import('@deepseek-ai/cordis').Context} scope
 * @param {object} services
 */
export function registerRoutes(scope, services) {
  let origin = ''
  try {
    origin = scope.webServer.getOrigin?.() ?? ''
  } catch {
    origin = ''
  }
  const dispose = scope.webServer.register({
    kind: 'prefix',
    path: '/pcb',
    handler: (req, res) => {
      const url = new URL(req.url ?? '/', 'http://127.0.0.1')
      dispatch(req, res, services, url, origin).catch((error) => handleError(res, error))
    },
  })
  return () => dispose()
}
