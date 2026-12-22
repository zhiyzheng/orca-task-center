// 面板和后台进程之间的约定，两边共用这一份。
import type { Message, BoardView } from './types'

export type { Message, BoardView }

declare module 'orca' {
  interface PluginRequests {
    /** 整份看板（去掉完整对话记录）。和浏览器页读的是同一个接口，数据只有一份。 */
    'board.get': { output: BoardView }
    /** 让服务立刻重新采集一轮，再把最新看板带回来。started 为 false 表示已经有一轮在采集。 */
    'board.refresh': { output: { board: BoardView; started: boolean } }
    /** 改一个主题的用户状态：shelve、unshelve、ignore、unignore、seen、tag。 */
    'topic.user': {
      input: { topicId: string; action: string; value?: string }
      output: { ok: boolean; message: string }
    }
    /** 回到 Orca。target 是 chat 或 item（带 number）。 */
    'topic.open': {
      input: { topicId: string; target: 'chat' | 'item'; number?: number }
      output: { ok: boolean; how?: string; error?: string; command?: string }
    }
    /** 一个主题的完整对话：主人说的和智能体回的。 */
    'topic.history': { input: { topicId: string }; output: { messages: Message[] } }
  }
}
