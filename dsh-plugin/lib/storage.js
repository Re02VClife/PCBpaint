/** JSON 存储：读写全走这里，写盘用临时文件 + rename，读回校验。 */
import { mkdir, open, readFile, rename, unlink } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { randomBytes } from 'node:crypto'

/** 读 JSON；不存在返回 undefined。 */
export async function readJson(path) {
  try {
    return JSON.parse(await readFile(path, 'utf8'))
  } catch (error) {
    if (error?.code === 'ENOENT') return undefined
    throw error
  }
}

/** 原子写 JSON：同目录临时文件 → fsync → rename → 重读校验。 */
export async function writeJsonAtomic(path, value) {
  const dir = dirname(path)
  await mkdir(dir, { recursive: true })
  const tmp = join(dir, `.${randomBytes(6).toString('hex')}.tmp`)
  const text = JSON.stringify(value, null, 2) + '\n'
  const handle = await open(tmp, 'w')
  try {
    await handle.writeFile(text, 'utf8')
    await handle.sync()
  } finally {
    await handle.close()
  }
  // Windows 上目标文件可能被杀毒/索引短暂占用，rename 会 EPERM；重试几次。
  let lastError
  let renamed = false
  for (let attempt = 0; attempt < 5; attempt += 1) {
    try {
      await rename(tmp, path)
      renamed = true
      break
    } catch (error) {
      lastError = error
      if (attempt < 4) await new Promise((resolve) => setTimeout(resolve, 40 * (attempt + 1)))
    }
  }
  if (!renamed) {
    await unlink(tmp).catch(() => {})
    throw lastError
  }
  // 重读校验：写出的必须仍是合法 JSON
  JSON.parse(await readFile(path, 'utf8'))
}

/** 追加一行 JSON（事件流）。 */
export async function appendJsonLine(path, value) {
  await mkdir(dirname(path), { recursive: true })
  const handle = await open(path, 'a')
  try {
    await handle.writeFile(JSON.stringify(value) + '\n', 'utf8')
  } finally {
    await handle.close()
  }
}

/** 追加一段文本，超过上限时只保留尾部（简单截断，避免日志无限增长）。 */
export async function appendTextLimited(path, text, limitBytes) {
  await mkdir(dirname(path), { recursive: true })
  const handle = await open(path, 'a')
  try {
    await handle.writeFile(text, 'utf8')
  } finally {
    await handle.close()
  }
  try {
    const { stat, truncate } = await import('node:fs/promises')
    const info = await stat(path)
    if (info.size > limitBytes) {
      await truncate(path, info.size - limitBytes)
    }
  } catch {
    /* 截断失败不影响任务 */
  }
}
