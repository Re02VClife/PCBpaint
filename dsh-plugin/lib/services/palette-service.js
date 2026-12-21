/** PaletteService：色号库的唯一读写入口（与 Python CLI 共用同一份 JSON）。 */
import { readJson, writeJsonAtomic } from '../storage.js'

export const FIELDS = ['substrate', 'copper', 'copper_mask', 'mask', 'silk']
export const FIELD_LABELS = {
  substrate: '基材',
  copper: '裸铜',
  copper_mask: '铺铜阻焊',
  mask: '阻焊',
  silk: '丝印',
}

/** 内置默认色卡（与 pcb_paint.palette.CARD_PALETTES 保持一致）。 */
const DEFAULT_CARDS = [
  {
    slug: 'blue', name: '蓝阻焊', description: '蓝阻焊板：深蓝底 + 亮蓝铜面 + 白丝印，适合蓝发、水、天空、冷色画面。',
    colors: { substrate: '#AEAE67', copper: '#E6BC4E', copper_mask: '#0061BE', mask: '#002B6B', silk: '#FFFFFF' },
  },
  {
    slug: 'red', name: '红阻焊', description: '红阻焊板：暗红底 + 正红铜面 + 白丝印，适合热血、庆典、黑红画面。',
    colors: { substrate: '#AEAE67', copper: '#E6BC4E', copper_mask: '#E20306', mask: '#9B0300', silk: '#FFFFFF' },
  },
  {
    slug: 'white', name: '白阻焊', description: '白阻焊板：纯白底 + 浅灰白铜面 + 黑丝印，适合明亮、留白、极简画面。',
    colors: { substrate: '#AEAE67', copper: '#E6BC4E', copper_mask: '#F5F5F5', mask: '#FFFFFF', silk: '#000000' },
  },
  {
    slug: 'black', name: '黑阻焊', description: '黑阻焊板：近黑底 + 纯黑铜面 + 白丝印，适合黑白、冷峻、极简画面。',
    colors: { substrate: '#AEAE67', copper: '#E6BC4E', copper_mask: '#000000', mask: '#111111', silk: '#FFFFFF' },
  },
  {
    slug: 'purple', name: '紫阻焊', description: '紫阻焊板：深紫近黑底 + 紫红铜面 + 白丝印，适合暗色、华丽、夜景画面。',
    colors: { substrate: '#AEAE67', copper: '#E6BC4E', copper_mask: '#80095A', mask: '#1A001F', silk: '#FFFFFF' },
  },
]

export class ConflictError extends Error {
  constructor(message) {
    super(message)
    this.code = 'revision_conflict'
  }
}

function now() {
  return new Date().toISOString()
}

function cleanHex(value) {
  const raw = String(value ?? '').trim().replace(/^#/, '').toUpperCase()
  const expanded = raw.length === 3 ? raw.split('').map((c) => c + c).join('') : raw
  if (!/^[0-9A-F]{6}$/.test(expanded)) throw new Error(`色号必须是 #RRGGBB，收到 ${JSON.stringify(value)}`)
  return `#${expanded}`
}

function normalizePalette(item) {
  if (!item || typeof item !== 'object') throw new Error('色系条目必须是对象')
  const slug = String(item.slug ?? '').trim()
  if (!/^[a-z0-9][a-z0-9_-]*$/i.test(slug)) throw new Error(`slug 非法：${slug}`)
  const colors = item.colors ?? {}
  const normalized = {}
  for (const field of FIELDS) {
    if (colors[field] === undefined) throw new Error(`色系 ${slug} 缺少 ${field}`)
    normalized[field] = cleanHex(colors[field])
  }
  const rawEnabled = item.enabled && typeof item.enabled === 'object' && !Array.isArray(item.enabled)
    ? item.enabled
    : {}
  const enabled = {}
  for (const field of FIELDS) enabled[field] = rawEnabled[field] === undefined ? true : Boolean(rawEnabled[field])
  if (!FIELDS.some((field) => enabled[field])) throw new Error(`色系 ${slug} 至少要保留一种启用颜色`)
  return {
    slug,
    name: String(item.name ?? item.label ?? slug),
    description: String(item.description ?? item.hint ?? ''),
    source: String(item.source ?? 'card'),
    note: String(item.note ?? ''),
    colors: normalized,
    enabled,
  }
}

function migrate(raw) {
  if (!raw) return { revision: 0, palettes: DEFAULT_CARDS.map(normalizePalette) }
  const entries = raw.palettes ?? []
  const list = Array.isArray(entries)
    ? entries
    : Object.entries(entries).map(([slug, item]) => ({ slug, ...item }))
  return {
    revision: Number(raw.revision ?? 0),
    palettes: list.filter(Boolean).map(normalizePalette),
  }
}

export class PaletteService {
  constructor(config) {
    this.file = config.palettePath
    this._cache = undefined
  }

  /** 读当前快照；文件不存在时用内置色卡并落盘一次。 */
  async read() {
    const raw = await readJson(this.file)
    if (!raw) {
      const snapshot = {
        schema_version: 1,
        revision: 1,
        updated_at: now(),
        fields: FIELDS,
        field_labels: FIELD_LABELS,
        palettes: DEFAULT_CARDS.map(normalizePalette),
      }
      await writeJsonAtomic(this.file, snapshot)
      this._cache = snapshot
      return snapshot
    }
    const migrated = migrate(raw)
    const snapshot = {
      schema_version: 1,
      revision: migrated.revision,
      updated_at: String(raw.updated_at ?? ''),
      fields: FIELDS,
      field_labels: FIELD_LABELS,
      palettes: migrated.palettes,
    }
    // 旧格式（dict）读进来后顺手迁移成数组格式
    if (!Array.isArray(raw.palettes)) {
      snapshot.revision = migrated.revision + 1
      snapshot.updated_at = now()
      await writeJsonAtomic(this.file, snapshot)
    }
    this._cache = snapshot
    return snapshot
  }

  async _save(palettes, expectedRevision) {
    const current = this._cache ?? (await this.read())
    if (expectedRevision !== undefined && Number(expectedRevision) !== current.revision) {
      throw new ConflictError(`色号库已被修改（当前 revision=${current.revision}）`)
    }
    const snapshot = {
      schema_version: 1,
      revision: current.revision + 1,
      updated_at: now(),
      fields: FIELDS,
      field_labels: FIELD_LABELS,
      palettes: palettes.map(normalizePalette),
    }
    await writeJsonAtomic(this.file, snapshot)
    this._cache = snapshot
    return snapshot
  }

  async setColor({ slug, field, value, expectedRevision }) {
    if (!FIELDS.includes(field)) throw new Error(`未知颜色字段：${field}`)
    const current = await this.read()
    const palettes = current.palettes.map((p) => (p.slug === slug
      ? { ...p, colors: { ...p.colors, [field]: cleanHex(value) } }
      : p))
    if (!palettes.some((p) => p.slug === slug)) throw new Error(`色系不存在：${slug}`)
    return this._save(palettes, expectedRevision)
  }

  /** 勾选 / 取消一个色号（默认全选）。至少保留一种启用颜色，全关会被拒绝。 */
  async setEnabled({ slug, field, enabled, expectedRevision }) {
    if (!FIELDS.includes(field)) throw new Error(`未知颜色字段：${field}`)
    const current = await this.read()
    const target = current.palettes.find((p) => p.slug === slug)
    if (!target) throw new Error(`色系不存在：${slug}`)
    const nextEnabled = { ...target.enabled, [field]: Boolean(enabled) }
    if (!FIELDS.some((name) => nextEnabled[name])) throw new Error('至少要保留一种启用颜色')
    const palettes = current.palettes.map((p) => (p.slug === slug ? { ...p, enabled: nextEnabled } : p))
    return this._save(palettes, expectedRevision)
  }

  async save({ palettes, expectedRevision }) {
    if (!Array.isArray(palettes) || palettes.length === 0) throw new Error('palettes 必须是非空数组')
    const normalized = palettes.map(normalizePalette)
    const seen = new Set()
    for (const p of normalized) {
      if (seen.has(p.slug)) throw new Error(`slug 重复：${p.slug}`)
      seen.add(p.slug)
    }
    return this._save(normalized, expectedRevision)
  }

  async add({ palette, overwrite = false, expectedRevision }) {
    const current = await this.read()
    const entry = normalizePalette(palette)
    const exists = current.palettes.some((p) => p.slug === entry.slug)
    if (exists && !overwrite) throw new Error(`色系已存在：${entry.slug}`)
    const palettes = exists
      ? current.palettes.map((p) => (p.slug === entry.slug ? entry : p))
      : [...current.palettes, entry]
    return this._save(palettes, expectedRevision)
  }

  async remove({ slug, expectedRevision }) {
    const current = await this.read()
    const palettes = current.palettes.filter((p) => p.slug !== slug)
    if (palettes.length === current.palettes.length) throw new Error(`色系不存在：${slug}`)
    return this._save(palettes, expectedRevision)
  }
}
