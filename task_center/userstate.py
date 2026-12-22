"""主人在看板上的裁定：搁置、忽略、已看、标签，以及搁置和忽略的自动转回。

两个维度互相独立：
- 形势（lanes.derive 判定）：等你、在做、等你安排、办完待看、近期，五选一。
- 归档（这里记）：不动、搁置、忽略，三选一。搁置和忽略不能同时成立。
主题最后显示在哪个板块：归档是搁置或忽略就进那一栏；否则按形势；形势是「近期」的再按时间分成近期和更早。
"""
import hashlib
import time
from pathlib import Path

from .lanes import DAY, LANE_ORDER, derive
from .store import load_json, save_json

RECENT_DAYS = 7  # 「近期」只留最近这么多天有动静的对话，更早的收进「更早」
IGNORED_HIDE_DAYS = 7  # 忽略满这么多天、期间没转回的，从看板上清掉
COUNT_KEYS = LANE_ORDER + ["archive", "shelved", "shelved_needs_you", "ignored", "cleared"]
ACTIONS = ("shelve", "unshelve", "ignore", "unignore", "seen", "tag")


def load(data_dir):
    return load_json(Path(data_dir) / "userstate.json", {})


def save(data_dir, state):
    save_json(Path(data_dir) / "userstate.json", state)


def question_keys(t):
    """它此刻在问主人的每一个问题，各算一个指纹。

    来源有两种：事项上登记的待定问题，和对话里挂着没人答的问题。后者取自对话最近一段记录，
    老问题可能滚出窗口又回来，所以不能拿「整串指纹变没变」当新问题，要一个一个比对。
    """
    parts = []
    for it in t.get("items") or []:
        if it.get("status") != "needs_you":
            continue
        decisions = it.get("decisions") or []
        if decisions:
            for d in decisions:
                parts.append(f"{it.get('number')}:{d.get('question') or ''}|{'/'.join(o.get('label') or '' for o in d.get('options') or [])}")
        else:
            parts.append(f"{it.get('number')}:{it.get('gist') or ''}")
    parts += [str(q) for q in t.get("pendingQuestions") or []]
    return sorted({text_hash(p) for p in parts})


def text_hash(text):
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


def ensure_seen(state, topics, now):
    """第一次发现的主题，历史视为看过。"""
    for t in topics:
        s = state.setdefault(t["id"], {})
        if s.get("seenAt") is None:
            s["seenAt"] = t.get("lastActivityAt") or now
        s.setdefault("tags", [])
        s.setdefault("shelvedAt", None)
        s.setdefault("ignoredAt", None)


def review_filing(state, topics, now):
    """每轮采集后复核搁置和忽略：该转回的转回。返回转出的个数。

    - 搁置：它问了一个没见过的新问题，或者做完一轮停下来回了话，就转回原来的板块。
    - 忽略：只有问了没见过的新问题才转回「等你确认」；光是回了话、有了进展，都不打扰。
    忽略满 IGNORED_HIDE_DAYS 天又没转回的，之后从看板上清掉（cleared），只有新问题能把它叫回来。
    """
    n = 0
    for t in topics:
        s = state.get(t["id"]) or {}
        filed = s.get("ignoredAt") or s.get("shelvedAt")
        if not filed:
            continue
        current = question_keys(t)
        if s.get("knownQuestions") is None:  # 旧记录没存问题清单：把手上的问题当作已经知道的
            s["knownQuestions"] = current
            fresh = []
        else:
            fresh = [k for k in current if k not in s["knownQuestions"]]
            s["knownQuestions"] = sorted(set(s["knownQuestions"]) | set(fresh))
        replied = (
            (t.get("lastActivityAt") or 0) > filed
            and not t.get("turnOpen")
            and text_hash((t.get("lastAssistant") or {}).get("text")) != s.get("snapLastAssistant")
        )
        if s.get("ignoredAt"):
            if not fresh:
                continue
            s["ignoredAt"] = None
        else:
            if not (fresh or replied):
                continue
            s["shelvedAt"] = None
        s.pop("knownQuestions", None)
        s["returnedAt"] = now
        s["returnedReason"] = "needs_you" if fresh else "replied"
        n += 1
    return n


def overlay(board, state, now=None):
    """把主人的归档叠到形势上：每个主题最后所在的板块（effectiveLane）和各板块计数。"""
    now = now or int(time.time() * 1000)
    cutoff = now - RECENT_DAYS * DAY
    counts = dict.fromkeys(COUNT_KEYS, 0)
    for t in board.get("topics", []):
        s = state.get(t["id"]) or {}
        t["user"] = {
            "shelvedAt": s.get("shelvedAt"),
            "ignoredAt": s.get("ignoredAt"),
            "seenAt": s.get("seenAt"),
            "tags": s.get("tags") or [],
            "returnedAt": s.get("returnedAt"),
            "returnedReason": s.get("returnedReason"),
        }
        if s.get("ignoredAt"):
            eff = "cleared" if now - s["ignoredAt"] > IGNORED_HIDE_DAYS * DAY else "ignored"
        elif s.get("shelvedAt"):
            eff = "shelved"
        elif t["lane"] == "idle" and (t.get("lastActivityAt") or 0) <= (s.get("readDoneAt") or 0):
            # 看过的「办完待看」归到「办完已阅」；7 天以前的照样收进「更早」
            eff = "archive" if (t.get("lastActivityAt") or 0) < cutoff else "done_read"
        elif t["lane"] == "idle" and (t.get("lastActivityAt") or 0) < cutoff:
            eff = "archive"
        else:
            eff = t["lane"]
        t["effectiveLane"] = eff
        if eff == "shelved" and t["lane"] == "needs_you":
            counts["shelved_needs_you"] += 1
        counts[eff] += 1
    board["counts"] = counts


def sort_topics(board):
    order = {k: i for i, k in enumerate(["needs_you", "working", "planned", "done_unread", "done_read", "shelved", "idle", "archive", "ignored", "cleared"])}
    board["topics"].sort(key=lambda t: (order.get(t["effectiveLane"], 9), -(t.get("lastActivityAt") or 0)))


def apply(data_dir, topic_id, action, value=None, now=None):
    """改一个主题的归档，重算看板并写回。返回 (是否成功, 说明)。"""
    now = now or int(time.time() * 1000)
    data_dir = Path(data_dir)
    board = load_json(data_dir / "board.json", None)
    if not board:
        return False, "还没有看板数据，请先采集"
    topic = next((t for t in board.get("topics", []) if t["id"] == topic_id), None)
    if topic is None:
        return False, f"没有这个主题：{topic_id}"
    if action not in ACTIONS:
        return False, f"不认识的操作：{action}"
    state = load(data_dir)
    s = state.setdefault(topic_id, {})
    s.setdefault("tags", [])
    s.setdefault("seenAt", topic.get("lastActivityAt") or now)
    if action == "shelve":
        s["shelvedAt"] = now
        s["ignoredAt"] = None  # 搁置和忽略只能占一个
        s["knownQuestions"] = question_keys(topic)  # 归档那一刻它问过什么：这些不算新问题
        s["snapLastAssistant"] = text_hash((topic.get("lastAssistant") or {}).get("text"))
        s["returnedAt"] = None
        s["returnedReason"] = None
    elif action == "unshelve":
        s["shelvedAt"] = None
    elif action == "ignore":
        s["ignoredAt"] = now
        s["shelvedAt"] = None  # 搁置和忽略只能占一个
        s["knownQuestions"] = question_keys(topic)
        s["snapLastAssistant"] = text_hash((topic.get("lastAssistant") or {}).get("text"))
        s["returnedAt"] = None
        s["returnedReason"] = None
    elif action == "unignore":
        s["ignoredAt"] = None
    elif action == "seen":
        s["seenAt"] = now
        if topic.get("effectiveLane") == "done_unread":
            s["readDoneAt"] = now  # 办完待看里点开过的，看过之后归「办完已阅」
        s["returnedAt"] = None
        s["returnedReason"] = None
    elif action == "tag":
        s["tags"] = [x.strip() for x in (value or "").replace("，", ",").split(",") if x.strip()]
    # 「已看」之后重判一次：没有未关闭事项、也没有更新的主题落到近期
    if action == "seen":
        derive(topic, now, s["seenAt"])
    overlay(board, state, now)
    sort_topics(board)
    save(data_dir, state)
    save_json(data_dir / "board.json", board)
    return True, "已更新"
