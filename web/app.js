/* 任务中心看板：和 Orca 面板同一套交互 —— 头部指标块点选筛选、办完已阅/搁置/近期/忽略切换板块、
   卡片点一下就地展开、再点收起；办完待看里点开即算看过，自动移到「办完已阅」。文字一律全文，不截断。 */
(() => {
  'use strict';

  const LANES = [
    { key: 'needs_you', label: '等你确认', dot: 'crit', hint: '它卡在一个只有你能定的问题上' },
    { key: 'working', label: '在做', dot: '', hint: '它在做，不用你管；停了、报错了会标出来' },
    { key: 'planned', label: '等你安排', dot: 'plan', hint: '已经排上但还没开工，等你说开始' },
    { key: 'done_unread', label: '办完待你看', dot: 'done', hint: '点开看全文就算看过，自动移到「办完已阅」' },
    { key: 'done_read', label: '办完已阅', dot: 'done', hint: '办完待看里点开看过的，最新在前' },
    { key: 'shelved', label: '搁置', dot: 'shelf', hint: '先放着的主题。它回了话，或又有新问题问你时，自动转回' },
    { key: 'idle', label: '近期', dot: 'idle', hint: '看过、也没有待办的对话，最近 7 天' },
    { key: 'archive', label: '更早', dot: 'idle', hint: '7 天以前的对话。要用时在搜索框里找' },
    { key: 'ignored', label: '忽略', dot: 'idle', hint: '不再提醒的主题。它有新问题问你时才会再回来' },
    { key: 'cleared', label: '已忽略多日', dot: 'idle', hint: '忽略满 7 天、一直没转回的主题。要用时在搜索框里找' },
  ];
  const MAIN = ['needs_you', 'working', 'planned', 'done_unread', 'done_read'];
  const CHIPS = ['done_read', 'shelved', 'idle', 'ignored'];
  const FLAG_WORD = { stalled_item: '很久没更新', no_reply: '没回你', api_error: '报错中断', waiting_external: '等别人' };
  const ITEM_STATUS = { needs_you: '等你确认', in_progress: '进行中', waiting: '等别人', planned: '已计划', done: '已完成', canceled: '已取消' };
  const S = { board: null, q: '', lane: 'all', open: new Set(), closed: new Set() };

  /* ---------- 小工具 ---------- */
  const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const num = (v, unit) => `${v < 10 ? v.toFixed(1).replace(/\.0$/, '') : Math.floor(v)} ${unit}`;
  const shortBot = (name) => (name || '').split(' - ')[0].trim() || name;

  function rel(ms) {
    if (!ms) return '—';
    const s = (Date.now() - ms) / 1000;
    if (s < 60) return '刚刚';
    if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
    if (s < 86400) return `${num(s / 3600, '小时')}前`;
    return `${num(s / 86400, '天')}前`;
  }

  function waited(ms) {  // 「已等」不足两天按小时说，26 小时比 1.1 天清楚
    if (!ms) return '';
    const mins = Math.max(0, Math.round((Date.now() - ms) / 60000));
    if (mins < 60) return `已等 ${mins} 分钟`;
    if (mins < 2880) return `已等 ${Math.round(mins / 60)} 小时`;
    return `已等 ${Math.round(mins / 1440)} 天`;
  }

  const optLabel = (o) => esc(String(o.label || '').replace(/[（(]推荐[)）]\s*$/, ''));

  function abs(ms) {
    const d = new Date(ms), p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  let toastTimer = null;
  /** 底部的提示条：说清做了什么、接下来会怎样；能撤销的带一个撤销按钮。 */
  function toast(text, ms = 7000, undo = null) {
    const el = document.getElementById('toast');
    el.textContent = text;
    if (undo) {
      const b = document.createElement('button');
      b.className = 'toast-undo';
      b.textContent = undo.label;
      b.addEventListener('click', async () => {
        el.classList.add('hidden');
        try { await post('api/user', { topicId: undo.topicId, action: undo.action }); } catch (e) { toast('撤销失败：' + e.message); }
        await load(true);
      });
      el.appendChild(document.createTextNode(' '));
      el.appendChild(b);
    }
    el.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('hidden'), ms);
  }

  /* ---------- Markdown（先整体转义，再按子集加标签，所以原文里的 HTML 不会被执行） ---------- */
  function inline(s) {
    // 行内代码先摘出来占位，这样「**加粗里包着代码**」也能认出来
    const codes = [];
    const text = s.replace(/`([^`\n]+)`/g, (_, c) => { codes.push(c); return `\u0000${codes.length - 1}\u0000`; });
    return text.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>')
      .replace(/(^|[\s（(])\*([^*\n]+)\*(?!\*)/g, '$1<i>$2</i>')
      .replace(/\[([^\]\n]+)\]\([^)\s]+\)/g, '<span class="lnk">$1</span>')
      .replace(/\u0000(\d+)\u0000/g, (_, n) => `<code>${codes[n]}</code>`);
  }

  const SPECIAL = /^(```|\||#{1,6}\s|[-*+]\s|\d+[.)]\s)/;
  const RULE = /^(---+|\*\*\*+|___+)$/;
  const LIST = /^([-*+]|\d+[.)])\s+/;
  const cells = (l) => l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());

  function md(text) {
    const lines = esc(text).replace(/\r/g, '').split('\n');
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const st = lines[i].trim();
      if (!st) { i++; continue; }
      if (st.startsWith('```')) {
        i++; const buf = [];
        while (i < lines.length && !lines[i].trim().startsWith('```')) buf.push(lines[i++]);
        i++; out.push(`<pre>${buf.join('\n')}</pre>`);
        continue;
      }
      if (st.startsWith('|') && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}[\s:|-]*\|?\s*$/.test(lines[i + 1])) {
        const head = cells(st);
        i += 2; const rows = [];
        while (i < lines.length && lines[i].trim().startsWith('|')) rows.push(cells(lines[i++]));
        out.push(`<div class="tw"><table><thead><tr>${head.map((c) => `<th>${inline(c)}</th>`).join('')}</tr></thead><tbody>` +
          `${rows.map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`);
        continue;
      }
      const h = /^(#{1,6})\s+(.*)$/.exec(st);
      if (h) { out.push(`<p class="h"><b>${inline(h[2])}</b></p>`); i++; continue; }
      if (LIST.test(st)) {
        const items = [];
        while (i < lines.length && LIST.test(lines[i].trim())) {
          items.push(`<li>${inline(lines[i].trim().replace(LIST, ''))}</li>`); i++;
        }
        out.push(`<ul>${items.join('')}</ul>`);
        continue;
      }
      if (RULE.test(st)) { out.push('<hr>'); i++; continue; }
      const para = [st]; i++;
      while (i < lines.length && lines[i].trim() && !SPECIAL.test(lines[i].trim()) && !RULE.test(lines[i].trim())) para.push(lines[i++].trim());
      out.push(`<p>${inline(para.join('\n')).replace(/\n/g, '<br>')}</p>`);
    }
    return out.join('');
  }

  /* ---------- 与面板同一套口径 ---------- */
  const laneOf = (key) => LANES.find((l) => l.key === key) || LANES[LANES.length - 1];
  const titleOf = (t) => (t.summary && t.summary.title) || t.fallbackTitle || t.chatTitle || '（无标题）';
  const pill = (lane) => `<span class="pill ${lane.dot}"><i class="dot"></i>${lane.label}</span>`;
  const ownerMsgs = (t) => (t.messages || []).filter((m) => m.role === 'user' && m.owner !== false);

  /** 列表行里的短标记；全文在展开后的详情里。 */
  function flagNote(t) {
    const words = [];
    if (t.effectiveLane === 'needs_you') words.push(waited(t.needsYouSince) || '等你确认');
    for (const f of t.flags || []) if (FLAG_WORD[f.kind]) words.push(FLAG_WORD[f.kind]);
    return words.join('，');
  }

  function matches(t) {
    const words = S.q.toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return true;
    const hay = [t.bot, t.envDisplay, t.chatTitle, titleOf(t), t.summary && t.summary.what, t.summary && t.summary.now,
      t.lastUser && t.lastUser.text, t.lastAssistant && t.lastAssistant.text,
      ...((t.user && t.user.tags) || []), ...(t.items || []).map((i) => i.title)].join('\n').toLowerCase();
    return words.every((w) => hay.includes(w));
  }

  function noUserText(t) {
    if (t.transcriptSkipped) {
      return '<span class="muted">这个会话比较久，还没取全文。</span> <button data-act="read">读取全文</button>';
    }
    return '<span class="muted">（这段会话里最近没有你的发言）</span>';
  }

  /* ---------- 渲染 ---------- */
  const boardEl = document.getElementById('board');

  function itemHTML(it) {
    const links = (it.links || []).filter((l) => /^(https?|orca):\/\//i.test(l.url)).map((l) => `<a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.title || l.url)}</a>`).join('、');
    const detail = [it.description, it.doneMeans ? `完成标准：${it.doneMeans}` : ''].filter(Boolean).join('\n\n');
    return `<div class="item"><span class="st ${esc(it.status)}">${esc(ITEM_STATUS[it.status] || it.status)}</span>第 ${it.number} 件 · ${esc(it.title)}` +
      `${it.gist ? `<pre>${esc(it.gist)}</pre>` : ''}${detail ? `<details><summary>说明与完成标准</summary><pre>${esc(detail)}</pre></details>` : ''}` +
      `${links ? `<div>关联：${links}</div>` : ''}</div>`;
  }

  function historyHTML(t) {
    const msgs = (t.messages || []).filter((m) => m.role !== 'user' || m.owner !== false);
    if (msgs.length <= 2) return '';
    const body = msgs.map((m) => {
      if (m.role === 'user') return `<div class="m you"><span class="who2">你</span>${esc(m.text)}</div>`;
      if (m.role === 'error') return `<div class="m err"><span class="who2">报错</span>${esc(m.text)}</div>`;
      return `<div class="m md"><span class="who2">它</span>${md(m.text)}</div>`;
    }).join('');
    return `<details class="hist"><summary>看完整对话（你 ${ownerMsgs(t).length} 句）</summary><div class="msgs">${body}</div></details>`;
  }

  function cardHTML(t) {
    const lane = laneOf(t.effectiveLane);
    const note = flagNote(t);
    // 默认全收着，点一下就地展开、再点收起（和 Orca 面板一致）
    const open = S.open.has(t.id) && !S.closed.has(t.id);
    const ask = (t.items || []).find((i) => i.status === 'needs_you');
    const others = (t.items || []).filter((i) => i.status !== 'needs_you');
    const shelf = t.effectiveLane === 'shelved';
    const ignored = t.effectiveLane === 'ignored';
    const items = t.items || [];
    const u = t.lastUser, a = t.lastAssistant;
    const doing = [t.doing, ...others.map((i) => `第 ${i.number} 件「${i.title}」${ITEM_STATUS[i.status] || i.status}`)].join('\n');

    const head = `<div class="chead" data-act="toggle">
        ${pill(lane)}<b class="who">${esc(shortBot(t.bot))}</b>` +
        (t.envDisplay === '本机' ? '' : `<span class="env">${esc(t.envDisplay)}</span>`) +
        `<span class="ttl">${esc(titleOf(t))}</span>` +
        (note ? `<span class="note">${esc(note)}</span>` : '') +
        `<span class="ago" title="${abs(t.lastActivityAt || 0)}">${rel(t.lastActivityAt)}</span>
      </div>`;

    const body = open ? `<div class="body">
        ${t.stale ? '<div class="callout warn">这台机器这一轮没连上，显示的是旧数据</div>' : ''}
        ${t.user && t.user.returnedAt ? `<div class="note">转回来了：${t.user.returnedReason === 'needs_you' ? '它有新问题问你' : '它回了话'}</div>` : ''}
        ${(t.flags || []).map((f) => `<div class="callout ${f.kind === 'api_error' ? 'danger' : 'warn'}">${esc(f.text)}</div>`).join('')}

        ${ask ? `<div class="askbox"><div class="askhead"><b>等你定</b><span class="muted">${esc(waited(t.needsYouSince))}</span></div>` +
          (ask.gist ? `<pre>${esc(ask.gist)}</pre>` : '') +
          (ask.decisions || []).map((d) => `<p class="q"><b>${esc(d.question)}</b></p><div class="opts">${(d.options || []).map((o) =>
            `<span class="chipopt ${o.recommended ? 'rec' : ''}">${optLabel(o)}${o.recommended ? '<span class="rtag">推荐</span>' : ''}</span>`).join('')}</div>`).join('') +
          (!(ask.decisions || []).length && (t.pendingQuestions || []).length ? t.pendingQuestions.map((q) => `<p class="q"><b>${esc(q)}</b></p>`).join('') : '') +
          `<button class="pri" data-act="open-item" data-n="${ask.number}">去回答 ↗</button></div>` : ''}

        <div class="actbox">
          ${ask ? '' : '<button class="pri" data-act="open">回到 Orca 接着说 ↗</button>'}
          ${ignored ? '' : `<button data-act="${shelf ? 'unshelve' : 'shelve'}" title="先放着：它回了话，或又有新问题问你时，自动转回原来的板块">${shelf ? '取消搁置' : '搁置'}</button>`}
          ${shelf ? '' : `<button data-act="${ignored ? 'unignore' : 'ignore'}" title="不再提醒：只有它有新问题问你时才再出现">${ignored ? '取消忽略' : '忽略'}</button>`}
          <span class="hint muted">搁置：回了话或有新问题就转回　·　忽略：有新问题才提醒</span>
        </div>

        ${t.summary ? `<div class="sum"><span class="tag">3 行小结</span><div><span>要什么</span><div>${esc(t.summary.what)}</div></div>` +
          `<div><span>现在</span><div>${esc(t.summary.now)}</div></div><div><span>等谁</span><div>${esc(t.summary.waiting)}</div></div></div>` : ''}
        <div class="row"><span class="lab">它现在在做什么</span><div class="val">${esc(doing)}</div></div>
        ${t.ownerTalk === false ? '<div class="row"><span class="lab">对话</span><div class="val muted">这个会话里最近没有你的发言，只有它和 worker、定时任务之间的往来；那些不在这里显示，只列它挂着的事项。</div></div>' : `
        <div class="row"><span class="lab">你最后说</span><div class="val">${u ? esc(u.text) : noUserText(t)}</div></div>
        <div class="row"><span class="lab">它最后答</span><div class="val md">${a ? md(a.text) : '（它还没有回复）'}</div></div>`}
        ${items.length ? `<details class="items"><summary>挂着的事项（${items.length}）</summary>${items.map(itemHTML).join('')}</details>` : ''}
        ${historyHTML(t)}
      </div>` : '';
    return `<article class="card ${esc(t.effectiveLane)} ${t.stale ? 'stale' : ''}" data-id="${esc(t.id)}">${head}${body}</article>`;
  }

  function backgroundHTML(b) {
    const rows = (b.background || []).slice().sort((x, y) => (y.lastRunAt || 0) - (x.lastRunAt || 0));
    const byBot = {};
    for (const a of rows) (byBot[a.bot] = byBot[a.bot] || []).push(a);
    const lines = Object.keys(byBot).map((bot) => `<div>${esc(bot)}：${byBot[bot].map((a) =>
      `${esc(a.name)}${a.enabled ? '' : '（已停用）'}，最近一次 ${rel(a.lastRunAt)}`).join('；')}</div>`).join('');
    return `<details class="lane fold"><summary><span class="pill"><i class="dot"></i>后台</span><b>${rows.length}</b>` +
      `<span class="muted">定时任务，拖住你交代的事时才提到前面；各智能体派出的 worker 不展开</span></summary><div class="bg-lines">${lines || '没有定时任务'}</div></details>`;
  }

  function render() {
    const b = S.board, c = b.counts || {};
    const every = b.topics || [];
    const topics = every.filter(matches);
    const n = (k) => every.filter((t) => t.effectiveLane === k).length; // 和面板一样按全部主题现数
    const searching = S.q.trim().length > 0;

    document.getElementById('fresh').textContent = b.generatedAt
      ? `数据 ${rel(b.generatedAt)}更新${b.refreshing ? '（正在刷新）' : ''}${b.serviceError ? '　上一轮采集出错：' + b.serviceError : ''}` : '';
    document.getElementById('coverage').innerHTML = (b.coverage || []).map((x) => x.ok
      ? `<span class="chip">${esc(x.display)} ✓</span>`
      : `<span class="chip bad">${esc(x.display)} 连不上，显示的是 ${rel(x.staleSince)}前的数据</span>`).join('');

    // 四个彩色指标块：本身就是筛选按钮，和面板一致；再点一下回到全部一起看
    document.getElementById('tiles').innerHTML = ['needs_you', 'working', 'planned', 'done_unread'].map((k) => {
      const lane = laneOf(k);
      return `<button class="tile ${S.lane === k ? 'on' : ''}" data-lane="${k}"><span class="dot ${lane.dot}"></span>` +
        `<span class="n">${n(k)}</span><span>${lane.label}</span></button>`;
    }).join('');

    // 次要板块切换：办完已阅 / 搁置 / 近期 / 忽略；「近期」连着「更早」
    const chips = [];
    if (S.lane !== 'all') chips.push(`<button class="chip" data-lane="all">‹ 全部一起看</button>`);
    for (const k of CHIPS) {
      const active = S.lane === k || (k === 'idle' && S.lane === 'archive');
      chips.push(`<button class="chip ${active ? 'on' : ''}" data-lane="${k}">${laneOf(k).label} ${n(k)}</button>`);
    }
    document.getElementById('chips').innerHTML = chips.join('');

    // 板块：搜索时全部板块一起找；否则「全部一起看」= 四个指标块 + 办完已阅，或只看选中的一个
    const keys = searching ? LANES.map((l) => l.key) : S.lane === 'all' ? MAIN : [S.lane];
    let html = '';
    for (const key of keys) {
      const lane = laneOf(key);
      const group = topics.filter((t) => t.effectiveLane === key)
        .sort((x, y) => (y.lastActivityAt || 0) - (x.lastActivityAt || 0)); // 每个板块都按时间倒序
      if (!group.length && !searching && S.lane !== 'all') {
        html += `<section class="lane"><h2>${pill(lane)}<b>0</b><span class="muted">${esc(lane.hint)}</span></h2>` +
          `<div class="empty">这一部分没有主题</div></section>`;
        continue;
      }
      if (!group.length) continue;
      html += `<section class="lane"><h2>${pill(lane)}<b>${group.length}</b><span class="muted">${esc(lane.hint)}</span></h2>` +
        `${group.map(cardHTML).join('')}</section>`;
    }
    // 「近期」的尾巴：去「更早」，回来
    const older = every.filter((t) => t.effectiveLane === 'archive').length;
    if (!searching && S.lane === 'idle' && older) {
      html += `<section class="lane"><button class="chip" data-lane="archive">更早的对话 ${older} 个 ›</button></section>`;
    } else if (!searching && S.lane === 'archive') {
      html += `<section class="lane"><button class="chip" data-lane="idle">‹ 回到近期</button></section>`;
    }
    boardEl.innerHTML = html + backgroundHTML(b);
  }

  /* ---------- 与服务通信 ---------- */
  async function post(url, body) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-TC': '1' }, body: JSON.stringify(body || {}) });
    let data = {};
    try { data = await r.json(); } catch (e) { /* 非 JSON 响应按状态码处理 */ }
    if (!r.ok) throw new Error(data.error || data.message || `服务返回 ${r.status}`);
    return data;
  }

  async function load(quiet) {
    try {
      const r = await fetch('api/board', { headers: { 'X-TC': '1' } });
      if (!r.ok) throw new Error(r.status === 401 ? '需要访问令牌：请用带 ?k=… 的完整链接打开本页' : `服务返回 ${r.status}`);
      S.board = await r.json();
      render();
    } catch (e) {
      if (!quiet) toast('读不到看板：' + e.message, 8000);
    }
  }

  /** 搁置 / 忽略 / 取消：做完立刻重读，指标块和板块马上跟着变；卡片收起，并给一步撤销。 */
  async function act(t, action) {
    const title = titleOf(t);
    try {
      await post('api/user', { topicId: t.id, action });
      S.open.delete(t.id);
      S.closed.add(t.id); // 收到的卡片收起：它已经不在这个板块里了
      if (action === 'shelve') toast(`已搁置「${title}」。它回话或又需要你时会自动转回。`, 12000, { topicId: t.id, action: 'unshelve', label: '撤销搁置' });
      else if (action === 'ignore') toast(`已忽略「${title}」。它有新问题问你时才会再提醒；满 7 天没动静就自动清掉。`, 12000, { topicId: t.id, action: 'unignore', label: '撤销忽略' });
      else if (action === 'unshelve') toast(`已取消搁置「${title}」。`, 7000);
      else if (action === 'unignore') toast(`已取消忽略「${title}」。`, 7000);
    } catch (e) { toast('没能改：' + e.message); }
    await load(true);
  }

  // 点开就算看过：记下已看并重读看板，它会归到「办完已阅」；卡片保持展开
  async function markSeen(t) {
    try { await post('api/user', { topicId: t.id, action: 'seen' }); }
    catch (e) { toast('没能记下「已看」：' + e.message, 6000); }
    await load(true);
  }

  async function openTopic(t, target, number) {
    if (t && t.effectiveLane === 'done_unread') { S.open.add(t.id); S.closed.delete(t.id); void markSeen(t); }
    try {
      const r = await post('api/open', { topicId: t.id, target, number });
      if (r.how === 'remote-chat') {
        const cmd = r.command || '';
        if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(cmd).catch(() => {});
        toast(`远端智能体的这个会话只能在它那台机器上直接打开：已让那边开好，本机先跳到它的 Home。在那边的终端执行可以直达：\n${cmd}`, 12000);
      } else if (r.how === 'home') toast('已打开它的 Home 会话');
      else if (r.ok === false) toast('没能打开：' + (r.error || '未知原因'));
    } catch (e) { toast('跳转失败：' + e.message, 8000); }
  }

  /* ---------- 事件 ---------- */
  boardEl.addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-act]');
    if (!btn) return;
    const t = findTopic(btn);
    const actName = btn.dataset.act;
    if (actName === 'toggle') {
      if (!t) return;
      const wasOpen = S.open.has(t.id) && !S.closed.has(t.id);
      if (wasOpen) { S.open.delete(t.id); S.closed.add(t.id); }
      else { S.open.add(t.id); S.closed.delete(t.id); }
      render();
      if (!wasOpen && t.effectiveLane === 'done_unread') void markSeen(t); // 点开即已阅，随即移到「办完已阅」
    } else if (actName === 'open' || actName === 'open-item') openTopic(t, actName === 'open' ? 'chat' : 'item', btn.dataset.n);
    else if (actName === 'read') { try { await post('api/read', { topicId: t.id }); } catch (err) { toast('读取失败：' + err.message); } await load(true); }
    else act(t, actName);
  });

  document.getElementById('tiles').addEventListener('click', (e) => {
    const b = e.target.closest('[data-lane]');
    if (!b) return;
    const k = b.dataset.lane;
    S.lane = S.lane === k ? 'all' : k; // 再点一下选中的，回到全部一起看
    render();
  });
  document.getElementById('chips').addEventListener('click', (e) => {
    const b = e.target.closest('[data-lane]');
    if (!b) return;
    S.lane = b.dataset.lane;
    render();
  });

  function findTopic(node) {
    const el = node.closest('[data-id]');
    return el ? (S.board.topics || []).find((t) => t.id === el.dataset.id) : null;
  }

  let debounce = null;
  document.getElementById('q').addEventListener('input', (e) => {
    clearTimeout(debounce);
    debounce = setTimeout(() => { S.q = e.target.value.trim(); render(); }, 150);
  });
  document.getElementById('refresh').addEventListener('click', async () => {
    try {
      const r = await post('api/refresh');
      toast(r.ok ? '已开始重新采集，大约半分钟后换成最新数据。' : '已经有一轮采集在跑，稍后自动换成最新数据。');
      await load(true);
      setTimeout(() => load(true), 35000);
    } catch (e) { toast(e.message); }
  });

  load(false);
  setInterval(() => load(true), 30000);
})();
