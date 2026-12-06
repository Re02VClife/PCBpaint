/** 行缓冲：把子进程输出切成完整行；不完整行留到下一次。 */
export class LineParser {
  constructor(onLine, { limit = 64 * 1024 } = {}) {
    this.onLine = onLine
    this.limit = limit
    this.buffer = ''
  }

  push(chunk) {
    this.buffer += chunk.toString('utf8')
    if (this.buffer.length > this.limit && !this.buffer.includes('\n')) {
      // 单行超长（异常输出）：截断，避免内存无限增长
      this.buffer = this.buffer.slice(-this.limit)
    }
    const lines = this.buffer.split(/\r?\n/)
    this.buffer = lines.pop() ?? ''
    for (const line of lines) {
      if (line.trim() !== '') this.onLine(line)
    }
  }

  flush() {
    const rest = this.buffer
    this.buffer = ''
    if (rest.trim() !== '') this.onLine(rest)
  }
}

/** 校验并解析一条正式事件；非法返回 null（调用方记 warning，不影响任务）。 */
export function parseEvent(line) {
  let value
  try {
    value = JSON.parse(line)
  } catch {
    return null
  }
  if (!value || typeof value !== 'object') return null
  if (value.version !== 1) return null
  if (typeof value.event !== 'string' || typeof value.sequence !== 'number') return null
  return value
}
