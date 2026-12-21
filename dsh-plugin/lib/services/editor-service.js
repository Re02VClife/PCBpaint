/**
 * EditorService：生成后的图像编辑模块（色卡一对多绑定 / 柳叶笔改色块 / 灰度波点过渡）。
 *
 * 真正的图像运算在 pcb_paint.editor：这里只负责把编辑状态交给 Python
 *   python -m pcb_paint edit-state <outDir>
 *   python -m pcb_paint edit-apply <outDir> --request-file <tmp.json>
 *   python -m pcb_paint edit-suggest <outDir> --band N --limit N
 * 并解析 stdout 最后一行 JSON。Python 不重新生图，只重渲成品 PNG。
 */
import { execFile } from 'node:child_process'
import { mkdir, rm, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { promisify } from 'node:util'

import { HttpError } from '../security/request-validator.js'

const execFileAsync = promisify(execFile)

function stderrSummary(error) {
  const raw = String(error?.stderr || error?.stdout || error?.message || error || '').trim()
  const lines = raw.split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
  return lines[lines.length - 1] ?? '图像编辑失败'
}

function parseResult(stdout) {
  const lines = String(stdout ?? '').split(/\r?\n/).filter(Boolean)
  try {
    return JSON.parse(lines[lines.length - 1] ?? '')
  } catch {
    throw new HttpError(500, 'edit_failed', '图像编辑返回了无法解析的结果')
  }
}

export class EditorService {
  constructor({ config, paths }) {
    this.config = config
    this.paths = paths
  }

  async _outDir(outDir) {
    const raw = String(outDir ?? '').trim()
    if (raw === '') throw new HttpError(400, 'bad_request', '缺少 outDir')
    try {
      return await this.paths.check(raw)
    } catch (error) {
      if (error?.status === 403) throw error
      throw new HttpError(400, 'bad_request', `outDir 不可用：${error?.message ?? error}`)
    }
  }

  async _exec(args) {
    try {
      const result = await execFileAsync(this.config.pythonExe, ['-m', 'pcb_paint', ...args], {
        cwd: this.config.projectDir,
        windowsHide: true,
        maxBuffer: 32 * 1024 * 1024,
        encoding: 'utf8',
        env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
      })
      return parseResult(result.stdout)
    } catch (error) {
      if (error instanceof HttpError) throw error
      throw new HttpError(400, 'edit_failed', stderrSummary(error))
    }
  }

  async get({ outDir } = {}) {
    const real = await this._outDir(outDir)
    return this._exec(['edit-state', real])
  }

  async apply({ outDir, bindings, strokes, transitions, palette } = {}) {
    const real = await this._outDir(outDir)
    const editorDir = join(real, '_work', 'editor')
    await mkdir(editorDir, { recursive: true })
    const tmp = join(editorDir, `request-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}.json`)
    const payload = { bindings, strokes: strokes ?? [], transitions: transitions ?? [] }
    if (palette !== undefined && palette !== null && String(palette).trim() !== '') payload.palette = String(palette).trim()
    await writeFile(tmp, JSON.stringify(payload), 'utf8')
    try {
      return await this._exec(['edit-apply', real, '--request-file', tmp])
    } finally {
      await rm(tmp, { force: true }).catch(() => {})
    }
  }

  async suggest({ outDir, band, limit } = {}) {
    const real = await this._outDir(outDir)
    const args = ['edit-suggest', real]
    if (band !== undefined && band !== null && Number.isFinite(Number(band))) args.push('--band', String(Math.round(Number(band))))
    if (limit !== undefined && limit !== null && Number.isFinite(Number(limit))) args.push('--limit', String(Math.round(Number(limit))))
    return this._exec(args)
  }
}
