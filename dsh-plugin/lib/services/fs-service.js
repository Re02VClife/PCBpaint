/**
 * FsService：「在资源管理器中打开 / 选中」这类**发射后不管**的操作。
 *
 * 关键约定：
 *  - explorer.exe 的退出码非 0 是常态（哪怕成功打开也常常返回 1），
 *    所以只等 spawn 就绪（命令不存在 → 500），**绝不 await 退出码**。
 *  - 这里**不走 PathGuard 的 allowRoots**：预设图库本来就是用户收藏的任意本地目录，
 *    用 inputDir/projectDir/outputDir 三个根去卡它，会把「打开另一个图库」直接 403。
 *    换成「本地绝对路径 + 必须存在」两条硬约束。
 *  - **文件永远只做「选中」，从不交给 explorer 默认打开**：explorer.exe <文件>
 *    会用默认程序执行它（.bat/.exe/.lnk 就是一次任意代码执行），
 *    而 /pcb/* 目前没有会话认证（见 .test-out/PCB工坊-体验测试报告.md P0-1），
 *    所以 select=false + 文件路径必须被归一到「选中」。
 */
import { spawn } from 'node:child_process'
import { stat } from 'node:fs/promises'
import { dirname, isAbsolute, resolve } from 'node:path'

import { HttpError } from '../security/request-validator.js'

export class FsService {
  constructor({ paths, logger } = {}) {
    // paths 保留在构造签名里（index.js 传入），但本服务刻意不用它，理由见文件头。
    this.paths = paths
    this.logger = logger
  }

  /** 本地绝对路径校验：拒绝相对路径、UNC（\\\\server\\share）与设备路径（\\\\?\\、\\\\.\\）。 */
  _localAbsolute(raw) {
    const absolute = resolve(String(raw))
    if (!isAbsolute(absolute) || /^[\\/]{2}/.test(absolute)) {
      throw new HttpError(400, 'bad_request', '只支持本地绝对路径（不接受 UNC / 设备路径）')
    }
    return absolute
  }

  /** 按平台拼命令；win32 的 /select,<路径> 必须作为**单个 argv 元素**。 */
  _command(target, { isDir, select }) {
    if (process.platform === 'win32') {
      return select ? ['explorer.exe', [`/select,${target}`]] : ['explorer.exe', [target]]
    }
    if (process.platform === 'darwin') {
      return select ? ['open', ['-R', target]] : ['open', [target]]
    }
    // linux 的 xdg-open 没有「选中」能力，退化成打开所在目录
    return ['xdg-open', [isDir ? target : dirname(target)]]
  }

  /**
   * 打开路径。
   * @param {{ path?: string, select?: boolean }} params
   * @returns {Promise<{ opened: true, path: string, select: boolean }>}
   */
  async openInExplorer({ path, select = false } = {}) {
    const raw = String(path ?? '').trim()
    if (raw === '') throw new HttpError(400, 'bad_request', '缺少 path')
    const target = this._localAbsolute(raw)
    const info = await stat(target).catch(() => null)
    if (!info) throw new HttpError(404, 'not_found', '路径不存在')
    const isDir = info.isDirectory()
    // 目录：直接打开；文件：一律「选中」，调用方传 select=false 也按选中处理（见文件头）
    const wantSelect = !isDir
    const [cmd, args] = this._command(target, { isDir, select: wantSelect })
    let child
    try {
      child = spawn(cmd, args, { detached: true, stdio: 'ignore', windowsHide: false })
    } catch (error) {
      throw new HttpError(500, 'spawn_failed', `无法打开资源管理器：${error?.message ?? error}`)
    }
    // 等 spawn 事件（只表示进程起来了），error 事件同时被这个监听器吃掉，避免未处理错误把 DSH 带崩
    await new Promise((resolvePromise, rejectPromise) => {
      child.once('spawn', resolvePromise)
      child.once('error', rejectPromise)
    }).catch((error) => {
      throw new HttpError(500, 'spawn_failed', `无法打开资源管理器：${error?.message ?? error}`)
    })
    child.unref()
    this.logger?.info?.(`pcb-paint: 已发出打开请求 ${target}`)
    return { opened: true, path: target, select: wantSelect }
  }
}
