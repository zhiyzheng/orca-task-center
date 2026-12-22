// 任务中心的侧栏面板：经后台进程读本机任务中心服务，和浏览器页是同一份数据。
//
// 结构分两块：
//   头部（固定不滚动）：设备状态、数据时间、四个彩色指标块、筛选、搜索。随时可点，不用先回列表。
//   内容区（自己滚动）：按板块分组的一列卡片。点卡片就地在下面展开全文，再点一下收起；
//   别的卡片照样往下滚着看，切换板块也只是换这一列的内容。
import {
  atom,
  Badge,
  Box,
  Button,
  Callout,
  Collapsible,
  EmptyState,
  Heading,
  IconButton,
  Input,
  Markdown,
  plugin,
  read,
  RelativeTime,
  Row,
  set,
  Spinner,
  Stack,
  Text,
  type PanelContext,
  type Tone,
} from 'orca'
import type { BoardView, Message, Topic } from './types'

type LaneKey = 'needs_you' | 'working' | 'planned' | 'done_unread' | 'done_read' | 'shelved' | 'idle' | 'archive' | 'ignored' | 'cleared'

/** 各个板块，各有自己的颜色；列表按它分组，指标块、徽章都用同一套颜色。「已忽略多日」只在搜索时出现。 */
const SECTIONS: { key: LaneKey; label: string; tone: Tone; hint: string }[] = [
  { key: 'needs_you', label: '等你确认', tone: 'danger', hint: '它卡在一个只有你能定的问题上。' },
  { key: 'working', label: '在做', tone: 'warning', hint: '它在做，不用你管；停了、报错了会标出来。' },
  { key: 'planned', label: '等你安排', tone: 'neutral', hint: '已经排上但还没开工，等你说开始。' },
  { key: 'done_unread', label: '办完待你看', tone: 'success', hint: '它回了话或事情办完了，你还没看过。' },
  { key: 'done_read', label: '办完已阅', tone: 'success', hint: '办完待看里点开看过的，最新在前。' },
  { key: 'shelved', label: '搁置', tone: 'neutral', hint: '先放着的主题。它回了话，或又有新问题问你时，自动转回。' },
  { key: 'idle', label: '近期', tone: 'neutral', hint: '看过、也没有待办的对话，最近 7 天。' },
  { key: 'archive', label: '更早', tone: 'neutral', hint: '7 天以前的对话。要用时在搜索框里找。' },
  { key: 'ignored', label: '忽略', tone: 'neutral', hint: '不再提醒的主题。它有新问题问你时才会再回来。' },
  { key: 'cleared', label: '已忽略多日', tone: 'neutral', hint: '忽略满 7 天、一直没转回的主题。' },
]
/** 默认并排显示的板块（四个彩色指标块 + 办完已阅）。 */
const MAIN: LaneKey[] = ['needs_you', 'working', 'planned', 'done_unread', 'done_read']
const STATUS: Record<string, string> = {
  needs_you: '等你确认',
  in_progress: '进行中',
  waiting: '等别人',
  planned: '已计划',
  done: '已完成',
  canceled: '已取消',
}
const FLAG_WORD: Record<string, string> = {
  stalled_item: '很久没更新',
  no_reply: '没回你',
  api_error: '报错中断',
  waiting_external: '等别人',
}
const NO_USER = '（这段会话里最近没有你的发言）'
const CHUNK = 8000 // 面板里单段文字有上限，长文按行拆开，一字不少
const REFRESH_MS = 30000 // 和浏览器页同样的节奏

const board = atom<BoardView | null>(null)
const failure = atom('')
const lane = atom('all')
const query = atom('')
/** 展开着的卡片：主题 id → 是否展开。点开「办完待看」就算看过，它随即归到「办完已阅」。 */
const expanded = atom<Record<string, boolean>>({})
const histories = atom<Record<string, Message[]>>({})
const notice = atom<{ text: string; kind: 'ok' | 'warn'; undo?: { topicId: string; label: string } } | null>(null)
let noticeTimer: ReturnType<typeof setTimeout> | null = null
let fastUntil = 0 // 手动刷新后的一小段时间里加快轮询，新数据一到就换上

const sectionOf = (key: string) => SECTIONS.find((s) => s.key === key) || SECTIONS[SECTIONS.length - 1]
const titleOf = (t: Topic) => (t.summary && t.summary.title) || t.fallbackTitle || t.chatTitle || '（无标题）'
const statusName = (s: string) => STATUS[s] || s
/** bot 的全名很长（「示例助手 - 产研团队 - demo」），列表里只留第一段。 */
const shortBot = (name: string) => (name || '').split(' - ')[0].trim() || name

function ago(ms?: number): string {
  if (!ms) return ''
  const s = Math.max(0, (Date.now() - ms) / 1000)
  if (s < 60) return '刚刚'
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`
  if (s < 86400) return `${Math.floor(s / 3600)} 小时前`
  return `${Math.floor(s / 86400)} 天前`
}

function waited(ms?: number | null): string {
  if (!ms) return ''
  const mins = Math.max(0, Math.round((Date.now() - ms) / 60000))
  if (mins < 60) return `已等 ${mins} 分钟`
  if (mins < 2880) return `已等 ${Math.round(mins / 60)} 小时`
  return `已等 ${Math.round(mins / 1440)} 天`
}

/** 列表行里的短标记；全文在详情里。 */
function flagNote(t: Topic): string {
  const words: string[] = []
  if (t.effectiveLane === 'needs_you') words.push(waited(t.needsYouSince) || '等你确认')
  for (const f of t.flags || []) if (FLAG_WORD[f.kind]) words.push(FLAG_WORD[f.kind])
  return words.join('，')
}

function matches(t: Topic): boolean {
  const words = read(query).toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return true
  const hay = [
    t.bot,
    t.envDisplay,
    t.chatTitle,
    titleOf(t),
    t.summary && t.summary.what,
    t.summary && t.summary.now,
    t.lastUser && t.lastUser.text,
    t.lastAssistant && t.lastAssistant.text,
    ...((t.user && t.user.tags) || []),
    ...(t.items || []).map((i) => i.title),
  ]
    .join('\n')
    .toLowerCase()
  return words.every((w) => hay.includes(w))
}

/** 顶部的提示条：操作的结果，能撤销的带一个撤销按钮；几秒后自己消失。 */
function flash(text: string, kind: 'ok' | 'warn', undo?: { topicId: string; label: string }): void {
  set(notice, { text, kind, undo })
  if (noticeTimer) clearTimeout(noticeTimer)
  noticeTimer = setTimeout(() => set(notice, null), undo ? 12000 : 7000)
}

function openTopic(t: Topic): void {
  set(expanded, { ...read(expanded), [t.id]: true })
  if (t.effectiveLane === 'done_unread') void markSeen(t) // 点开就算看过：随即归到「办完已阅」
}

function closeTopic(id: string): void {
  const next = { ...read(expanded) }
  delete next[id]
  set(expanded, next)
}

/** 主人点开了「办完待看」里的主题：记下看过的时间并重读，指标块和别的卡片马上跟着变。 */
async function markSeen(t: Topic): Promise<void> {
  try {
    const r = await plugin.request('topic.user', { topicId: t.id, action: 'seen' })
    if (!r.ok) flash(`没能记下「已看」：${r.message}`, 'warn')
  } catch (e) {
    flash(`没能记下「已看」：${(e as Error).message}`, 'warn')
  }
  await load()
}

export async function load(): Promise<void> {
  try {
    set(board, await plugin.request('board.get'))
    set(failure, '')
  } catch (e) {
    set(failure, (e as Error).message || String(e))
  }
}

/** 刷新：让服务立刻重新采集一轮，并把最新看板带回来；之后一小段时间加快轮询。 */
async function refresh(): Promise<void> {
  try {
    const r = await plugin.request('board.refresh')
    set(board, r.board)
    set(failure, '')
    fastUntil = Date.now() + 70000
    flash(r.started ? '已开始重新采集，大约半分钟后换成最新数据。' : '已经有一轮采集在跑，稍后自动换成最新数据。', 'ok')
  } catch (e) {
    flash(`没能刷新：${(e as Error).message}`, 'warn')
  }
}

type UserAction = 'shelve' | 'unshelve' | 'ignore' | 'unignore'

async function act(t: Topic, action: UserAction): Promise<void> {
  const title = titleOf(t)
  try {
    const r = await plugin.request('topic.user', { topicId: t.id, action })
    if (!r.ok) return flash(`没能改：${r.message}`, 'warn')
    await load() // 立刻重读：指标块、板块、卡片马上跟着变
    if (action === 'shelve' || action === 'ignore') {
      closeTopic(t.id) // 收到的卡片收起：搁置/忽略后它就不在当前板块里了
      flash(
        action === 'shelve'
          ? `已搁置「${title}」。它回话或又需要你时会自动转回。`
          : `已忽略「${title}」。它有新问题问你时才会再提醒；满 7 天没动静就自动清掉。`,
        'ok',
        { topicId: t.id, label: action === 'shelve' ? '撤销搁置' : '撤销忽略' },
      )
      return
    }
    if (action === 'unshelve' || action === 'unignore') {
      closeTopic(t.id)
      flash(action === 'unshelve' ? `已取消搁置「${title}」。` : `已取消忽略「${title}」。`, 'ok')
      return
    }
  } catch (e) {
    flash(`没能改：${(e as Error).message}`, 'warn')
  }
}

async function undo(): Promise<void> {
  const n = read(notice)
  if (!n || !n.undo) return
  const { topicId, label } = n.undo
  set(notice, null)
  try {
    const r = await plugin.request('topic.user', { topicId, action: label === '撤销搁置' ? 'unshelve' : 'unignore' })
    r.ok ? flash('已撤销。', 'ok') : flash(`没能撤销：${r.message}`, 'warn')
  } catch (e) {
    flash(`没能撤销：${(e as Error).message}`, 'warn')
  }
  await load()
}

async function open(t: Topic, target: 'chat' | 'item', number?: number): Promise<void> {
  try {
    const r = await plugin.request('topic.open', number === undefined ? { topicId: t.id, target } : { topicId: t.id, target, number })
    if (r.ok === false) flash(`没能打开：${r.error || '未知原因'}`, 'warn')
    else if (r.how === 'remote-chat')
      flash(
        `远端智能体的这个会话只能在它那台机器上直接打开：已让那边开好，本机先跳到它的 Home。在那边的终端执行可以直达：${r.command || ''}`,
        'warn',
      )
    else if (r.how === 'home') flash('已打开它的 Home 会话。', 'ok')
  } catch (e) {
    flash(`没能打开：${(e as Error).message}`, 'warn')
  }
}

async function loadHistory(id: string): Promise<void> {
  let messages: Message[]
  try {
    messages = (await plugin.request('topic.history', { topicId: id })).messages
  } catch (e) {
    messages = [{ role: 'error', text: `读不到完整对话：${(e as Error).message}` }]
  }
  set(histories, { ...read(histories), [id]: messages })
}

/** 长文按行拆成几段，每段都在面板的单段上限之内，一字不少。 */
function Paragraphs({ text }: { text: string }) {
  const parts: string[] = []
  let buf = ''
  for (const line of String(text || '').split('\n')) {
    if (buf && buf.length + line.length + 1 > CHUNK) {
      parts.push(buf)
      buf = ''
    }
    buf += (buf ? '\n' : '') + line
    while (buf.length > CHUNK) {
      parts.push(buf.slice(0, CHUNK))
      buf = buf.slice(CHUNK)
    }
  }
  if (buf) parts.push(buf)
  if (!parts.length) return null
  return (
    <Stack gap="none">
      {parts.map((p, i) => (
        <Text key={i} size="sm">
          {p}
        </Text>
      ))}
    </Stack>
  )
}

/** 智能体的回复按 Markdown 排版；太长的退成纯文本分段，内容不丢。 */
function Reply({ text }: { text: string }) {
  if (!text) return null
  return text.length <= 12000 ? <Markdown content={text} /> : <Paragraphs text={text} />
}

/** 彩色指标块：本身就是筛选按钮。平时是该板块颜色的底色，选中时变成实心；再点一下回到全部。 */
function Tile({ laneKey, label, n, tone }: { laneKey: LaneKey; label: string; n: number; tone: Tone }) {
  const active = read(lane) === laneKey
  const onPress = () => set(lane, active ? 'all' : laneKey)
  return active ? (
    <Box>
      <Button size="sm" variant="solid" tone={tone} onPress={onPress}>
        {`${n} ${label}`}
      </Button>
    </Box>
  ) : (
    <Box background={tone} border radius="md">
      <Button size="sm" variant="ghost" onPress={onPress}>
        {`${n} ${label}`}
      </Button>
    </Box>
  )
}

function Chip({ value, label }: { value: string; label: string }) {
  // 「更早」归在「近期」名下：翻旧账时「近期」这个按钮保持选中
  const active = read(lane) === value || (value === 'idle' && read(lane) === 'archive')
  // 再点一下选中的，就回到默认的四个板块一起看（「近期」例外：它点一下是从「更早」回「近期」）
  const onPress = () => set(lane, active && value !== 'idle' ? 'all' : value)
  return (
    <Button size="xs" variant={active ? 'solid' : 'ghost'} tone={active ? 'accent' : undefined} onPress={onPress}>
      {label}
    </Button>
  )
}

/** 头部：始终看得见、随时可点的那一块。不随列表滚动，切板块、搜索都不用先回列表。 */
function Header({ b }: { b: BoardView }) {
  const all = b.topics || []
  const n = (k: string) => all.filter((t) => t.effectiveLane === k).length // 和列表一样按主题现数
  return (
    <Box direction="column" gap="xs" background="muted" border radius="md" padding="sm">
      <Row justify="between" align="center">
        <Row gap="xs" align="center" wrap>
          <Heading level={2}>任务中心</Heading>
        </Row>
        <IconButton icon="refresh" label="刷新" tooltip="让服务重新采集一轮，读最新的看板" variant="ghost" onPress={() => void refresh()} />
      </Row>
      <Row gap="xs" wrap align="center">
        {(b.coverage || []).map((c) => (
          <Badge key={c.env} tone={c.ok ? 'success' : 'danger'}>
            {c.ok ? `${c.display} ✓` : `${c.display} ✗`}
          </Badge>
        ))}
        <Text size="xs" muted>
          数据 <RelativeTime at={b.generatedAt || Date.now()} />
          更新
        </Text>
      </Row>
      <Box columns={2} gap="xs">
        <Tile laneKey="needs_you" label="等你确认" n={n('needs_you')} tone="danger" />
        <Tile laneKey="working" label="在做" n={n('working')} tone="warning" />
        <Tile laneKey="planned" label="等你安排" n={n('planned')} tone="neutral" />
        <Tile laneKey="done_unread" label="办完待看" n={n('done_unread')} tone="success" />
      </Box>
      <Row gap="xs" wrap>
        {read(lane) === 'all' ? null : <Chip value="all" label="‹ 全部一起看" />}
        <Chip value="done_read" label={`办完已阅 ${n('done_read')}`} />
        <Chip value="shelved" label={`搁置 ${n('shelved')}`} />
        <Chip value="idle" label={`近期 ${n('idle')}`} />
        <Chip value="ignored" label={`忽略 ${n('ignored')}`} />
      </Row>
      <Input
        label="搜索"
        labelHidden
        placeholder="搜索主题、你说过的话、智能体"
        type="search"
        value={read(query)}
        onChange={(v) => set(query, v)}
      />
    </Box>
  )
}

/** 一张卡片：标题行点一下就地在下面展开全文，再点一下收起。 */
function TopicCard({ t }: { t: Topic }) {
  const meta = [shortBot(t.bot), t.envDisplay === '本机' ? '' : t.envDisplay, ago(t.lastActivityAt)].filter(Boolean).join(' · ')
  const note = flagNote(t)
  const open = !!read(expanded)[t.id]
  return (
    <Collapsible
      title={titleOf(t)}
      description={note ? `${meta}　${note}` : meta}
      open={open}
      onChange={(next) => (next ? openTopic(t) : closeTopic(t.id))}
    >
      <Box paddingY="sm">
        <DetailBody t={t} />
      </Box>
    </Collapsible>
  )
}

/** 列表：按板块分组，每组一条彩色标题条。搜索时连近期、更早和忽略里的主题一起找。 */
function TopicList({ b }: { b: BoardView }) {
  const all = b.topics || []
  const want = read(lane)
  const searching = read(query).trim().length > 0
  const sections = searching ? SECTIONS : want === 'all' ? SECTIONS.filter((s) => MAIN.includes(s.key)) : [sectionOf(want)]
  const groups = sections
    .map((section) => ({
      section,
      // 每个板块里都按最近活动时间倒序，最新的在最上面
      topics: all.filter((t) => t.effectiveLane === section.key && matches(t)).sort((a, b) => (b.lastActivityAt || 0) - (a.lastActivityAt || 0)),
    }))
    .filter((g) => g.topics.length > 0)
  const older = all.filter((t) => t.effectiveLane === 'archive').length
  const tail =
    searching ? null : want === 'idle' && older ? (
      <Box>
        <Button size="xs" variant="ghost" onPress={() => set(lane, 'archive')}>
          更早的对话 {older} 个 ›
        </Button>
      </Box>
    ) : want === 'archive' ? (
      <Box>
        <Button size="xs" variant="ghost" onPress={() => set(lane, 'idle')}>
          ‹ 回到近期
        </Button>
      </Box>
    ) : null
  if (!groups.length && !tail) {
    return (
      <EmptyState
        icon="search"
        title={searching ? '没有搜到' : '这一部分没有主题'}
        description={searching ? '换个词试试。搜索会连近期、更早和忽略里的主题一起找。' : sectionOf(want).hint}
      />
    )
  }
  return (
    <Stack gap="sm">
      {groups.map(({ section, topics }) => (
        <Box key={section.key} direction="column">
          <Box direction="row" background={section.tone} paddingX="sm" paddingY="xs" radius="sm" justify="between" align="center">
            <Text size="sm" weight="semibold">
              {section.label}
            </Text>
            <Text size="xs" muted>
              {topics.length}
            </Text>
          </Box>
          <Stack gap="xs">
            {topics.map((t) => (
              <TopicCard key={t.id} t={t} />
            ))}
          </Stack>
        </Box>
      ))}
      {tail}
    </Stack>
  )
}

function Label({ text, tone }: { text: string; tone: Tone }) {
  return (
    <Box>
      <Badge tone={tone}>{text}</Badge>
    </Box>
  )
}

/** 卡片展开后的全文：操作条放在最前面，不用往下翻就能搁置、忽略、回到 Orca。 */
function DetailBody({ t }: { t: Topic }) {
  const ask = (t.items || []).find((i) => i.status === 'needs_you')
  const others = (t.items || []).filter((i) => i.status !== 'needs_you')
  const hist = read(histories)[t.id]
  const shown = hist ? hist.slice(-40) : null
  const shelf = t.effectiveLane === 'shelved'
  const ignored = t.effectiveLane === 'ignored'
  const section = sectionOf(t.effectiveLane)
  const primary = ask ? (
    <Button size="sm" tone="danger" icon="open-external" onPress={() => void open(t, 'item', ask.number)}>
      去回答
    </Button>
  ) : (
    <Button size="sm" icon="open-external" onPress={() => void open(t, 'chat')}>
      回到 Orca 接着说
    </Button>
  )
  return (
    <Box direction="column" gap="sm">
      <Stack gap="xs">
        <Row gap="xs" align="center" wrap>
          <Badge tone={section.tone}>{section.label}</Badge>
          <Text size="xs" muted>
            {shortBot(t.bot)} · {t.envDisplay}
            {t.lastActivityAt ? ' · ' : ''}
            {t.lastActivityAt ? <RelativeTime at={t.lastActivityAt} /> : null}
          </Text>
        </Row>
        {t.stale ? (
          <Text size="xs" tone="warning">
            这台机器这一轮没连上，显示的是旧数据
          </Text>
        ) : null}
        {t.user && t.user.returnedAt ? (
          <Text size="xs" muted>
            转回来了：{t.user.returnedReason === 'needs_you' ? '它有新问题问你' : '它回了话'}
          </Text>
        ) : null}
        {(t.flags || []).map((f) => (
          <Callout key={f.kind} tone={f.kind === 'api_error' ? 'danger' : 'warning'}>
            {f.text}
          </Callout>
        ))}
      </Stack>

      {ask ? (
        <Box direction="column" gap="xs" background="danger" border="danger" radius="md" padding="sm">
          <Row justify="between" align="center">
            <Text weight="semibold">等你定</Text>
            <Text size="xs">{waited(t.needsYouSince)}</Text>
          </Row>
          <Paragraphs text={ask.gist || ''} />
          {(ask.decisions || []).map((d) => (
            <Stack key={d.question} gap="xs">
              <Text weight="medium">{d.question}</Text>
              <Row gap="xs" wrap>
                {(d.options || []).map((o) => (
                  <Badge key={o.label} tone={o.recommended ? 'success' : 'neutral'}>
                    {/* bot 自己给的选项名里常带着「（推荐）」，这里统一由标签来表示，免得重复 */}
                    {String(o.label || '').replace(/[（(]推荐[)）]\s*$/, '')}
                    {o.recommended ? ' · 推荐' : ''}
                  </Badge>
                ))}
              </Row>
            </Stack>
          ))}
          {!(ask.decisions || []).length
            ? (t.pendingQuestions || []).map((q) => (
                <Text key={q} weight="medium">
                  {q}
                </Text>
              ))
            : null}
          <Box>{primary}</Box>
        </Box>
      ) : null}

      <Box direction="column" gap="xs" background="muted" radius="md" paddingX="sm" paddingY="sm">
        <Row gap="xs" wrap>
          {ask ? null : primary}
          {ignored ? null : (
            <Button
              size="sm"
              variant="outline"
              tooltip="先放着：它回了话，或又有新问题问你时，自动转回原来的板块"
              onPress={() => void act(t, shelf ? 'unshelve' : 'shelve')}
            >
              {shelf ? '取消搁置' : '搁置'}
            </Button>
          )}
          {shelf ? null : (
            <Button
              size="sm"
              variant="outline"
              tooltip="不再提醒：只有它有新问题问你时才再出现"
              onPress={() => void act(t, ignored ? 'unignore' : 'ignore')}
            >
              {ignored ? '取消忽略' : '忽略'}
            </Button>
          )}
        </Row>
        <Text size="xs" muted>
          搁置：回了话或有新问题就转回　·　忽略：有新问题才提醒
        </Text>
      </Box>

      {t.summary ? (
        <Box direction="column" gap="xs">
          <Label text="3 行小结" tone="neutral" />
          <Text size="sm">要什么：{t.summary.what}</Text>
          <Text size="sm">现在：{t.summary.now}</Text>
          <Text size="sm">等谁：{t.summary.waiting}</Text>
        </Box>
      ) : null}

      <Box direction="column" gap="xs">
        <Label text="它现在在做什么" tone="neutral" />
        <Paragraphs
          text={[t.doing || '', ...others.map((i) => `第 ${i.number} 件「${i.title}」：${statusName(i.status)}`)].filter(Boolean).join('\n')}
        />
      </Box>
      {t.ownerTalk === false ? (
        // 这个会话里最近只有它和 worker、定时任务之间的往来：那些不摆给主人看，只留事项
        <Text size="xs" muted>
          这个会话里最近没有你的发言，只有它和 worker、定时任务之间的往来；那些不在这里显示，只列它挂着的事项。
        </Text>
      ) : (
        <Box direction="column" gap="xs">
          <Label text="你最后说" tone="neutral" />
          <Paragraphs text={t.lastUser ? t.lastUser.text : NO_USER} />
        </Box>
      )}
      {t.ownerTalk === false ? null : (
        <Box direction="column" gap="xs">
          <Label text="它最后答" tone="success" />
          {t.lastAssistant ? <Reply text={t.lastAssistant.text} /> : <Text muted size="sm">（它还没有回复）</Text>}
        </Box>
      )}

      {(t.items || []).length ? (
        <Collapsible title={`挂着的事项（${(t.items || []).length}）`}>
          <Stack gap="sm">
            {(t.items || []).map((i) => (
              <Stack key={i.number} gap="xs">
                <Row gap="xs" align="center">
                  <Badge tone={i.status === 'needs_you' ? 'danger' : i.status === 'in_progress' ? 'warning' : i.status === 'done' ? 'success' : 'neutral'}>
                    {statusName(i.status)}
                  </Badge>
                  <Text size="sm" weight="medium">
                    第 {i.number} 件 · {i.title}
                  </Text>
                </Row>
                {i.description ? <Paragraphs text={i.description} /> : null}
                {i.doneMeans ? (
                  <Text size="xs" muted>
                    完成标准：{i.doneMeans}
                  </Text>
                ) : null}
              </Stack>
            ))}
          </Stack>
        </Collapsible>
      ) : null}

      <Collapsible
        title="完整对话"
        onChange={(open) => {
          if (open && !hist) void loadHistory(t.id)
        }}
      >
        {shown ? (
          <Stack gap="sm">
            {shown.map((m, i) => (
              <Stack key={i} gap="xs">
                <Text size="xs" muted tone={m.role === 'error' ? 'danger' : undefined}>
                  {m.role === 'user' ? '你' : m.role === 'error' ? '报错' : '它'}
                </Text>
                {m.role === 'assistant' ? <Reply text={m.text} /> : <Paragraphs text={m.text} />}
              </Stack>
            ))}
          </Stack>
        ) : (
          <Text muted size="xs">
            正在读取…
          </Text>
        )}
      </Collapsible>
    </Box>
  )
}

/** Runs once before the first render; what it pushes to `subscriptions` ends with the panel. */
export function setup(ctx: PanelContext): void {
  void load()
  const timer = setInterval(() => {
    if (read(ctx.visible)) void load()
  }, REFRESH_MS)
  const quick = setInterval(() => {
    if (Date.now() < fastUntil && read(ctx.visible)) void load()
  }, 5000)
  ctx.subscriptions.push({
    dispose: () => {
      clearInterval(timer)
      clearInterval(quick)
    },
  })
}

export default function Panel() {
  const b = read(board)
  const err = read(failure)
  const note = read(notice)
  if (!b) {
    return (
      <Stack gap="sm">
        <Heading level={2}>任务中心</Heading>
        {err ? <Callout tone="danger" title="读不到看板">{err}</Callout> : <Spinner label="正在读取看板" />}
        {err ? <Button onPress={() => void load()}>重试</Button> : null}
      </Stack>
    )
  }
  return (
    <Box direction="column" gap="sm" height="100%">
      <Header b={b} />
      {b.serviceError ? <Callout tone="warning">{`上一轮采集出错：${b.serviceError}`}</Callout> : null}
      {note ? (
        <Callout tone={note.kind === 'warn' ? 'warning' : 'success'}>
          <Box direction="column" gap="xs">
            <Text size="sm">{note.text}</Text>
            {note.undo ? (
              <Box>
                <Button size="xs" variant="outline" onPress={() => void undo()}>
                  {note.undo.label}
                </Button>
              </Box>
            ) : null}
          </Box>
        </Callout>
      ) : null}
      {/* 内容区：占掉头部以下的全部高度，自己滚动。卡片就地在行下展开，别的卡片接着往下滚着看。 */}
      <Box direction="column" gap="sm" grow shrink scroll="y" background="card" border radius="md" padding="sm">
        <TopicList b={b} />
      </Box>
    </Box>
  )
}
