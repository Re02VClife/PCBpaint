/**
 * 路径守卫（P4 完整版；P1 先提供 realpath + allowRoots 基础能力）。
 *
 * 规则：
 *  - 解析后的绝对路径必须位于 allowRoots 之内（按分隔符比较，不是字符串前缀）；
 *  - 已存在路径用 realpath 解析，拒绝 symlink/Junction 越界；
 *  - 不存在路径先解析父目录；
 *  - 可选扩展名白名单。
 */
import { lstat, realpath, stat } from 'node:fs/promises'
import { extname, isAbsolute, relative, resolve, sep } from 'node:path'

export class PathDenied extends Error {
  constructor(message) {
    super(message)
    this.status = 403
    this.code = 'path_denied'
  }
}

function inside(parent, child) {
  const rel = relative(parent, child)
  return rel === '' || (!rel.startsWith('..') && !isAbsolute(rel) && !rel.split(sep).includes('..'))
}

async function exists(path) {
  try {
    await lstat(path)
    return true
  } catch (error) {
    if (error?.code === 'ENOENT') return false
    throw error
  }
}

export class PathGuard {
  constructor(allowRoots) {
    this.roots = allowRoots.map((p) => resolve(String(p)))
    this._realRoots = undefined
  }

  async _realRootsList() {
    if (this._realRoots) return this._realRoots
    this._realRoots = await Promise.all(this.roots.map(async (root) => {
      try {
        return await realpath(root)
      } catch {
        return root
      }
    }))
    return this._realRoots
  }

  async _resolveReal(path) {
    const absolute = resolve(String(path))
    const roots = await this._realRootsList()
    const rootReal = roots.find((root) => inside(root, absolute) || inside(root, resolve(root, absolute)))
    if (!rootReal) throw new PathDenied(`路径不在允许范围内：${absolute}`)
    if (!(await exists(absolute))) {
      const parent = resolve(absolute, '..')
      const parentReal = await realpath(parent).catch(() => parent)
      if (!roots.some((root) => inside(root, parentReal))) {
        throw new PathDenied(`父目录越出允许范围：${absolute}`)
      }
      if (!(await exists(absolute))) return absolute
    }
    const info = await lstat(absolute)
    if (info.isSymbolicLink()) throw new PathDenied(`不允许符号链接：${absolute}`)
    const real = await realpath(absolute)
    if (!roots.some((root) => inside(root, real))) throw new PathDenied(`真实路径越出允许范围：${absolute}`)
    return real
  }

  /** 校验一个已存在或将被创建的路径。 */
  async check(path, { extensions = null } = {}) {
    if (extensions) {
      const ext = extname(path).toLowerCase()
      if (!extensions.includes(ext)) throw new PathDenied(`不允许的文件类型：${ext || '(无扩展名)'}`)
    }
    return this._resolveReal(path)
  }

  /** 输出目录：必须不存在或是空目录。 */
  async checkWritableDir(path) {
    const resolved = await this.check(path)
    const info = await stat(resolved).catch(() => null)
    if (info && !info.isDirectory()) throw new PathDenied(`不是目录：${resolved}`)
    if (info) {
      const { readdir } = await import('node:fs/promises')
      const entries = await readdir(resolved)
      if (entries.length > 0) throw new PathDenied(`目标目录非空，拒绝覆盖：${resolved}`)
    }
    return resolved
  }
}
