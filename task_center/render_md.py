"""把看板数据渲染成中文 Markdown（命令行用）。"""
from .lanes import rel
from .userstate import COUNT_KEYS

LANES = [
    ("needs_you", "等你确认"), ("working", "在做"), ("planned", "等你安排"), ("done_unread", "办完待你看"), ("done_read", "办完已阅"),
    ("shelved", "搁置"), ("idle", "近期（没有待办，7 天内）"), ("archive", "更早（7 天以前）"), ("ignored", "忽略"), ("cleared", "已清掉（忽略满 7 天）"),
]


def title_of(t):
    return (t.get("summary") or {}).get("title") or t.get("fallbackTitle") or t.get("chatTitle") or "（无标题）"


def _text(s):
    return "\n".join("> " + line for line in (s or "").splitlines()) or "> （没有取到）"


def render(board, now=None):
    import time

    now = now or int(time.time() * 1000)
    out = [f"# 任务中心 · {rel(board.get('generatedAt'), now)}更新"]
    cov = "　".join(f"{c['display']} {'✓' if c['ok'] else '✗ ' + (c.get('error') or '')[:60]}" for c in board.get("coverage", []))
    counts = board.get("counts", {})
    out += ["", f"覆盖：{cov}　｜　本轮耗时 {round((board.get('cycleMs') or 0) / 1000, 1)} 秒", ""]
    out.append("　".join(f"{label} {counts.get(k, 0)}" for k, label in LANES if k != "ignored")
               + (f"　搁置中在等你确认 {counts.get('shelved_needs_you', 0)}" if counts.get("shelved_needs_you") else ""))
    topics = board.get("topics", [])
    for key, label in LANES:
        group = [t for t in topics if t.get("effectiveLane") == key]
        if not group:
            continue
        out += ["", f"## {label}（{len(group)}）"]
        for t in group:
            flags = "　".join("⚠ " + f["text"] for f in t.get("flags") or [])
            head = f"**{t['bot']}**（{t['envDisplay']}）· {title_of(t)}　· {t.get('doing', '')}　· {rel(t.get('lastActivityAt'), now)}"
            if flags:
                head += f"　· {flags}"
            out += ["", "### " + head]
            if t.get("summary"):
                s = t["summary"]
                out.append(f"小结：{s.get('what', '')}／{s.get('now', '')}／{s.get('waiting', '')}")
            for d in (t.get("items") or []):
                line = f"- 事项 {d['number']}［{d['status']}］{d['title']}"
                if d.get("gist"):
                    line += "：" + d["gist"]
                out.append(line)
                for q in d.get("decisions") or []:
                    out.append(f"  - 要你定：{q['question']}")
                    out.append("    - 选项：" + "／".join(o["label"] + ("（推荐）" if o["recommended"] else "") for o in q["options"]))
            if t.get("lastUser"):
                out.append(f"- 你最后说：\n{_text(t['lastUser']['text'])}")
            elif t.get("lastAssistant"):
                out.append("- 你最后说：（这段会话最近 100 条里没有你的发言）")
            if t.get("lastAssistant"):
                out.append(f"- 它最后答：\n{_text(t['lastAssistant']['text'])}")
    out += ["", "## 后台（定时任务）"]
    for a in board.get("background", []):
        out.append(f"- {a.get('bot')}：{a.get('name')}　最近一次 {rel(a.get('lastRunAt'), now)}")
    return "\n".join(out) + "\n"
