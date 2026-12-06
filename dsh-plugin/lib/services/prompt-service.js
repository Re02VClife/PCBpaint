/** PromptService：提示词的唯一来源（Python CLI），按色号缓存。 */
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'

const execFileAsync = promisify(execFile)

export class PromptService {
  constructor(config) {
    this.config = config
    this.cache = new Map()
  }

  async get(slug) {
    if (this.cache.has(slug)) return this.cache.get(slug)
    const { stdout } = await execFileAsync(
      this.config.pythonExe,
      ['-m', 'pcb_paint', 'palettes', 'prompt', slug],
      { cwd: this.config.projectDir, windowsHide: true, maxBuffer: 2 * 1024 * 1024, encoding: 'utf8' },
    )
    const text = stdout.trim()
    this.cache.set(slug, text)
    return text
  }

  invalidate() {
    this.cache.clear()
  }
}
