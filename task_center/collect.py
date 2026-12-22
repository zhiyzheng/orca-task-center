"""一轮采集：主机、bot、会话、事项、智能体状态、定时任务 → board.json。"""
import re
import time
from pathlib import Path

from . import orca_cli, userstate
from .classify import classify_chat
from .lanes import DAY, derive
from .store import cache_path, load_json, save_json
from .transcript import is_owner_text, merge_messages, read_transcript

OPEN = ("needs_you", "in_progress", "waiting", "planned")
RECENT_CLOSED = 7 * DAY
SENTENCE_END = re.compile(r"[。？！\n]")


def list_envs(prev):
    """本机加已配对的远端；配对列表取不到时沿用上一轮的。"""
    envs = [{"name": "本机", "arg": None, "key": "local"}]
    seen = set()
    r, _err = orca_cli.orca(["environment", "list"])
    for e in (r or {}).get("environments", []):
        name = e.get("name") or e.get("id")
        if name and name not in seen:
            seen.add(name)
            envs.append({"name": name, "arg": name, "key": name})
    if r is None:
        for c in prev.get("coverage", []):
            if c["env"] != "local" and c["env"] not in seen:
                seen.add(c["env"])
                envs.append({"name": c["display"], "arg": c["env"], "key": c["env"]})
    return envs


def collect_env(env_arg):
    """采一台主机。返回 (原始数据, None) 或 (None, 整台失败的原因)。"""
    t0 = time.time()
    bots, err = orca_cli.orca(["bot", "list"], env_arg)
    if bots is None:
        return None, err
    bots = [b for b in bots.get("bots", []) if env_arg is not None or not b.get("server")]

    def per_bot(b):
        chats, e1 = orca_cli.orca(["bot", "chats", "--bot", b["name"], "--all"], env_arg)
        items, e2 = orca_cli.orca(["bot", "item", "list", "--all", "--bot", b["name"]], env_arg)
        return {"bot": b, "chats": (chats or {}).get("chats", []) or [], "items": (items or {}).get("items", []) or [],
                "errors": [e for e in (e1, e2) if e]}

    def meta(args, field):
        r, e = orca_cli.orca(args, env_arg)
        return (r or {}).get(field, []) or [], e

    rows = orca_cli.pmap(per_bot, bots, 4)
    autos = orca_cli.pmap(lambda a: meta(a[0], a[1]), [(["automations", "list"], "automations"), (["agent", "list"], "agents")], 2)
    (automations, e1), (agents, e2) = autos
    errors = [f"定时任务列表：{e1}" if e1 else "", f"智能体列表：{e2}" if e2 else ""]
    errors = [e for e in errors if e] + [f"{row['bot']['name']}：{e}" for row in rows for e in row["errors"]]
    return {"bots": bots, "rows": rows, "automations": automations, "agents": agents, "errors": errors,
            "ms": int((time.time() - t0) * 1000)}, None


def item_view(it, bot_id):
    q = it.get("question") if isinstance(it.get("question"), dict) else {}
    links = []
    for l in it.get("links") or []:
        pr = l.get("pr") if isinstance(l.get("pr"), dict) else {}
        links.append({"kind": l.get("kind"), "ref": l.get("ref"), "title": l.get("title") or pr.get("title") or "",
                      "state": l.get("state") or pr.get("state"), "url": l.get("url") or pr.get("url")})
    return {
        "number": it.get("number"), "title": it.get("title") or "", "status": it.get("status"),
        "description": it.get("description") or "", "doneMeans": it.get("doneMeans") or "",
        "updatedAt": it.get("updatedAt"), "createdAt": it.get("createdAt"), "closedAt": it.get("closedAt"),
        "gist": q.get("gist") or "", "wait": it.get("wait"),
        "decisions": [{"question": d.get("question") or "",
                       "options": [{"label": o.get("label") or "", "recommended": bool(o.get("recommended"))}
                                   for o in d.get("replies") or []]}
                      for d in q.get("decisions") or []],
        "links": links,
        "deepLink": f"orca://bot/{bot_id}?botItem={it.get('number')}",
    }


def stub_topics(raw, env, prev):
    """把一台主机的会话和事项整理成主题骨架，同时给出分类表。"""
    key, display = env["key"], env["name"]
    auto_names = [(a.get("name") or "").strip() for a in raw["automations"]]
    prev_by_bot = {}
    for t in prev.get("topics", []):
        if t.get("env") == key:
            prev_by_bot.setdefault(t.get("botId"), []).append(t)
    topics, table = [], []

    def make(b, c, its):
        cid = c["id"]
        base = {"env": key, "envDisplay": display, "botId": b["id"], "bot": b["name"], "chatId": cid,
                "chatTitle": c.get("title") or "", "isHome": bool(c.get("home")), "items": its,
                "lastActivityAt": c.get("lastActivityAt"), "stale": False,
                "links": {"openChat": ["orca", "bot", "chats", "open", cid, "--bot", b["name"], "--focus"]
                          + (["--environment", env["arg"]] if env["arg"] else []),
                          "homeDeepLink": f"orca://bot/{b['id']}"},
                "summary": None}
        base["id"] = f"{key}:{cid}"
        return base

    for row in raw["rows"]:
        b = row["bot"]
        if row["errors"]:  # 这个 bot 这轮没采到：沿用上一轮的主题，标成旧数据
            for t in prev_by_bot.get(b["id"], []):
                t["stale"] = True
                topics.append(t)
            continue
        by_chat = {}
        for it in row["items"]:
            cid = (it.get("chat") or {}).get("id")
            if cid:
                by_chat.setdefault(cid, []).append(it)
        chat_ids = set()
        for c in row["chats"]:
            cid = c.get("id")
            if not cid:
                continue
            chat_ids.add(cid)
            its = by_chat.get(cid, [])
            open_items = [it for it in its if it.get("status") in OPEN]
            cls, reason = classify_chat(c, auto_names, bool(open_items))
            empty = not (c.get("title") or c.get("lastAsked") or c.get("lastSaid") or open_items)
            table.append({"env": key, "bot": b["name"], "chatId": cid[:8], "title": c.get("title") or "", "class": cls, "reason": reason})
            if cls != "user" or empty or (c.get("closed") and not open_items):
                continue
            keep = open_items + [it for it in its if it.get("status") not in OPEN and (it.get("updatedAt") or 0) >= raw["now"] - RECENT_CLOSED]
            topics.append(make(b, c, [item_view(it, b["id"]) for it in keep]))
        for cid, its in by_chat.items():  # 事项挂靠的会话已经不在会话列表里
            if cid in chat_ids:
                continue
            open_items = [it for it in its if it.get("status") in OPEN]
            if open_items:
                chat = {"id": cid, "title": (its[0].get("chat") or {}).get("title") or "", "home": False,
                        "lastActivityAt": max(it.get("updatedAt") or 0 for it in its)}
                topics.append(make(b, chat, [item_view(it, b["id"]) for it in open_items]))
                table.append({"env": key, "bot": b["name"], "chatId": cid[:8], "title": chat["title"], "class": "user", "reason": "挂着未关闭的事项（会话不在列表里）"})
    return topics, table


def refresh_transcripts(topics, env_arg, data_dir, backfill_days, now, prompts, force=False):
    """读有变化的主题会话全文并并入缓存；结果写回主题骨架。"""
    def job(t):
        cid = t["chatId"]
        path = cache_path(data_dir, t["env"], cid)
        cache = load_json(path, None)
        activity = t.get("lastActivityAt") or 0
        if not force and cache and not cache.get("error") and cache.get("lastActivityAt") == activity:
            return t, cache, "cached"
        if not force and cache is None and activity < now - backfill_days * DAY and not any(it["status"] in OPEN for it in t["items"]):
            return t, {"messages": [], "skipped": True}, "skipped"
        r, err = read_transcript(cid, env_arg)
        if r is None:
            cache = cache or {"messages": []}
            cache["error"] = err
            return t, cache, "error"
        old = cache.get("messages", []) if cache else []
        merged, gap = merge_messages(old, r["messages"], None if not old else now)
        cache = {"lastActivityAt": activity, "readAt": now, "state": r["state"], "limited": r["limited"], "messages": merged,
                 "pendingQuestions": r["pendingQuestions"], "gap": gap or (cache or {}).get("gap", False)}
        save_json(path, cache)
        return t, cache, "read"

    for t, cache, how in orca_cli.pmap(job, topics, 6):
        t["messages"] = cache.get("messages", [])
        # 「这句话是不是主人打的」每轮重判：规则变了、定时任务的说明改了，旧缓存也要跟着对
        for m in t["messages"]:
            if m["role"] == "user":
                m["owner"] = is_owner_text(m["text"], prompts)
        t["pendingQuestions"] = cache.get("pendingQuestions", [])
        t["transcriptState"] = cache.get("state")
        t["transcriptError"] = cache.get("error")
        t["transcriptSkipped"] = how == "skipped"


GENERIC_TITLES = {"Home", "home", "新会话", "未命名", "New chat", ""}


def fallback_title(t):
    """没有模型小结时的主题名：优先用会话本身的标题（不是 Home 这类泛称），否则退回主人第一句话。"""
    chat_title = " ".join((t.get("chatTitle") or "").split())
    if chat_title not in GENERIC_TITLES and len(chat_title) >= 4:
        return chat_title if len(chat_title) <= 40 else chat_title[:40].rstrip() + "…"
    first = next((m["text"] for m in t.get("messages", []) if m["role"] == "user" and m.get("owner", True)), "")
    s = " ".join(first.split())
    if not s:
        return (t.get("items") or [{}])[0].get("title") or t.get("chatTitle") or "（无标题）"
    m = SENTENCE_END.search(s)
    s = s[: m.start()] if m and m.start() <= 40 else s
    if len(s) > 40:
        cut = s.rfind("，", 0, 40)
        s = s[:cut] if cut >= 12 else s[:40]
    return s.strip()


def run_cycle(data_dir, backfill_days=30, summaries=True, lock=None):
    """跑一轮采集，写 board.json，返回看板数据。lock 用来和主人的操作互斥（服务里传线程锁）。"""
    from contextlib import nullcontext

    from . import summarize

    data_dir = Path(data_dir)
    now = int(time.time() * 1000)
    t0 = time.time()
    prev = load_json(data_dir / "board.json", {})
    envs = list_envs(prev)
    results = orca_cli.pmap(lambda e: collect_env(e["arg"]), envs, 4)

    topics, coverage, bots, background, table, errors = [], [], [], [], [], []
    prev_stale = {c["env"]: c.get("staleSince") for c in prev.get("coverage", [])}
    for env, (raw, err) in zip(envs, results):
        key = env["key"]
        if raw is None:
            errors.append(f"[{env['name']}] {err}")
            coverage.append({"env": key, "display": env["name"], "ok": False, "ms": None, "error": err,
                             "staleSince": prev_stale.get(key) or now})
            topics += [dict(t, stale=True) for t in prev.get("topics", []) if t.get("env") == key]
            bots += [b for b in prev.get("bots", []) if b.get("env") == key]
            background += [a for a in prev.get("background", []) if a.get("env") == key]
            continue
        raw["now"] = now
        new_topics, env_table = stub_topics(raw, env, prev)
        table += env_table
        topics += new_topics
        coverage.append({"env": key, "display": env["name"], "ok": not raw["errors"], "ms": raw["ms"],
                         "error": "；".join(raw["errors"])[:400] or None, "staleSince": None})
        errors += [f"[{env['name']}] {e}" for e in raw["errors"]]
        names = {b["id"]: b["name"] for b in raw["bots"]}
        for b in raw["bots"]:
            home = next((c["id"] for row in raw["rows"] if row["bot"]["id"] == b["id"] for c in row["chats"] if c.get("home")), None)
            bots.append({"id": b["id"], "name": b["name"], "agent": b.get("agent"), "env": key, "envDisplay": env["name"], "homeChatId": home})
        background += [{"bot": names.get((a.get("bot") or {}).get("botId")), "env": key, "kind": "automation",
                        "name": a.get("name"), "lastRunAt": a.get("lastRunAt"), "enabled": a.get("enabled")}
                       for a in raw["automations"]]
        refresh_transcripts(new_topics, env["arg"], data_dir, backfill_days, now,
                            [a.get("prompt") for a in raw["automations"] if a.get("prompt")])
        agents = {a.get("orcaSessionId"): a.get("state") for a in raw["agents"] if a.get("orcaSessionId")}
        for t in new_topics:
            state = agents.get(t["chatId"]) or ("working" if t.get("transcriptState") == "working" else "unknown")
            t["agentState"] = state if state in ("working", "blocked", "waiting", "done") else "unknown"

    # 慢的部分（网络采集、模型小结）不占锁；下面这段「读写状态并落盘」才占锁，免得主人的点击被卡住
    snapshot = userstate.load(data_dir)  # 只用来决定给谁写小结
    for t in topics:
        if not t.get("stale"):
            derive(t, now, (snapshot.get(t["id"]) or {}).get("seenAt"))
        t["fallbackTitle"] = fallback_title(t)  # 每次重算：规则变了（如改用会话标题）旧数据也跟着变
    health = None
    if summaries:
        preview = {"topics": topics}
        userstate.overlay(preview, snapshot, now)
        summarize.summarize_board(data_dir, preview, now)
        health = preview.get("health")
    with lock if lock is not None else nullcontext():
        state = userstate.load(data_dir)
        userstate.ensure_seen(state, topics, now)
        for t in topics:
            if not t.get("stale"):
                derive(t, now, (state.get(t["id"]) or {}).get("seenAt"))
        returned = userstate.review_filing(state, topics, now)
        topics = [t for t in topics if not t.get("hidden")]  # 智能体之间、定时任务自己的往来，不是主人的主题
        board = {"generatedAt": now, "topics": topics, "coverage": coverage, "bots": bots, "background": background,
                 "errors": errors, "health": health, "returnedFromShelf": returned}
        userstate.save(data_dir, state)
        userstate.overlay(board, state, now)
        userstate.sort_topics(board)
        board["cycleMs"] = int((time.time() - t0) * 1000)
        save_json(data_dir / "board.json", board)
    save_json(data_dir / "classification.json", table)
    return board


def read_one(data_dir, topic_id):
    """补读一个主题的会话全文（比如首次采集时因为太旧被跳过的）。返回 (主题, 说明)。"""
    data_dir = Path(data_dir)
    board = load_json(data_dir / "board.json", {})
    t = next((x for x in board.get("topics", []) if x["id"] == topic_id), None)
    if t is None:
        return None, "没有这个主题"
    refresh_transcripts([t], None if t["env"] == "local" else t["env"], data_dir, 0, int(time.time() * 1000), [], force=True)
    state = userstate.load(data_dir)
    now = int(time.time() * 1000)
    derive(t, now, (state.get(topic_id) or {}).get("seenAt"))
    userstate.overlay(board, state, now)
    save_json(data_dir / "board.json", board)
    return t, None
