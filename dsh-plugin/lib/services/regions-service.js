/**
 * RegionsService：五色识色后的「手动改板层映射」。
 *
 * 识色本身在 Python（pcb_paint.regions）里完成，结果随任务写进
 * `<outDir>/_work/color_regions.json`。这里只负责把 5 个色区 → 5 个板层角色的
 * mapping 交给 `pcb_paint remap` 重渲，不重新生图。
 */
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'

import { HttpError } from '../security/request-validator.js'

const execFileAsync = promisify(execFile)

function stderrSummary(error) {
  const raw = String(error?.stderr || error?.stdout || error?.message || error || '').trim()
  const lines = raw.split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
  return lines[lines.length - 1] ?? '重映射失败'
}

export class RegionsService {
  constructor({ config, paths }) {
    this.config = config
    this.paths = paths
  }

  async remap({ outDir, mapping } = {}) {
    const raw = String(outDir ?? '').trim()
    if (raw === '') throw new HttpError(400, 'bad_request', '缺少 outDir')
    if (!mapping || typeof mapping !== 'object' || Array.isArray(mapping)) {
      throw new HttpError(400, 'bad_request', 'mapping 必须是 {色区id: 板层角色} 对象')
    }
    const real = await this.paths.check(raw)
    let stdout
    try {
      const result = await execFileAsync(
        this.config.pythonExe,
        ['-m', 'pcb_paint', 'remap', real, '--mapping-json', JSON.stringify(mapping)],
        {
          cwd: this.config.projectDir,
          windowsHide: true,
          maxBuffer: 4 * 1024 * 1024,
          encoding: 'utf8',
          env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
        },
      )
      stdout = result.stdout
    } catch (error) {
      throw new HttpError(400, 'remap_failed', stderrSummary(error))
    }
    const text = String(stdout ?? '').trim()
    try {
      // Python 的 stdout 只有一行 JSON（错误信息在 stderr）
      return JSON.parse(text.split(/\r?\n/).filter(Boolean).slice(-1)[0] ?? '')
    } catch {
      throw new HttpError(500, 'remap_failed', '重映射返回了无法解析的结果')
    }
  }
}
