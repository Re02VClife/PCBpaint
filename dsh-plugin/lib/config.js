/** 配置解析：所有路径在这里解析成唯一绝对路径，插件内不再二次拼接。 */
import { isAbsolute, join, normalize, resolve } from 'node:path'

// 兜底默认值：只在 cordis.patch.yml 没给该字段时生效。
// 都基于当前工作目录推导，不含任何机器专属路径——换机器不用改这里，改 patch 那一层。
const CWD = process.cwd()
const IS_WIN = process.platform === 'win32'

const DEFAULTS = {
  pythonExe: join(CWD, '.venv', IS_WIN ? 'Scripts' : 'bin', IS_WIN ? 'python.exe' : 'python'),
  projectDir: CWD,
  inputDir: join(CWD, 'samples'),
  outputDir: join(CWD, 'out'),
  comfyUrl: 'http://127.0.0.1:8188',
  allowRoots: [],
  stateDir: '',
  maxConcurrentJobs: 1,
  requestBodyLimitBytes: 1_048_576,
}

/**
 * 合并配置并解析派生路径。
 * @param {Record<string, unknown>} raw - cordis.patch.yml 的 config。
 */
export function resolveConfig(raw) {
  const merged = { ...DEFAULTS, ...(raw ?? {}) }
  const projectDir = resolve(String(merged.projectDir))
  const inputDir = resolve(String(merged.inputDir))
  const outputDir = resolve(String(merged.outputDir))
  const stateDir = merged.stateDir ? resolve(String(merged.stateDir)) : join(outputDir, '.pcb_paint')
  const allowRoots = (Array.isArray(merged.allowRoots) && merged.allowRoots.length > 0
    ? merged.allowRoots
    : [inputDir, projectDir, outputDir]
  ).map((p) => resolve(String(p)))

  return {
    ...merged,
    projectDir,
    inputDir,
    outputDir,
    stateDir,
    allowRoots,
    palettePath: join(projectDir, 'palettes', 'pcb_colors.json'),
    workflowsDir: join(projectDir, 'workflows'),
    jobsDir: join(stateDir, 'jobs'),
    maxConcurrentJobs: Math.max(1, Number(merged.maxConcurrentJobs) || 1),
  }
}

/** 把任意路径规范成绝对路径（不做存在性检查，路径守卫负责）。 */
export function absolute(path) {
  return normalize(resolve(String(path)))
}

export { isAbsolute, join }
