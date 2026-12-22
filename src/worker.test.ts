// Runs src/worker.ts's activate(orca) with the orca object Orca passes, over a mock host,
// with the network replaced so nothing here reaches the real service.
import { mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { assert, mockHost, mountWorker, test } from 'orca/testing'
import * as main from './worker'

const full = {
  generatedAt: 1,
  counts: { needs_you: 1, working: 1 },
  topics: [
    { id: 'a', effectiveLane: 'needs_you', bot: '甲', messages: [{ role: 'user', text: '问', owner: true }, { role: 'user', text: '来信', owner: false }, { role: 'assistant', text: '答' }] },
    { id: 'b', effectiveLane: 'working', bot: '乙', messages: [] },
  ],
}

function fakeFetch(fail = false) {
  const calls: { url: string; init?: RequestInit }[] = []
  main.deps.fetch = async (url: string, init?: RequestInit) => {
    calls.push({ url, init })
    if (fail) throw new Error('connect ECONNREFUSED')
    return new Response(JSON.stringify(url.endsWith('/api/board') ? full : { ok: true, message: '已更新' }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  return calls
}

test('refresh asks the service for a new round, then brings back the board', async () => {
  const calls = fakeFetch()
  const worker = await mountWorker(main, { host: mockHost({}) })
  const r = await worker.request('board.refresh')
  assert.deepEqual(
    calls.map((c) => [String((c.init && c.init.method) || 'GET'), c.url.replace('http://127.0.0.1:8765', '')]),
    [['POST', '/api/refresh'], ['GET', '/api/board']],
  )
  assert.deepEqual([r.started, r.board.topics.map((t: { id: string }) => t.id)], [true, ['a', 'b']])
  await worker.deactivate()
})

test('hands the panel the same topics, lanes and counts as the page, minus the transcripts', async () => {
  const calls = fakeFetch()
  const worker = await mountWorker(main, { host: mockHost({}) })
  const view = await worker.request('board.get')
  assert.deepEqual(view.counts, full.counts)
  assert.deepEqual(view.topics.map((t) => [t.id, t.effectiveLane, t.bot]), [['a', 'needs_you', '甲'], ['b', 'working', '乙']])
  assert.deepEqual(view.topics.map((t) => 'messages' in t), [false, false])
  assert.equal(calls[0].url, 'http://127.0.0.1:8765/api/board')
  const hist = await worker.request('topic.history', { topicId: 'a' })
  assert.deepEqual(hist.messages.map((m) => m.text), ['问', '答'])  // 来信不算主人的话
  assert.deepEqual(await worker.request('topic.user', { topicId: 'a', action: 'shelve' }), { ok: true, message: '已更新' })
  const post = calls[calls.length - 1]
  assert.equal(post.url, 'http://127.0.0.1:8765/api/user')
  assert.equal((post.init && (post.init.headers as Record<string, string>)['X-TC']) || '', '1')
  assert.deepEqual(JSON.parse(String(post.init && post.init.body)), { topicId: 'a', action: 'shelve' })
  assert.deepEqual(worker.refusals, [])
  await worker.deactivate()
})

test('falls back to the file the service last wrote, and says so when there is none', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'task-center-worker-'))
  main.deps.boardFile = join(dir, 'board.json')
  fakeFetch(true)
  const worker = await mountWorker(main, { host: mockHost({}) })
  await assert.rejects(worker.request('board.get'), /任务中心服务没有在运行/)
  writeFileSync(main.deps.boardFile, JSON.stringify(full), 'utf8')
  assert.deepEqual((await worker.request('board.get')).topics.map((t) => t.id), ['a', 'b'])
  await assert.rejects(worker.request('topic.user', { topicId: 'a', action: 'seen' }), /ECONNREFUSED/)  // 改状态一定要服务在跑
  await worker.deactivate()
})
