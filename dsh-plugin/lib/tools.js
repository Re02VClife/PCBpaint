/** 模型工具层：只做参数校验与转发，业务在 Service。 */
import { FIELDS } from './services/palette-service.js'

const PALETTES_OUTPUT = {
  type: 'object',
  additionalProperties: true,
  properties: {
    revision: { type: 'integer' },
    palettes: { type: 'array', items: { type: 'object', additionalProperties: true } },
  },
  required: ['revision', 'palettes'],
}

const JOB_OUTPUT = {
  type: 'object',
  additionalProperties: true,
  properties: {
    jobId: { type: 'string' },
    status: { type: 'string' },
    outDir: { type: 'string' },
    reused: { type: 'boolean' },
    stats: { type: 'object', additionalProperties: true },
    items: { type: 'array', items: { type: 'object', additionalProperties: true } },
  },
  required: ['jobId', 'status'],
}

function errorMessage(error) {
  return `${error?.name ?? 'Error'}: ${error?.message ?? String(error)}`
}

export function registerTools(ctx, services) {
  ctx.tools.register({
    name: 'pcb_palettes',
    description:
      '读取 / 修改 PCB 色号库（与 python -m pcb_paint 共用 palettes/pcb_colors.json）。'
      + '五个语义位：substrate 基材、copper 裸铜、copper_mask 铺铜阻焊、mask 阻焊（无铜区）、silk 丝印。'
      + '修改用 action=set + slug + field + value（#RRGGBB）；expectedRevision 用于并发保护，冲突时返回 409 语义。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: { type: 'string', enum: ['list', 'get', 'set'] },
        slug: { type: 'string', description: '色系 slug，如 blue' },
        field: { type: 'string', enum: FIELDS },
        value: { type: 'string', description: '#RRGGBB' },
        expectedRevision: { type: 'integer', description: '上一次读到的 revision' },
      },
      required: ['action'],
    },
    timeoutMs: 30_000,
    output: {
      schema: PALETTES_OUTPUT,
      render: (_args, value) => [{
        type: 'text',
        text: `色号库 revision ${value.revision}，共 ${value.palettes.length} 个色系。`,
      }],
    },
    async execute(args) {
      const palette = services.palette
      if (args.action === 'list') return palette.read()
      if (args.action === 'get') {
        const snapshot = await palette.read()
        const found = snapshot.palettes.find((p) => p.slug === args.slug)
        if (!found) throw new Error(`色系不存在：${args.slug}`)
        return { revision: snapshot.revision, palettes: [found] }
      }
      if (args.action === 'set') {
        if (!args.slug || !args.field || !args.value) throw new Error('set 需要 slug/field/value')
        return palette.setColor({
          slug: args.slug, field: args.field, value: args.value, expectedRevision: args.expectedRevision,
        })
      }
      throw new Error(`未知 action：${args.action}`)
    },
  })

  ctx.tools.register({
    name: 'pcb_render',
    description:
      '批量把插画转成 PCB 艺术画：每张图 5 个 PNG（00_转换图 + 01/02/03/04 分层），尺寸跟随原图。'
      + '默认提示词是自由五色（只限定 5 色，不限色号），生成后自动识别 5 个色区并匹配板层角色；'
      + '映射结果在任务 items[].color_regions，可在 UI「运行记录」里手动调整（POST /pcb/remap）。'
      + 'action=run 启动任务（异步，立即返回 jobId），action=status 查询进度，action=cancel 取消。'
      + '任务落盘在 stateDir/jobs/<jobId>，输出在 outputDir/<jobId>/<NN>_<stem>；同参数重复调用会命中幂等键、不会重复跑。'
      + '需要 ComfyUI 在线（http://127.0.0.1:8188）；单张约 40 秒。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: { type: 'string', enum: ['run', 'status', 'cancel', 'list'] },
        jobId: { type: 'string' },
        mode: { type: 'string', enum: ['batch', 'one'], description: 'run 时必填' },
        input: { type: 'string', description: '批量：原图目录' },
        image: { type: 'string', description: '单张：图片路径' },
        start: { type: 'integer', description: '批量起始序号（按文件名排序，1 起）' },
        count: { type: 'integer', description: '批量张数' },
        palette: { type: 'string', description: '成品色号库 slug（只决定成品渲染颜色）' },
        palettes: { type: 'object', additionalProperties: { type: 'string' }, description: '按序号的色系覆盖，如 {"3":"blue"}' },
        prompt: { type: 'string', description: '覆盖提示词（可选）' },
        reuse: { type: 'boolean', description: '复用已有生成稿' },
        seed: { type: 'integer' },
        maxPixels: { type: 'integer', description: '生成总像素，默认 2000000' },
        force: { type: 'boolean', description: '忽略幂等键，强制新任务' },
      },
      required: ['action'],
    },
    timeoutMs: 30_000,
    output: {
      schema: JOB_OUTPUT,
      render: (_args, value) => [{
        type: 'text',
        text: `任务 ${value.jobId}：${value.status}${value.outDir ? `，输出 ${value.outDir}` : ''}`
          + (value.stats ? `（成功 ${value.stats.succeeded ?? 0}/${value.stats.total ?? 0}）` : ''),
      }],
    },
    isConcurrencySafe: () => true,
    async execute(args) {
      try {
        if (args.action === 'run') {
          if (args.mode !== 'one' && args.mode !== 'batch') throw new Error('run 需要 mode=one|batch')
          if (args.mode === 'one' && !args.image) throw new Error('单张模式需要 image')
          const { job, reused } = await services.jobs.create(args)
          return { jobId: job.id, status: job.status, outDir: job.outDir, reused, stats: job.stats, items: job.items }
        }
        if (args.action === 'status') {
          if (!args.jobId) throw new Error('status 需要 jobId')
          const job = services.jobs.get(args.jobId)
          if (!job) throw new Error(`任务不存在：${args.jobId}`)
          return { jobId: job.id, status: job.status, outDir: job.outDir, stats: job.stats, items: job.items }
        }
        if (args.action === 'cancel') {
          if (!args.jobId) throw new Error('cancel 需要 jobId')
          const job = await services.jobs.cancel(args.jobId)
          return { jobId: job.id, status: job.status, outDir: job.outDir, stats: job.stats }
        }
        if (args.action === 'list') {
          const jobs = services.jobs.list()
          return {
            jobId: jobs[0]?.id ?? 'none',
            status: `${jobs.length} 个任务`,
            items: jobs.map((j) => ({ id: j.id, status: j.status, mode: j.mode, createdAt: j.createdAt })),
          }
        }
        throw new Error(`未知 action：${args.action}`)
      } catch (error) {
        throw new Error(errorMessage(error))
      }
    },
  })
}
