/** GalleryService：原图 / 生成图 / 成品三类资产的只读索引。 */
import { readdir, readFile, stat } from 'node:fs/promises'
import { join } from 'node:path'

import { PathDenied } from '../security/path-guard.js'

const IMAGE_EXT = ['.png', '.jpg', '.jpeg', '.webp', '.bmp', '.heic', '.heif']
export const FINAL_FILES = [
  '00_转换图.png',
  '01_分层_丝印.png',
  '02_分层_铜.png',
  '03_分层_露铜.png',
  '04_分层_基材.png',
]

/** 从 stateDir/jobs/<组件目录名>/job.json 里取这一组的原图路径。 */
async function readJobSource(jobsDir, dirName) {
  if (!jobsDir) return null
  try {
    const raw = await readFile(join(jobsDir, dirName, 'job.json'), 'utf8')
    const job = JSON.parse(raw)
    const hit = (job.items ?? []).find((it) => it && it.source)
    return hit?.source ?? null
  } catch {
    return null
  }
}

function isImage(name) {
  return IMAGE_EXT.some((ext) => name.toLowerCase().endsWith(ext))
}

async function listDir(dir, max = 200) {
  let entries = []
  try {
    entries = await readdir(dir, { withFileTypes: true })
  } catch {
    return []
  }
  const files = []
  for (const entry of entries) {
    if (!entry.isFile() || !isImage(entry.name)) continue
    const path = join(dir, entry.name)
    const info = await stat(path).catch(() => null)
    if (!info) continue
    files.push({ path, name: entry.name, size: info.size, mtime: info.mtimeMs })
    if (files.length >= max) break
  }
  return files.sort((a, b) => a.name.localeCompare(b.name))
}

export class GalleryService {
  constructor({ config, paths }) {
    this.config = config
    this.paths = paths
  }

  async list({ kind = 'source', dir = '' } = {}) {
    const base = dir || this.config.outputDir
    const resolved = await this.paths.check(base).catch(() => {
      throw new PathDenied(`图库目录不在允许范围内：${base}`)
    })
    if (kind === 'source') {
      return { kind, dir: this.config.inputDir, items: await listDir(this.config.inputDir) }
    }
    if (kind === 'generated') {
      const items = []
      const seen = new Set()
      const roots = [resolved]
      for (const jobDir of await safeDirs(resolved)) roots.push(jobDir)
      for (const root of roots) {
        const candidates = [root]
        for (const assetDir of await safeDirs(root)) candidates.push(assetDir)
        for (const dir of candidates) {
          if (seen.has(dir)) continue
          seen.add(dir)
          const generated = join(dir, '_work', 'generated.png')
          const info = await stat(generated).catch(() => null)
          if (info) {
            items.push({
              path: generated,
              name: `${dir.split(/[\\/]/).pop()}/generated.png`,
              size: info.size,
              mtime: info.mtimeMs,
            })
          }
        }
        if (items.length >= 200) break
      }
      return { kind, dir: resolved, items }
    }
    if (kind === 'final') {
      const groups = []
      const seen = new Set()
      const roots = [resolved]
      for (const jobDir of await safeDirs(resolved)) roots.push(jobDir)
      for (const root of roots) {
        const candidates = [root]
        for (const assetDir of await safeDirs(root)) candidates.push(assetDir)
        for (const dir of candidates) {
          if (seen.has(dir)) continue
          const files = []
          for (const name of FINAL_FILES) {
            const path = join(dir, name)
            const info = await stat(path).catch(() => null)
            if (info) files.push({ name, path, size: info.size, mtime: info.mtimeMs })
          }
          if (files.length >= 4) {
            seen.add(dir)
            const name = dir.split(/[\\/]/).pop()
            groups.push({
              dir,
              name,
              files,
              // 原图路径来自 job.json；取不到就是 null，前端会跳过这一格
              source: await readJobSource(this.config.jobsDir, name),
            })
          }
        }
        if (groups.length >= 100) break
      }
      return { kind, dir: resolved, groups }
    }
    throw new Error(`未知图库分类：${kind}`)
  }
}

async function safeDirs(dir) {
  try {
    const entries = await readdir(dir, { withFileTypes: true })
    return entries.filter((entry) => entry.isDirectory()).map((entry) => join(dir, entry.name))
  } catch {
    return []
  }
}
