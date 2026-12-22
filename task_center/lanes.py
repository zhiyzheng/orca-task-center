"""主题的形势（lane）、标记与「它现在在做什么」。

一个主题的形势只看主人跟这个智能体的往来：主人最后说了什么，它之后回了什么。
worker、其它智能体、定时任务插进这个会话的话，和智能体给它们的回执，都不改变主人这个主题的形势，
那是后台的事。主人没说过话、也没挂着事项的会话，根本不算主人的主题（hidden）。
"""
from .transcript import pick_parts

MINUTE = 60_000
HOUR = 60 * MINUTE
DAY = 24 * HOUR
LANE_ORDER = ["needs_you", "working", "planned", "done_unread", "done_read", "idle"]
LABELS = {"needs_you": "等你确认", "working": "在做", "planned": "等你安排", "done_unread": "办完待你看", "done_read": "办完已阅", "idle": "近期"}


def rel(ms, now, suffix="前", hours_until=DAY):
    """中文相对时间：刚刚、N 分钟前、N 小时前、N 天前。"""
    if not ms:
        return "—"
    s = (now - ms) / 1000
    if s < 60:
        return "刚刚" if suffix == "前" else "不到 1 分钟"
    if s < 3600:
        return f"{int(s // 60)} 分钟{suffix}"
    if s < hours_until / 1000:
        v = s / 3600
        t = f"{v:.1f}".rstrip("0").rstrip(".") if v < 10 else f"{int(v)}"
        return f"{t} 小时{suffix}"
    v = s / 86400
    t = f"{v:.1f}".rstrip("0").rstrip(".") if v < 10 else f"{int(v)}"
    return f"{t} 天{suffix}"


def wait_text(wait):
    """waiting 事项的等待说明，字段形状不确定，尽量取到文字。"""
    if isinstance(wait, dict):
        for k in ("note", "text", "reason", "message"):
            if wait.get(k):
                return str(wait[k])
        return ""
    return str(wait or "")


def derive(t, now, seen_at):
    """按主题原始数据判定 lane、标记和「它在做什么」，结果写回 t。"""
    items = t.get("items") or []
    statuses = [it.get("status") for it in items]
    messages = t.get("messages") or []
    agent = t.get("agentState") or "unknown"
    pending = t.get("pendingQuestions") or []
    activity = t.get("lastActivityAt") or 0
    asked, answers, errors = pick_parts(messages)
    live = agent == "working" or t.get("transcriptState") == "working"  # 它这一轮还在跑
    owes = asked is not None and not answers  # 主人问了，它一个字还没回
    turn_open = asked is not None and (owes or live)  # 主人这句还没了结：没回，或者回了但这一轮还没跑完
    asked_at = (asked or {}).get("observedAt") or activity

    needs = [it for it in items if it.get("status") == "needs_you"]
    is_needs = bool(needs) or bool(pending) or agent in ("blocked", "waiting")
    closed_new = any(it.get("status") in ("done", "canceled") and (it.get("updatedAt") or 0) > (seen_at or 0) for it in items)
    # 「它回了话」指它给主人的最后一句回复是新出现的；worker 来信引出的动静不算
    answered_at = (answers[-1].get("observedAt") or 0) if answers else 0
    replied_new = answered_at > (seen_at or 0) and not turn_open
    if is_needs:
        lane = "needs_you"
    elif "in_progress" in statuses or "waiting" in statuses or turn_open:
        lane = "working"
    elif "planned" in statuses:
        lane = "planned"
    elif closed_new or replied_new:
        lane = "done_unread"
    else:
        lane = "idle"

    flags = []
    since = None
    if is_needs:
        since = min((it.get("updatedAt") or activity or now) for it in needs) if needs else (activity or now)
        if now - since >= 2 * HOUR:
            flags.append({"kind": "needs_you_long", "text": f"已等 {rel(since, now, '', 2 * DAY)}"})
    for it in items:
        updated = it.get("updatedAt") or 0
        if it.get("status") == "in_progress" and now - updated > DAY:
            flags.append({"kind": "stalled_item", "text": f"标着进行中，{rel(updated, now)}没有更新：{it.get('title') or ''}".rstrip("：")})
        if it.get("status") == "waiting":
            flags.append({"kind": "waiting_external", "text": ("等别人：" + wait_text(it.get("wait"))).rstrip("：")})
    unanswered = owes
    if owes and errors:
        flags.append({"kind": "api_error", "text": "它上一轮报错中断，没有回复：" + errors[-1].get("text", "")})
    elif owes and not live and now - asked_at > HOUR:
        flags.append({"kind": "no_reply", "text": f"你 {rel(asked_at, now)}问了，它还没回"})

    open_items = [it for it in items if it.get("status") in ("in_progress", "waiting")]
    if lane == "needs_you":
        doing = "在等你确认"
    elif owes:
        doing = "上一轮报错中断，没有回复" if errors else ("正在处理你 %s 说的那句" % rel(asked_at, now) if live else "还没回你")
    elif turn_open:
        doing = f"它回过你了，这一轮还没跑完（{rel(activity, now)}有动作）"
    elif lane == "working":
        latest = max((it.get("updatedAt") or 0) for it in open_items)
        doing = f"事项在推进（{rel(latest, now)}有更新）"
    elif lane == "planned":
        doing = "等你说开工"
    else:
        doing = "这一轮已结束"

    last_assistant = answers[-1] if answers else None
    t.update({
        "lane": lane,
        "turnOpen": turn_open,
        "needsYouSince": since,
        "doing": doing,
        "flags": flags,
        # 主人没在这个会话里说过话（或说了但已经不在取到的范围里）：对话这两栏留空，只给主人看事项
        "ownerTalk": any(m.get("role") == "user" and m.get("owner", True) for m in messages),
        "lastUser": {"text": asked["text"], "observedAt": asked.get("observedAt")} if asked else None,
        "lastAssistant": {"text": last_assistant["text"], "observedAt": last_assistant.get("observedAt")} if last_assistant else None,
        "lastError": {"text": errors[-1]["text"]} if (unanswered and errors) else None,
        # 既没有主人的话，也没有事项和待答问题：这是智能体之间、定时任务自己的往来，不是主人的主题
        "hidden": not asked and not items and not pending and agent not in ("blocked", "waiting"),
    })
    return t
