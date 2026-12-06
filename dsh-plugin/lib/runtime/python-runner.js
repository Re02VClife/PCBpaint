/** 子进程封装：spawn Python CLI，行解析、stderr 分流、取消（进程树）。 */
import { spawn } from 'node:child_process'
import { LineParser, parseEvent } from './event-parser.js'

export class PythonRunner {
  constructor(config) {
    this.config = config
    this.children = new Map()
  }

  /**
   * 启动 `python -m pcb_paint ...`。
   * @param {object} options
   * @param {string} options.jobId
   * @param {string[]} options.args
   * @param {(event: object) => void} options.onEvent - 合法事件
   * @param {(line: string) => void} options.onLog - 非事件行
   * @param {(line: string) => void} options.onStderr
   * @returns {{ done: Promise<number>, cancel: () => Promise<void> }}
   */
  start({ jobId, args, onEvent, onLog, onStderr }) {
    const child = spawn(this.config.pythonExe, ['-m', 'pcb_paint', ...args], {
      cwd: this.config.projectDir,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    })
    this.children.set(jobId, child)

    const stdoutParser = new LineParser((line) => {
      const event = parseEvent(line)
      if (event) onEvent(event)
      else onLog(line)
    })
    const stderrParser = new LineParser((line) => onStderr(line))

    child.stdout.on('data', (chunk) => stdoutParser.push(chunk))
    child.stderr.on('data', (chunk) => stderrParser.push(chunk))

    const done = new Promise((resolve) => {
      child.on('error', (error) => {
        onStderr(`spawn 失败：${error.message}`)
        resolve(-1)
      })
      child.on('close', (code) => {
        stdoutParser.flush()
        stderrParser.flush()
        this.children.delete(jobId)
        resolve(code ?? -1)
      })
    })

    return {
      done,
      child,
      cancel: async () => {
        const target = this.children.get(jobId)
        if (!target || target.killed) return
        if (process.platform === 'win32' && target.pid) {
          await new Promise((resolve) => {
            const killer = spawn('taskkill', ['/PID', String(target.pid), '/T', '/F'], { windowsHide: true })
            killer.on('close', () => resolve())
            killer.on('error', () => resolve())
          })
        } else {
          target.kill('SIGTERM')
        }
      },
    }
  }
}
