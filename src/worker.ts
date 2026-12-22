// 任务中心面板的后台进程。面板自己不能联网，所以由它替面板去读本机的任务中心服务
// （http://127.0.0.1:8765，和浏览器页是同一个接口，看板数据只有一份）。
import { readFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join } from 'node:path'
import type { OrcaWorkerApi } from 'orca/worker'
import type { BoardView, Message } from './types'

type Json = Record<string, any>

/** 测试里可以换掉：服务的地址、服务没开时兜底读的看板文件、联网和读文件的办法。 */
export const deps = {
  base: 'http://127.0.0.1:8765',
  boardFile: join(homedir(), 'Library', 'Application Support', 'orca-task-center', 'board.json'),
  fetch: (url: string, init?: RequestInit): Promise<Response> => fetch(url, init),
  readText: (path: string): Promise<string> => readFile(path, 'utf8'),
}

async function call(path: string, body?: Json): Promise<Json> {
  const init: RequestInit = body === undefined
    ? { signal: AbortSignal.timeout(8000) }
    : {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-TC': '1' },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(20000),
      }
  const r = await deps.fetch(deps.base + path, init)
  const data: Json = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(String(data.error || data.message || `服务返回 ${r.status}`))
  return data
}

/** 面板一屏放不下整份看板：去掉完整对话记录，其余原样保留，所以状态和「等你」数与浏览器页一致。 */
export function reduce(board: Json): BoardView {
  const topics = ((board.topics as Json[]) || []).map(({ messages: _messages, ...rest }) => rest)
  return { ...board, topics } as unknown as BoardView
}

async function fullBoard(): Promise<Json> {
  try {
    return await call('/api/board')
  } catch (e) {
    // 服务没在跑：读它最后一次写下的看板，至少还能看
    try {
      return JSON.parse(await deps.readText(deps.boardFile)) as Json
    } catch {
      throw new Error(`任务中心服务没有在运行（${(e as Error).message}）。在终端执行 python3 -m task_center serve（在项目根目录中） 可以把它启动起来。`)
    }
  }
}

export default function activate(orca: OrcaWorkerApi): void {
  orca.panels.handle('board.get', async () => reduce(await fullBoard()))

  orca.panels.handle('board.refresh', async () => {
    let started = false
    try {
      started = (await call('/api/refresh', {})).ok === true
    } catch {
      started = false // 服务没在跑或已经有一轮在采集：照旧把手里最新的看板带回去
    }
    return { board: reduce(await fullBoard()), started }
  })

  orca.panels.handle('topic.history', async ({ topicId }) => {
    const board = await fullBoard()
    const topic = ((board.topics as Json[]) || []).find((t) => t.id === topicId)
    const messages = ((topic && (topic.messages as Json[])) || []).filter((m) => m.role !== 'user' || m.owner !== false)
    return { messages: messages as Message[] }
  })

  orca.panels.handle('topic.user', async ({ topicId, action, value }) => {
    const r = await call('/api/user', { topicId, action, value })
    return { ok: r.ok !== false, message: String(r.message || '') }
  })

  orca.panels.handle('topic.open', async ({ topicId, target, number }) => {
    const r = await call('/api/open', { topicId, target, number })
    return { ok: r.ok !== false, how: r.how, error: r.error, command: r.command }
  })
}
