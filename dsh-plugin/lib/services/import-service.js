/**
 * ImportService：把浏览器发来的图片字节落成本地文件，返回**绝对路径**。
 *
 * 为什么需要它：Desktop 窗口里 `window.__DSH_HOST_PATHS__.pathFor(file)` 能直接给出
 * 拖入/选中/复制文件的真实路径（零副本）；但两种情况下拿不到路径，只能把字节送过来：
 *   1) 浏览器形态访问 Web GUI（没有 Electron preload）；
 *   2) 剪贴板里的**截图**（没有源文件，自然没有路径）。
 *
 * 落盘位置固定在 `stateDir/imports/`，不污染用户的原图目录；文件名保留原名 + 时间戳，
 * 绝不覆盖已有文件。
 */
import { mkdir, writeFile } from 'node:fs/promises'
import { basename, extname, join } from 'node:path'

import { HttpError } from '../security/request-validator.js'

const IMAGE_EXT = ['.png', '.jpg', '.jpeg', '.webp', '.bmp', '.heic', '.heif']
const MAX_BYTES = 20 * 1024 * 1024

function stamp() {
  const d = new Date()
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
}

/** 只留基名、去掉 Windows 非法字符；扩展名强制来自白名单。 */
function safeName(raw, fallbackExt) {
  const base = basename(String(raw ?? '').replace(/\\/g, '/'))
  const ext = IMAGE_EXT.includes(extname(base).toLowerCase()) ? extname(base).toLowerCase() : fallbackExt
  const cleaned = base
    .replace(/[<>:"/\\|?*\u0000-\u001f]/g, '_')
    .slice(0, 90)
    .trim()
  const stem = cleaned.slice(0, Math.max(1, cleaned.length - extname(cleaned).length)).replace(/[._\s]+$/, '') || 'image'
  return `${stem}${ext}`
}

/** 从 content-type 兜底判扩展名（文件名没扩展名时）。 */
function extFromMime(mime) {
  const map = {
    'image/png': '.png',
    'image/jpeg': '.jpg',
    'image/jpg': '.jpg',
    'image/webp': '.webp',
    'image/bmp': '.bmp',
    'image/heic': '.heic',
    'image/heif': '.heif',
  }
  return map[String(mime ?? '').toLowerCase().split(';')[0]] ?? '.png'
}

export class ImportService {
  constructor(config) {
    this.dir = join(config.stateDir, 'imports')
  }

  /**
   * @param {{ bytes: Buffer, filename?: string, mime?: string }} params
   * @returns {Promise<{ path: string, name: string, size: number }>}
   */
  async save({ bytes, filename, mime } = {}) {
    if (!bytes || bytes.length === 0) throw new HttpError(400, 'bad_request', '请求体为空（需要图片二进制）')
    if (bytes.length > MAX_BYTES) {
      throw new HttpError(413, 'too_large', `图片超过 ${Math.round(MAX_BYTES / 1024 / 1024)}MB`)
    }
    const name = safeName(filename, extFromMime(mime))
    await mkdir(this.dir, { recursive: true })
    const target = join(this.dir, `${stamp()}_${name}`)
    await writeFile(target, bytes)
    return { path: target, name, size: bytes.length }
  }
}
