// `orca plugin test .` runs this in Node with the same runtime and checks Orca uses.
import { assert, mockHost, mount, test, type MockHost, type TestPanel } from 'orca/testing'
import * as panel from './panel'
import type { BoardView, Topic } from './types'

const NOW = Date.now()
const wen: Topic = {
  id: 'local:a', env: 'local', envDisplay: 'demo', bot: '示例助手 - 产研团队 - demo', lane: 'needs_you', effectiveLane: 'needs_you',
  fallbackTitle: '迭代 1 测试分支', doing: '在等你', lastActivityAt: NOW - 1000, needsYouSince: NOW - 26 * 3600000,
  flags: [{ kind: 'needs_you_long', text: '已等 26 小时' }],
  lastUser: { text: '暂停发布，确认测试分支' }, lastAssistant: { text: '好的，等你定。' },
  items: [{ number: 7, title: '迭代 1', status: 'needs_you', gist: '卡在测试分支去留',
    decisions: [{ question: 'GitHub 测试分支保留还是删除？', options: [{ label: '留', recommended: true }, { label: '删' }] }] }],
}
const ren: Topic = {
  id: 'local:b', env: 'local', envDisplay: '本机', bot: '助手甲 - 开发 - MAC', lane: 'working', effectiveLane: 'working',
  fallbackTitle: '会话隔离', doing: '正在执行', lastActivityAt: NOW - 2000, flags: [],
  lastUser: { text: '看一下配置' }, lastAssistant: null, items: [],
}
const old: Topic = {
  id: 'local:c', env: 'local', envDisplay: '本机', bot: '助手乙 - demo - demo', lane: 'idle', effectiveLane: 'idle',
  fallbackTitle: '旧对话', lastActivityAt: NOW - 90000, flags: [], lastUser: null, lastAssistant: { text: '好' }, items: [],
}
/** 7 天以前的对话：服务把它收进「更早」。 */
const ancient: Topic = {
  id: 'local:d', env: 'local', envDisplay: '本机', bot: '助手丙 - MAC', lane: 'idle', effectiveLane: 'archive',
  fallbackTitle: '老对话', lastActivityAt: NOW - 10 * 86400000, flags: [], lastUser: null, lastAssistant: { text: '好' }, items: [],
}
/** 每次给一份新的：用例会改看板，不能串到下一个用例。 */
const fresh = (): BoardView => ({
  generatedAt: NOW - 60000,
  refreshing: true, // 服务正在采集：面板的刷新按钮也不能因此点不动
  counts: {},
  coverage: [{ env: 'local', display: '本机', ok: true }, { env: 'c', display: 'demo-laptop', ok: false }],
  topics: structuredClone([wen, ren, old, ancient]),
})

/** 一个会跟着操作变的假服务：搁置、忽略、撤销都会改看板，和真服务一样。 */
function fakeService(broken = false) {
  const state = { board: fresh(), calls: [] as { name: string; input: unknown }[] }
  const user = (input: { topicId: string; action: string }) => {
    if (broken) return { ok: false, message: '任务中心服务没有在运行' }
    const t = state.board.topics.find((x) => x.id === input.topicId) as Topic
    if (input.action === 'shelve') t.effectiveLane = 'shelved'
    if (input.action === 'ignore') t.effectiveLane = 'ignored'
    if (input.action === 'unshelve' || input.action === 'unignore') t.effectiveLane = t.lane
    if (input.action === 'seen') t.effectiveLane = 'done_read'
    return { ok: true, message: '已更新' }
  }
  const host = mockHost({
    requests: {
      'board.get': () => state.board,
      'board.refresh': (input: unknown) => {
        state.calls.push({ name: 'board.refresh', input })
        return { board: state.board, started: true }
      },
      'topic.user': (input: { topicId: string; action: string }) => {
        state.calls.push({ name: 'topic.user', input })
        return user(input)
      },
      'topic.open': (input: unknown) => {
        state.calls.push({ name: 'topic.open', input })
        return { ok: true, how: 'item' }
      },
    },
  })
  return { state, host }
}

/** 不管断言过不过都收掉面板，否则它的定时器会让测试进程挂着不退。 */
async function withPanel(host: MockHost, run: (view: TestPanel, text: () => string) => Promise<void>): Promise<void> {
  const view = await mount(panel, { host })
  try {
    await run(view, () => JSON.stringify(view.tree()))
  } finally {
    await view.unmount()
  }
}

/** 卡片：点标题就地展开全文，再点收起。 */
const card = (name: string) => ({ type: 'Collapsible', text: new RegExp(name) })

test('cards expand in place: a click opens the full text under the row, another click folds it, other cards stay put', async () => {
  await withPanel(fakeService().host, async (view, text) => {
    assert.ok(text().includes('1 等你确认') && text().includes('1 在做') && text().includes('0 办完待看'), '四个彩色指标块按主题现数')
    assert.ok(text().includes('demo-laptop ✗'), '哪台设备没连上用红色徽章标出来')
    assert.ok(text().includes('迭代 1 测试分支') && text().includes('会话隔离'), '列表里有等你和在做两个板块的卡片')
    assert.ok(!text().includes('旧对话'), '近期里的默认不列')
    assert.equal(view.find({ text: '你最后说' }), null, '默认都收着，没有详情')

    await view.toggle(card('迭代 1 测试分支'))
    assert.notEqual(view.find({ text: '你最后说' }), null, '点一下，全文在卡片下面展开')
    assert.ok(text().includes('GitHub 测试分支保留还是删除？') && text().includes('暂停发布'), '问题、选项、主人原话都在')
    assert.notEqual(view.find(card('会话隔离')), null, '别的卡片还在，没被详情顶掉')
    assert.ok(!text().includes('返回列表'), '不再需要「返回列表」按钮')
    assert.ok(text().includes('1 等你确认'), '指标块一直看得见')

    await view.toggle(card('会话隔离'))
    assert.notEqual(view.find({ text: '你最后说' }), null, '第一张还开着，可以同时摊开几张对照着看')
    assert.notEqual(view.find({ type: 'Text', text: '看一下配置' }), null, '第二张也展开着')
    await view.toggle(card('会话隔离'))
    assert.equal(view.find({ type: 'Text', text: '看一下配置' }), null, '再点一下第二张就收起')
    assert.notEqual(view.find({ text: '你最后说' }), null, '第一张不受影响')
    await view.toggle(card('迭代 1 测试分支'))
    assert.equal(view.find({ text: '你最后说' }), null, '第一张也收起')

    await view.press({ type: 'Button', text: /^1 在做$/ })
    assert.notEqual(view.find(card('会话隔离')), null)
    assert.equal(view.find(card('迭代 1 测试分支')), null, '点指标块直接切换板块，不用先返回')
    assert.deepEqual(view.errors, [])
  })
})

test('搁置 and 忽略 take effect at once: counts, list, and a notice that can be undone', async () => {
  const { host, state } = fakeService()
  await withPanel(host, async (view, text) => {
    await view.toggle(card('迭代 1 测试分支'))
    await view.press({ type: 'Button', text: /^搁置$/ })
    assert.deepEqual(state.calls[0], { name: 'topic.user', input: { topicId: 'local:a', action: 'shelve' } })
    assert.ok(text().includes('已搁置「迭代 1 测试分支」') && text().includes('撤销搁置'), '顶部提示条说明做了什么，并给撤销')
    assert.ok(text().includes('0 等你确认') && text().includes('搁置 1'), '指标块马上变')
    assert.equal(view.find(card('迭代 1 测试分支')), null, '卡片自动收起，它也从「等你」里消失')

    await view.press({ type: 'Button', text: '撤销搁置' })
    assert.deepEqual(state.calls[1], { name: 'topic.user', input: { topicId: 'local:a', action: 'unshelve' } })
    assert.ok(text().includes('1 等你确认') && text().includes('搁置 0'), '撤销后指标块变回去')
    assert.notEqual(view.find(card('迭代 1 测试分支')), null, '撤销后它回到「等你」')

    await view.press({ type: 'Button', text: /^1 在做$/ })
    assert.notEqual(view.find(card('会话隔离')), null)
    assert.equal(view.find(card('迭代 1 测试分支')), null, '点指标块只看那个板块')
    await view.toggle(card('会话隔离'))
    await view.press({ type: 'Button', text: /^忽略$/ })
    assert.ok(text().includes('已忽略「会话隔离」') && text().includes('0 在做') && text().includes('忽略 1'), '忽略同样立刻生效')
    assert.equal(view.find(card('会话隔离')), null, '忽略后它从「在做」里消失')

    await view.press({ type: 'Button', text: /^忽略 1$/ })
    assert.notEqual(view.find(card('会话隔离')), null, '去「忽略」板块还能找到它，可以取消忽略')
    await view.toggle(card('会话隔离'))
    assert.notEqual(view.find({ type: 'Button', text: /^取消忽略$/ }), null, '忽略了的可以取消忽略')
    assert.equal(view.find({ type: 'Button', text: /^搁置$/ }), null, '忽略了就不能再搁置：两个只能占一个')
    await view.press({ type: 'Button', text: /^取消忽略$/ })
    assert.deepEqual(state.calls[3], { name: 'topic.user', input: { topicId: 'local:b', action: 'unignore' } })
    assert.ok(text().includes('忽略 0') && text().includes('1 在做'), '取消忽略后它回到「在做」')
    assert.deepEqual(view.errors, [])
  })
})

test('7 天以前的对话收进「更早」，平时不占地方，但找得到', async () => {
  await withPanel(fakeService().host, async (view, text) => {
    assert.equal(view.find(card('老对话')), null, '默认列表里没有更早的')
    await view.press({ type: 'Button', text: /^近期 1$/ })
    assert.notEqual(view.find(card('旧对话')), null, '近期里是最近 7 天的')
    assert.equal(view.find(card('老对话')), null)
    await view.press({ type: 'Button', text: /^更早的对话 1 个 ›$/ })
    assert.notEqual(view.find(card('老对话')), null, '点进去能看到更早的')
    assert.ok(text().includes('更早'), '有「更早」这个板块')
    await view.press({ type: 'Button', text: /^‹ 回到近期$/ })
    assert.equal(view.find(card('老对话')), null)
    await view.type({ type: 'Input', label: '搜索' }, '老对话')
    assert.notEqual(view.find(card('老对话')), null, '搜索连更早的也能找到')
    assert.deepEqual(view.errors, [])
  })
})

test('the refresh button always works, even while the service is collecting', async () => {
  const { host, state } = fakeService()
  await withPanel(host, async (view, text) => {
    const refreshButton = view.find({ type: 'IconButton', label: '刷新' })
    assert.equal(refreshButton && refreshButton.disabled, false, '服务在采集时刷新按钮也不禁用')
    await view.press({ type: 'IconButton', label: '刷新' })
    assert.deepEqual(state.calls.map((c) => c.name), ['board.refresh'], '刷新会让服务重新采集一轮')
    assert.ok(text().includes('已开始重新采集'), '并告诉主人接下来会发生什么')
  })
})

test('去回答 opens the pending question in Orca', async () => {
  const { host, state } = fakeService()
  await withPanel(host, async (view) => {
    await view.toggle(card('迭代 1 测试分支'))
    await view.press({ type: 'Button', text: '去回答' })
    assert.deepEqual(state.calls, [{ name: 'topic.open', input: { topicId: 'local:a', target: 'item', number: 7 } }])
  })
})

test('a failed action keeps the detail open and says why', async () => {
  await withPanel(fakeService(true).host, async (view, text) => {
    await view.toggle(card('迭代 1 测试分支'))
    await view.press({ type: 'Button', text: /^搁置$/ })
    assert.ok(text().includes('没能改：任务中心服务没有在运行'), '说清楚为什么没改成')
    assert.ok(text().includes('你最后说'), '详情还开着，可以接着看或重试')
    assert.notEqual(view.find(card('会话隔离')), null, '别的卡片也还在')
  })
})

test('says why when the board cannot be read, and retries', async () => {
  let broken = true
  const host = mockHost({ requests: { 'board.get': () => { if (broken) throw new Error('任务中心服务没有在运行'); return fresh() } } })
  await withPanel(host, async (view, text) => {
    assert.ok(text().includes('任务中心服务没有在运行'))
    broken = false
    await view.press({ type: 'Button', text: '重试' })
    assert.notEqual(view.find(card('会话隔离')), null, '重试后列表出来')
  })
})

test('只有 worker 和智能体之间往来的会话：只给主人看事项，不摆那些往来', async () => {
  const chatter: Topic = {
    id: 'demo-orca:x', env: 'demo-orca', envDisplay: 'demo-orca', bot: '示例助手 - 产研团队 - demo', lane: 'working', effectiveLane: 'working',
    fallbackTitle: '迭代 1 并行开发', doing: '事项在推进（2 小时前有更新）', ownerTalk: false, lastActivityAt: NOW - 60000, flags: [],
    lastUser: null, lastAssistant: null, items: [{ number: 55, title: '迭代 1：按 5 条泳道并行开发', status: 'in_progress' }],
  }
  const board: BoardView = { generatedAt: NOW - 60000, topics: [chatter] }
  const host = mockHost({ requests: { 'board.get': () => board, 'topic.user': () => ({ ok: true, message: '已更新' }) } })
  await withPanel(host, async (view, text) => {
    assert.ok(text().includes('1 在做'), '挂着事项的照样列出')
    await view.toggle(card('迭代 1 并行开发'))
    assert.ok(text().includes('事项在推进') && text().includes('第 55 件'), '详情里是事项的进展')
    assert.ok(!text().includes('你最后说') && !text().includes('它最后答'), '不摆「你最后说」「它最后答」')
    assert.ok(text().includes('只有它和 worker、定时任务之间的往来'), '说明为什么没有对话')
    assert.deepEqual(view.errors, [])
  })
})

test('opening a 办完待看 card counts as seen and moves it straight to 办完已阅', async () => {
  const { host, state } = fakeService()
  state.board.topics.push({
    id: 'local:z', env: 'local', envDisplay: '本机', bot: '助手甲 - 开发 - MAC', lane: 'done_unread', effectiveLane: 'done_unread',
    fallbackTitle: '巡检结果', doing: '这一轮已结束', lastActivityAt: NOW - 5000, flags: [],
    lastUser: { text: '查一下' }, lastAssistant: { text: '查完了，一切正常' }, items: [],
  })
  await withPanel(host, async (view, text) => {
    assert.ok(text().includes('1 办完待看'), '先有一张办完待看')
    await view.toggle(card('巡检结果'))
    assert.deepEqual(state.calls[0], { name: 'topic.user', input: { topicId: 'local:z', action: 'seen' } }, '点开就记下已看')
    assert.ok(text().includes('0 办完待看') && text().includes('办完已阅 1'), '指标块和标签当场变：它归到「办完已阅」')
    assert.notEqual(view.find(card('巡检结果')), null, '卡片还开着，不用重新点一次')

    await view.toggle(card('巡检结果'))
    assert.equal(view.find({ type: 'Text', text: '查完了，一切正常' }), null, '再点一下收起')
    await view.press({ type: 'Button', text: /^办完已阅 1$/ })
    assert.notEqual(view.find(card('巡检结果')), null, '点「办完已阅」标签能单独看它')
    assert.deepEqual(view.errors, [])
  })
})
