/** JobService：持久化任务、幂等、独立输出目录、取消、重启恢复。 */
import { createHash, randomBytes } from 'node:crypto'
import { mkdir, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'

import { HttpError } from '../security/request-validator.js'
import { appendJsonLine, appendTextLimited, readJson, writeJsonAtomic } from '../storage.js'

const TERMINAL = new Set(['done', 'failed', 'canceled', 'interrupted'])
const LOG_LIMIT = 2 * 1024 * 1024
const KEEP_JOBS = 50
// 2026-12-18：默认提示词改成自由五色，产物多了 color_regions / 5 张 PNG。
// 2026-12-21：默认提示词换成「平涂风格」共性版本。
// 加进幂等键，避免新提交命中旧提示词 / 旧链路的已完成任务而不真跑。
const PIPELINE_REVISION = 'flat-anime-v2'

function nowIso() {
  return new Date().toISOString()
}

function stamp() {
  const d = new Date()
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
}

function hash(value) {
  return createHash('sha256').update(JSON.stringify(value)).digest('hex').slice(0, 32)
}

function planString(palettes) {
  if (!palettes || typeof palettes !== 'object') return ''
  return Object.entries(palettes)
    .filter(([key]) => /^\d+$/.test(String(key)))
    .map(([key, value]) => `${key}:${value}`)
    .join(',')
}

export class JobService {
  constructor({ config, runner, logger }) {
    this.config = config
    this.runner = runner
    this.logger = logger
    this.jobs = new Map()
    this.queue = []
    this.active = new Set()
    this.handles = new Map()
    this.writeChains = new Map()
    this.eventChains = new Map()
  }

  async init() {
    await mkdir(this.config.jobsDir, { recursive: true })
    let entries = []
    try {
      entries = await readdir(this.config.jobsDir, { withFileTypes: true })
    } catch {
      return
    }
    const loaded = []
    for (const entry of entries) {
      if (!entry.isDirectory()) continue
      const file = join(this.config.jobsDir, entry.name, 'job.json')
      const job = await readJson(file).catch(() => undefined)
      if (!job || !job.id) continue
      if (job.status === 'running' || job.status === 'queued' || job.status === 'cancel_requested') {
        job.status = 'interrupted'
        job.finishedAt = nowIso()
        job.updatedAt = job.finishedAt
        job.error = job.error ?? '进程在 DSH 重启前未结束'
        await writeJsonAtomic(file, job)
      }
      loaded.push(job)
    }
    loaded.sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)))
    for (const job of loaded.slice(0, KEEP_JOBS)) this.jobs.set(job.id, job)
    this.logger?.info?.(`pcb-paint: 已恢复 ${this.jobs.size} 条任务记录`)
  }

  _newId() {
    return `job_${stamp()}_${randomBytes(3).toString('hex')}`
  }

  _normalize(request) {
    const start = Math.max(1, Number(request.start ?? 1) || 1)
    const count = Math.max(1, Number(request.count ?? 1) || 1)
    return {
      mode: request.mode === 'one' ? 'one' : 'batch',
      image: request.image ? String(request.image) : '',
      input: String(request.input ?? this.config.inputDir),
      start,
      count,
      palette: String(request.palette ?? 'blue'),
      palettes: request.palettes && typeof request.palettes === 'object' ? request.palettes : {},
      reuse: Boolean(request.reuse),
      skipGenerate: Boolean(request.skipGenerate),
      seed: Number.isFinite(Number(request.seed)) ? Number(request.seed) : 20261206,
      maxPixels: Number.isFinite(Number(request.maxPixels)) && Number(request.maxPixels) > 0
        ? Number(request.maxPixels) : null,
      prompt: typeof request.prompt === 'string' && request.prompt.trim() !== '' ? request.prompt : null,
      force: Boolean(request.force),
    }
  }

  _key(request, paletteStamp = '') {
    const { force: _force, ...rest } = request
    return hash({
      ...rest,
      palettePath: this.config.palettePath,
      // 勾选框 / 色号改动后必须重新生成；只带路径会让相同请求命中旧色卡的已完成任务
      paletteStamp,
      pipeline: PIPELINE_REVISION,
    })
  }

  async _paletteStamp() {
    try {
      const raw = await readFile(this.config.palettePath, 'utf8')
      return createHash('sha256').update(raw).digest('hex').slice(0, 16)
    } catch {
      return ''
    }
  }

  _persist(job) {
    // Windows 上并发 rename 同一文件会 EPERM；每个 job 串行写盘。
    const previous = this.writeChains.get(job.id) ?? Promise.resolve()
    const next = previous.catch(() => {}).then(async () => {
      job.updatedAt = nowIso()
      await writeJsonAtomic(join(this.config.jobsDir, job.id, 'job.json'), job)
      this.jobs.set(job.id, job)
    }).catch((error) => {
      this.logger?.warn?.(`pcb-paint: 写任务记录失败 ${job.id}: ${error?.message ?? error}`)
    })
    this.writeChains.set(job.id, next)
    return next
  }

  async _event(job, event) {
    await appendJsonLine(join(this.config.jobsDir, job.id, 'events.jsonl'), event)
  }

  async findByIdempotency(key) {
    for (const job of this.jobs.values()) {
      if (job.idempotencyKey === key && !job.force) {
        if (job.status === 'queued' || job.status === 'running' || job.status === 'done' || job.status === 'cancel_requested') {
          return job
        }
      }
    }
    return undefined
  }

  /** 创建（或命中幂等键返回已有）任务并排队。 */
  async create(rawRequest) {
    const request = this._normalize(rawRequest)
    const key = this._key(request, await this._paletteStamp())
    // force=true 时跳过幂等查重，强制创建新任务
    const existing = request.force ? undefined : await this.findByIdempotency(key)
    if (existing) {
      this.logger?.info?.(`pcb-paint: 幂等命中 ${existing.id}`)
      return { job: existing, reused: true }
    }

    const id = this._newId()
    const jobDir = join(this.config.jobsDir, id)
    const outDir = join(this.config.outputDir, id)
    await mkdir(jobDir, { recursive: true })
    await mkdir(outDir, { recursive: true })

    const job = {
      id,
      idempotencyKey: key,
      status: 'queued',
      mode: request.mode,
      request,
      outDir,
      createdAt: nowIso(),
      updatedAt: nowIso(),
      startedAt: null,
      finishedAt: null,
      pid: null,
      items: [],
      stats: { total: 0, succeeded: 0, failed: 0 },
      error: null,
      logTail: [],
    }
    await this._persist(job)
    await this._event(job, {
      version: 1, job_id: id, sequence: 0, timestamp: nowIso(), event: 'job_queued', request,
    })
    this.queue.push(id)
    void this._pump().catch((error) => {
      this.logger?.warn?.(`pcb-paint: 任务队列异常：${error?.message ?? error}`)
    })
    return { job, reused: false }
  }

  async _pump() {
    while (this.active.size < this.config.maxConcurrentJobs && this.queue.length > 0) {
      const id = this.queue.shift()
      const job = this.jobs.get(id)
      if (!job || job.status !== 'queued') continue
      try {
        await this._start(job)
      } catch (error) {
        // 单个任务失败不能把插件（进而把 DSH 主进程）带崩
        this.logger?.warn?.(`pcb-paint: 任务启动失败 ${id}: ${error?.message ?? error}`)
        job.status = 'failed'
        job.error = `任务启动失败：${error?.message ?? error}`
        job.finishedAt = nowIso()
        await this._persist(job)
        this.active.delete(job.id)
        this.handles.delete(job.id)
      }
    }
  }

  _args(job) {
    const request = job.request
    const common = ['--jsonl', '--job-id', job.id]
    if (request.prompt) common.push('--prompt-file', join(this.config.jobsDir, job.id, 'prompt.md'))
    if (request.maxPixels) common.push('--max-pixels', String(request.maxPixels))
    if (request.reuse) common.push('--reuse')
    if (request.skipGenerate) common.push('--skip-generate')
    common.push('--no-overwrite')

    if (request.mode === 'one') {
      return ['one', request.image, '-p', request.palette, '-o', job.outDir, ...common]
    }
    const plan = planString(request.palettes)
    return [
      'batch', '-i', request.input, '-o', job.outDir,
      '--start', String(request.start), '--count', String(request.count),
      '--palettes', plan, '--default-palette', request.palette,
      ...common,
    ]
  }

  async _start(job) {
    this.active.add(job.id)
    job.status = 'running'
    job.startedAt = nowIso()
    await this._persist(job)
    await this._event(job, {
      version: 1, job_id: job.id, sequence: 0, timestamp: nowIso(), event: 'job_started',
      total: job.request.mode === 'one' ? 1 : job.request.count,
    })

    if (job.request.prompt) {
      await writeFile(join(this.config.jobsDir, job.id, 'prompt.md'), job.request.prompt, 'utf8')
    }

    const stdoutPath = join(this.config.jobsDir, job.id, 'stdout.log')
    const stderrPath = join(this.config.jobsDir, job.id, 'stderr.log')

    const handle = this.runner.start({
      jobId: job.id,
      args: this._args(job),
      onEvent: (event) => { void this._onEvent(job, event) },
      onLog: (line) => {
        job.logTail.push(line)
        if (job.logTail.length > 200) job.logTail.shift()
        void appendTextLimited(stdoutPath, line + '\n', LOG_LIMIT)
      },
      onStderr: (line) => {
        void appendTextLimited(stderrPath, line + '\n', LOG_LIMIT)
      },
    })
    this.handles.set(job.id, handle)
    job.pid = handle.child?.pid ?? null
    await this._persist(job)

    const code = await handle.done
    this.handles.delete(job.id)
    this.active.delete(job.id)

    const canceled = job.status === 'cancel_requested'
    if (canceled) {
      job.status = 'canceled'
    } else if (code === 0) {
      job.status = 'done'
    } else {
      job.status = 'failed'
      job.error = job.error ?? `Python 退出码 ${code}`
    }
    job.finishedAt = nowIso()
    await this._hydrateFromResults(job)
    await this._persist(job)
    await this._event(job, {
      version: 1, job_id: job.id, sequence: 0, timestamp: nowIso(),
      event: canceled ? 'job_canceled' : job.status === 'done' ? 'job_done' : 'job_failed',
      stats: job.stats, error: job.error,
    })
    void this._pump().catch((error) => {
      this.logger?.warn?.(`pcb-paint: 任务队列异常：${error?.message ?? error}`)
    })
  }

  _onEvent(job, event) {
    // 事件按到达顺序串行处理：先写 events.jsonl，再更新 job.json。
    const previous = this.eventChains.get(job.id) ?? Promise.resolve()
    const next = previous.catch(() => {}).then(async () => {
      await this._event(job, event)
      const item = event.item
      switch (event.event) {
        case 'item_started':
          if (item) this._upsertItem(job, item.index, { state: 'running', source: item.source })
          break
        case 'item_done':
          if (item) {
            this._upsertItem(job, item.index, {
              state: 'done',
              source: item.source,
              outDir: item.out_dir,
              coverage: item.coverage,
              fragments: item.fragments,
              color_regions: item.color_regions ?? null,
              elapsed_s: item.elapsed_s,
            })
          }
          break
        case 'item_failed':
          if (item) {
            this._upsertItem(job, item.index, { state: 'failed', source: item.source, error: item.error })
          }
          break
        case 'job_done':
          job.stats = { total: event.total ?? job.stats.total, succeeded: event.succeeded ?? 0, failed: event.failed ?? 0 }
          break
        default:
          break
      }
      this._recount(job)
      await this._persist(job)
    }).catch((error) => {
      this.logger?.warn?.(`pcb-paint: 处理事件失败 ${job.id}: ${error?.message ?? error}`)
    })
    this.eventChains.set(job.id, next)
    return next
  }

  _upsertItem(job, index, patch) {
    const found = job.items.find((it) => it.index === index)
    if (found) Object.assign(found, patch)
    else job.items.push({ index, state: 'pending', source: '', outDir: '', error: null, ...patch })
    job.items.sort((a, b) => a.index - b.index)
  }

  _recount(job) {
    const done = job.items.filter((it) => it.state === 'done').length
    const failed = job.items.filter((it) => it.state === 'failed').length
    job.stats = { total: job.items.length, succeeded: done, failed }
  }

  async _hydrateFromResults(job) {
    const results = await readJson(join(job.outDir, 'results.json')).catch(() => undefined)
    if (!Array.isArray(results)) return
    for (const item of results) {
      if (!item || typeof item.index !== 'number') continue
      this._upsertItem(job, item.index, {
        state: item.ok ? 'done' : 'failed',
        source: item.source,
        outDir: item.out_dir,
        coverage: item.coverage,
        fragments: item.fragments,
        color_regions: item.color_regions ?? null,
        error: item.error ?? null,
      })
    }
    this._recount(job)
  }

  async cancel(jobId) {
    const job = this.jobs.get(jobId)
    if (!job) throw new Error(`任务不存在：${jobId}`)
    if (TERMINAL.has(job.status)) return job
    if (job.status === 'queued') {
      this.queue = this.queue.filter((id) => id !== jobId)
      job.status = 'canceled'
      job.finishedAt = nowIso()
      await this._persist(job)
      await this._event(job, {
        version: 1, job_id: job.id, sequence: 0, timestamp: nowIso(), event: 'job_canceled',
      })
      return job
    }
    job.status = 'cancel_requested'
    await this._persist(job)
    await this.handles.get(jobId)?.cancel()
    return job
  }

  /** 手动改五色映射后，把 Python 重渲的指标写回引用该输出目录的任务条目。 */
  async updateItemByOutDir(outDir, patch) {
    const target = resolve(String(outDir ?? ''))
    const same = (a, b) => (process.platform === 'win32' ? a.toLowerCase() === b.toLowerCase() : a === b)
    const changed = []
    for (const job of this.jobs.values()) {
      let touched = false
      for (const item of job.items ?? []) {
        if (!item?.outDir) continue
        let current = ''
        try { current = resolve(String(item.outDir)) } catch { continue }
        if (!same(current, target)) continue
        Object.assign(item, patch)
        touched = true
      }
      if (touched) {
        await this._persist(job)
        changed.push(job.id)
      }
    }
    return changed
  }

  get(jobId) {
    return this.jobs.get(jobId)
  }

  list({ limit = 20 } = {}) {
    return [...this.jobs.values()]
      .sort((a, b) => String(b.createdAt).localeCompare(String(a.createdAt)))
      .slice(0, limit)
  }

  /**
   * 单张生成可选择允许根目录之外的原图（如 D:\Pictures\ai）。
   * /pcb/file 只对任务记录里真实出现过的 source / request.image 放行，
   * 避免为了显示原图把整个盘或任意目录加入 allowRoots。
   */
  isKnownImagePath(path) {
    const want = String(path ?? '').trim()
    if (!want) return false
    const normalize = (p) => {
      try {
        const resolved = resolve(String(p))
        return process.platform === 'win32' ? resolved.toLowerCase() : resolved
      } catch {
        return ''
      }
    }
    const target = normalize(want)
    if (!target) return false
    for (const job of this.jobs.values()) {
      if (job.request?.image && normalize(job.request.image) === target) return true
      for (const item of job.items ?? []) {
        if (item?.source && normalize(item.source) === target) return true
      }
    }
    return false
  }

  /** 任务日志尾部。 */
  async logTail(jobId, lines = 50) {
    const job = this.jobs.get(jobId)
    if (!job) return []
    try {
      const text = await readFile(join(this.config.jobsDir, jobId, 'stdout.log'), 'utf8')
      return text.trim().split(/\r?\n/).slice(-lines)
    } catch {
      return job.logTail.slice(-lines)
    }
  }

  /**
   * 删除任务记录；purge=true 时连产物目录一起删。
   * 运行中的任务必须先取消 —— 直接删会让还在跑的进程把记录写回来。
   */
  async remove(jobId, { purge = false } = {}) {
    // jobId 来自 URL / 工具参数，先挡住 ../ 穿越再拼路径
    if (!/^[A-Za-z0-9_-]{1,128}$/.test(String(jobId ?? ''))) {
      throw new HttpError(400, 'bad_request', `任务 id 非法：${jobId}`)
    }
    const job = this.jobs.get(jobId)
    if (!job) throw new HttpError(404, 'not_found', '任务不存在')
    if (job.status === 'queued' || job.status === 'running' || job.status === 'cancel_requested') {
      throw new HttpError(409, 'job_active', '任务仍在运行，先取消再删除')
    }
    // 先等挂着的写盘结束，否则删完目录会再被写回来
    for (const chain of [this.writeChains.get(jobId), this.eventChains.get(jobId)]) {
      if (chain) await chain.catch(() => {})
    }
    // 必须同时从内存里删：/pcb/jobs 读的是 this.jobs，只删目录会留下幽灵记录
    this.jobs.delete(jobId)
    this.queue = this.queue.filter((id) => id !== jobId)
    this.writeChains.delete(jobId)
    this.eventChains.delete(jobId)
    await rm(join(this.config.jobsDir, jobId), { recursive: true, force: true })

    let purged = false
    const productDir = join(this.config.outputDir, jobId)
    // 只允许删 outputDir/<jobId> 这一层：绝不删 outputDir 本身或更上层
    if (purge && job.outDir && resolve(job.outDir) === resolve(productDir)) {
      await rm(resolve(productDir), { recursive: true, force: true })
      purged = true
    }
    return { id: jobId, removed: true, purged }
  }
}
