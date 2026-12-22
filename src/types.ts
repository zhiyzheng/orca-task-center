// 看板数据的形状，和 task_center/service.py 的 /api/board 一致（这里只列面板用到的字段）。

export interface Message {
  role: 'user' | 'assistant' | 'error'
  text: string
}

export interface Flag {
  kind: string
  text: string
}

export interface Decision {
  question: string
  options?: { label: string; recommended?: boolean }[]
}

export interface Item {
  number: number
  title: string
  status: string
  gist?: string
  description?: string
  doneMeans?: string
  decisions?: Decision[]
  links?: { title?: string; url?: string }[]
}

export interface Topic {
  id: string
  env: string
  envDisplay: string
  bot: string
  lane: string
  effectiveLane: string
  fallbackTitle?: string
  chatTitle?: string
  lastActivityAt?: number
  needsYouSince?: number | null
  doing?: string
  flags?: Flag[]
  items?: Item[]
  summary?: { title?: string; what?: string; now?: string; waiting?: string } | null
  lastUser?: { text: string } | null
  lastAssistant?: { text: string } | null
  pendingQuestions?: string[]
  /** false：取到的这段会话里没有主人说的话（只有它和 worker、定时任务的往来）。 */
  ownerTalk?: boolean
  stale?: boolean
  user?: { tags?: string[]; returnedAt?: number | null; returnedReason?: string | null }
}

export interface Coverage {
  env: string
  display: string
  ok: boolean
  error?: string | null
  staleSince?: number | null
}

export interface BoardView {
  generatedAt?: number
  refreshing?: boolean
  serviceError?: string | null
  coverage?: Coverage[]
  counts?: Record<string, number>
  topics: Topic[]
}
