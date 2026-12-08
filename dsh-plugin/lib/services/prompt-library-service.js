/**
 * PromptLibraryService：用户自存的多套提示词（全局一库，每条可选标注适用色系）。
 *
 * ⚠️ 与 prompt-service.js 的 PromptService 是两件事：
 *    PromptService 跑 Python CLI 取「色系默认提示词」，路由 GET /pcb/prompt 不动；
 *    本服务只负责 stateDir/prompts.json 的读写，路由 /pcb/prompts。
 */
import { join } from 'node:path'

import { HttpError } from '../security/request-validator.js'
import { readJson, writeJsonAtomic } from '../storage.js'

const ID_RE = /^[A-Za-z0-9_-]{1,64}$/
const PALETTE_RE = /^[a-z0-9][a-z0-9_-]*$/
const NAME_MAX = 80
const TEXT_MAX = 20000

function now() {
  return new Date().toISOString()
}

/** 按字符（而不是 UTF-16 码元）数长度，中文/emoji 都算 1 个。 */
function charLength(value) {
  return [...String(value)].length
}

/** 校验并规范化一条提示词；previous 用于沿用 created_at。 */
function normalizePrompt(item, previous, stamp) {
  if (!item || typeof item !== 'object' || Array.isArray(item)) {
    throw new HttpError(400, 'bad_request', '提示词条目必须是对象')
  }
  const id = String(item.id ?? '').trim()
  if (!ID_RE.test(id)) throw new HttpError(400, 'bad_request', `提示词 id 非法：${id || '(空)'}`)
  const name = String(item.name ?? '').trim()
  if (name === '') throw new HttpError(400, 'bad_request', `提示词 ${id} 的 name 不能为空`)
  if (charLength(name) > NAME_MAX) {
    throw new HttpError(400, 'bad_request', `提示词 ${id} 的 name 超过 ${NAME_MAX} 字符`)
  }
  const text = String(item.text ?? '')
  if (text.trim() === '') throw new HttpError(400, 'bad_request', `提示词 ${id} 的 text 不能为空`)
  if (charLength(text) > TEXT_MAX) {
    throw new HttpError(400, 'bad_request', `提示词 ${id} 的 text 超过 ${TEXT_MAX} 字符`)
  }
  const palette = String(item.palette ?? '').trim()
  if (palette !== '' && !PALETTE_RE.test(palette)) {
    throw new HttpError(400, 'bad_request', `提示词 ${id} 的色系标签非法：${palette}`)
  }
  const created = typeof item.created_at === 'string' && item.created_at !== ''
    ? item.created_at
    : (previous?.created_at ?? stamp)
  return { id, name, palette, text, created_at: created, updated_at: stamp }
}

/** 读盘得到的条目只做宽松规整，坏数据不至于让 GET 直接 500。 */
function viewPrompt(item) {
  return {
    id: String(item.id),
    name: String(item.name ?? ''),
    palette: String(item.palette ?? ''),
    text: String(item.text ?? ''),
    created_at: String(item.created_at ?? ''),
    updated_at: String(item.updated_at ?? ''),
  }
}

export class PromptLibraryService {
  constructor(config) {
    this.file = join(config.stateDir, 'prompts.json')
  }

  /** 读快照；无文件时按契约落盘 revision=1（与「预设」不同，提示词库首次 GET 要建库）。 */
  async read() {
    const raw = await readJson(this.file)
    if (!raw) {
      const snapshot = { schema_version: 1, revision: 1, updated_at: now(), prompts: [] }
      await writeJsonAtomic(this.file, snapshot)
      return { revision: snapshot.revision, updatedAt: snapshot.updated_at, prompts: [] }
    }
    const list = Array.isArray(raw.prompts) ? raw.prompts : []
    return {
      revision: Number(raw.revision ?? 0),
      updatedAt: String(raw.updated_at ?? ''),
      prompts: list
        .filter((p) => p && typeof p === 'object' && ID_RE.test(String(p.id ?? '')))
        .map(viewPrompt),
    }
  }

  /** 整体替换（新增/改名/删除都走它），带 revision 乐观锁。 */
  async save({ prompts, expectedRevision } = {}) {
    if (!Array.isArray(prompts)) throw new HttpError(400, 'bad_request', 'prompts 必须是数组')
    const current = await this.read()
    if (expectedRevision !== undefined && Number(expectedRevision) !== current.revision) {
      throw new HttpError(409, 'revision_conflict', `提示词库已被修改（当前 revision=${current.revision}）`)
    }
    const previous = new Map(current.prompts.map((p) => [p.id, p]))
    const stamp = now()
    const normalized = prompts.map((item) => normalizePrompt(item, previous.get(String(item?.id ?? '').trim()), stamp))
    const seen = new Set()
    for (const prompt of normalized) {
      if (seen.has(prompt.id)) throw new HttpError(400, 'bad_request', `提示词 id 重复：${prompt.id}`)
      seen.add(prompt.id)
    }
    const snapshot = {
      schema_version: 1,
      revision: current.revision + 1,
      updated_at: stamp,
      prompts: normalized,
    }
    await writeJsonAtomic(this.file, snapshot)
    return { revision: snapshot.revision, updatedAt: snapshot.updated_at, prompts: normalized }
  }
}
