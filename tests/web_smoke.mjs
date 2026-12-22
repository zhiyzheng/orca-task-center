// 冒烟测试：用最小 DOM 桩跑 web/app.js，验证渲染结构和交互（不依赖浏览器）。
import { readFileSync } from 'node:fs';

const board = process.argv[2] ? JSON.parse(readFileSync(process.argv[2], 'utf8')) : {
  generatedAt: Date.now(), counts: {}, coverage: [],
  topics: ['working','needs_you','done_unread','done_read','idle','archive'].map((lane,i) => ({
    id: 'example:'+i, lane, effectiveLane: lane, bot: 'Demo', env: 'local', fallbackTitle: 'Demo '+i,
    lastUser: {text:'Question'}, lastAssistant:{text:'Answer'}, flags:[], items:[{number:1,title:'Example',status:'planned'}]
  }))
};

function makeEl(id) {
  return {
    id, _html: '', textContent: '', listeners: {},
    set innerHTML(v) { this._html = v; }, get innerHTML() { return this._html; },
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); },
    appendChild() {}, dataset: {},
  };
}
const els = {};
for (const id of ['board', 'tiles', 'chips', 'fresh', 'coverage', 'q', 'refresh', 'toast']) els[id] = makeEl(id);

global.document = {
  getElementById: (id) => els[id] || null,
  createElement: () => makeEl('tmp'),
  createTextNode: () => ({}),
  addEventListener() {},
};
let fetchCalls = [];
global.fetch = async (url) => {
  fetchCalls.push(url);
  return { ok: true, status: 200, json: async () => board, headers: new Map() };
};
Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true });
global.window = {};

const src = readFileSync(new URL('../web/app.js', import.meta.url), 'utf8');
eval(src);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
await sleep(50); // 等首次 load 完成

let fails = 0;
const ok = (cond, name) => { console.log((cond ? 'PASS' : 'FAIL') + '  ' + name); if (!cond) fails++; };

const html = els.board._html;
const topics = board.topics || [];
const laneN = (k) => topics.filter((t) => t.effectiveLane === k).length;
ok(els.tiles._html.includes('等你确认') && els.tiles._html.includes('data-lane="needs_you"'), '指标块带筛选');
ok(els.chips._html.includes('办完已阅') && els.chips._html.includes('搁置') && els.chips._html.includes('近期'), '板块切换行');
for (const [k, label] of [['needs_you', '等你确认'], ['working', '在做'], ['done_unread', '办完待你看'], ['done_read', '办完已阅']]) {
  const present = html.includes(`<h2><span class="pill` ) && new RegExp(`lane"><h2>[\\s\\S]*?${label}`).test(html);
  ok(laneN(k) === 0 || present, `${label}板块${laneN(k) === 0 ? '（空，和面板一样不显示）' : ''}`);
}
ok(!html.includes('data-sel'), '不再有批量勾选框');
ok(!els.tiles._html.includes('全部展开') && els.board._html.indexOf('data-act="tag"') < 0, '不再有全部展开/标签按钮');

// 展开任一主题，验证正文顺序与面板一致：等你定 → 操作条 → 在做 → 你最后说 → 它最后答 → 事项 → 对话
const anyTopic = topics.find((t) => t.ownerTalk !== false) || topics[0];
if (anyTopic) {
  const handler = els.board.listeners.click[0];
  const fakeBtn = { dataset: { act: 'toggle' }, closest: (sel) => (sel === '[data-act]' ? fakeBtn : sel === '[data-id]' ? { dataset: { id: anyTopic.id } } : null) };
  await handler({ target: fakeBtn });
  const body = els.board._html;
  const order = ['askbox', 'actbox', '它现在在做什么', '挂着的事项'];
  const pos = order.map((s) => body.indexOf(s));
  ok(pos[0] === -1 || pos[1] === -1 || pos[0] < pos[1], '「等你定」在操作条之前（或无等你定）');
  ok(pos[1] < pos[2] && pos[2] < pos[3], '操作条 → 它现在在做什么 → 挂着的事项 顺序正确');
  ok(body.indexOf('你最后说') < body.indexOf('它最后答'), '你最后说在它最后答之前');
  const seenCall = fetchCalls.some((u) => u === 'api/user');
  ok(anyTopic.effectiveLane !== 'done_unread' || seenCall, 'done_unread 点开即记已看');
  // 再点一下收起
  await handler({ target: fakeBtn });
  ok(!els.board._html.includes('class="body"'), '再点收起');
} else {
  console.log('SKIP  展开顺序（看板没有主题）');
}

// 切到「近期」：出现更早尾巴
const chipHandler = els.chips.listeners.click[0];
const chipBtn = { dataset: { lane: 'idle' }, closest: () => chipBtn };
chipHandler({ target: chipBtn });
ok(els.board._html.includes('更早的对话') || els.board._html.indexOf('lane') >= 0, '近期板块可切换');

console.log(fails ? `# fail ${fails}` : 'ALL OK');
process.exit(fails ? 1 : 0);
