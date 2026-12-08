/** 请求体与响应：统一信封、大小限制、JSON 解析。 */

export class HttpError extends Error {
  constructor(status, code, message) {
    super(message)
    this.status = status
    this.code = code
  }
}

export function writeJson(res, status, value) {
  const body = JSON.stringify(value)
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': Buffer.byteLength(body),
    'cache-control': 'no-store',
  })
  res.end(body)
}

export function ok(res, value) {
  writeJson(res, 200, { ok: true, value })
}

export function fail(res, status, code, message) {
  writeJson(res, status, { ok: false, error: { code, message } })
}

/**
 * 读 JSON 请求体，超过上限直接 413。
 * @param {import('node:http').IncomingMessage} req
 * @param {number} limitBytes
 */
export async function readJsonBody(req, limitBytes = 1_048_576) {
  const declared = Number(req.headers['content-length'] ?? 0)
  if (declared > limitBytes) throw new HttpError(413, 'body_too_large', '请求体超过上限')
  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > limitBytes) throw new HttpError(413, 'body_too_large', '请求体超过上限')
    chunks.push(chunk)
  }
  if (size === 0) return {}
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8'))
  } catch {
    throw new HttpError(400, 'bad_json', '请求体不是合法 JSON')
  }
}

/**
 * 读原始二进制请求体（图片导入用），超过上限直接 413。
 * 与 readJsonBody 并列：这里不解析 JSON，只保证拿到完整 Buffer。
 * @param {import('node:http').IncomingMessage} req
 * @param {number} limitBytes
 * @returns {Promise<Buffer>}
 */
export async function readRawBody(req, limitBytes = 20 * 1024 * 1024) {
  const declared = Number(req.headers['content-length'] ?? 0)
  if (declared > limitBytes) throw new HttpError(413, 'too_large', '请求体超过上限')
  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > limitBytes) throw new HttpError(413, 'too_large', '请求体超过上限')
    chunks.push(chunk)
  }
  return Buffer.concat(chunks)
}

/** 只允许列出的方法，其余 405。 */
export function requireMethod(req, res, allowed) {
  if (allowed.includes(req.method)) return true
  res.writeHead(405, { allow: allowed.join(', '), 'content-type': 'application/json; charset=utf-8' })
  res.end(JSON.stringify({ ok: false, error: { code: 'method_not_allowed', message: `只允许 ${allowed.join('/')}` } }))
  return false
}

/** 把路由异常映射成稳定信封。 */
export function handleError(res, error) {
  const status = error?.status ?? (error?.code === 'revision_conflict' ? 409 : 500)
  const code = error?.code ?? 'internal'
  const message = error?.message ?? String(error)
  if (status >= 500) console.error('[pcb-paint]', error)
  fail(res, status, code, message)
}
