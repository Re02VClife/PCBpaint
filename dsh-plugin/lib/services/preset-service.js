/**
 * PresetService：预设图库 —— 只是收藏的目录路径，不搬文件、不改原图目录。
 *
 * 与提示词库不同，无文件时**不落盘**：GET 返回 { revision: 0, presets: [] }。
 * read() 给每条补 exists（stat 探测），离线盘 / 已删目录标 false 由 UI 置灰。
 */
import { stat } from 'node:fs/promises'
import { isAbsolute, join } from 'node:path'

import { HttpError } from '../security/request-validator.js'
import { readJson, writeJsonAtomic } from '../storage.js'

const ID_RE = /^[A-Za-z0-9_-]{1,64}$/
const NAME_MAX = 60
const PATH_MAX = 260

function now() {
  return new Date().toISOString()
}

/** d-<base36 时间><随机 3 位>：时间部分保证大体有序，随机位防同一毫秒撞车。 */
function newId() {
  const rand = Math.random().toString(36).slice(2, 5).padEnd(3, '0')
  return `d-${Date.now().toString(36)}${rand}`
}

function normalizePreset(item, usedIds) {
  if (!item || typeof item !== 'object' || Array.isArray(item)) {
    throw new HttpError(400, 'bad_request', '预设条目必须是对象')
  }
  const name = String(item.name ?? '').trim()
  if (name === '') throw new HttpError(400, 'bad_request', '预设的 name 不能为空')
  if ([...name].length > NAME_MAX) throw new HttpError(400, 'bad_request', `预设 name 超过 ${NAME_MAX} 字符：${name}`)
  const path = String(item.path ?? '').trim()
  if (path === '') throw new HttpError(400, 'bad_request', `预设 ${name} 缺少 path`)
  if (!isAbsolute(path)) throw new HttpError(400, 'bad_request', `预设路径必须是绝对路径：${path}`)
  if (path.length > PATH_MAX) throw new HttpError(400, 'bad_request', `预设路径超过 ${PATH_MAX} 字符：${path}`)
  let id = String(item.id ?? '').trim()
  if (id === '') {
    do {
      id = newId()
    } while (usedIds.has(id))
  } else if (!ID_RE.test(id)) {
    throw new HttpError(400, 'bad_request', `预设 id 非法：${id}`)
  }
  return { id, name, path }
}

/** 给每条补 exists（不抛错：探测失败就算不存在）。 */
async function withExists(presets) {
  return Promise.all(presets.map(async (preset) => ({
    ...preset,
    exists: await stat(preset.path).then(() => true).catch(() => false),
  })))
}

export class PresetService {
  constructor(config) {
    this.file = join(config.stateDir, 'presets.json')
  }

  /** 读快照；无文件返回 revision 0 + 空表，且不落盘。 */
  async read() {
    const raw = await readJson(this.file)
    if (!raw) return { revision: 0, presets: [] }
    const list = Array.isArray(raw.presets) ? raw.presets : []
    const presets = list
      .filter((p) => p && typeof p === 'object' && String(p.id ?? '') !== '')
      .map((p) => ({ id: String(p.id), name: String(p.name ?? ''), path: String(p.path ?? '') }))
      .filter((p) => p.path !== '')
    return { revision: Number(raw.revision ?? 0), presets: await withExists(presets) }
  }

  /** 整体替换（允许空数组 = 清空），带 revision 乐观锁。 */
  async save({ presets, expectedRevision } = {}) {
    if (!Array.isArray(presets)) throw new HttpError(400, 'bad_request', 'presets 必须是数组')
    const current = await this.read()
    if (expectedRevision !== undefined && Number(expectedRevision) !== current.revision) {
      throw new HttpError(409, 'revision_conflict', `预设图库已被修改（当前 revision=${current.revision}）`)
    }
    const usedIds = new Set()
    const normalized = presets.map((item) => {
      const preset = normalizePreset(item, usedIds)
      if (usedIds.has(preset.id)) throw new HttpError(400, 'bad_request', `预设 id 重复：${preset.id}`)
      usedIds.add(preset.id)
      return preset
    })
    const snapshot = {
      schema_version: 1,
      revision: current.revision + 1,
      updated_at: now(),
      presets: normalized,
    }
    await writeJsonAtomic(this.file, snapshot)
    return { revision: snapshot.revision, presets: await withExists(normalized) }
  }
}
