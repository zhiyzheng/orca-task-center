"""agent read 的结果整理与滚动缓存合并。"""
import re

from .orca_cli import orca

MAIL_HEAD = re.compile(r"^[\u2500\-]{3,}\s*From:")
BOT_MARKERS = ("NO_REPLY", "orca bot", "worker_done", "orchestration", "dispatch:", "派单", "预检脚本")


def is_owner_text(text, automation_prompts=()):
    """这句话是不是主人亲手打的：不是来信，也不是定时任务或别的智能体发的任务书。

    任务书的特征：很长，以第三人称提到「主人」，还带着调度用语。主人自己说话时管自己叫「我」。
    """
    t = (text or "").strip()
    if not t or MAIL_HEAD.match(t):
        return False
    for p in automation_prompts:
        p = (p or "").strip()
        if len(p) >= 40 and (t == p or t.startswith(p)):
            return False
    if len(t) >= 300 and "主人" in t and any(m in t for m in BOT_MARKERS):
        return False
    return True


def read_transcript(chat_id, env):
    """读一个会话最新的 100 条记录。返回 (整理后的字典, None) 或 (None, 错误说明)。"""
    r, err = orca(["agent", "read", chat_id, "--limit", "100"], env)
    if r is None:
        return None, err
    msgs, pending, errors, n_tools = [], [], [], 0
    for e in r.get("entries") or []:
        kind = e.get("kind")
        text = e.get("text") or ""
        if kind == "message":
            if e.get("role") == "assistant" and text.lstrip().startswith("API Error"):
                msgs.append({"role": "error", "text": text})
            else:
                msgs.append({"role": e.get("role"), "text": text})
        elif kind == "question":
            if e.get("pending"):
                pending.append(text)
        elif kind == "error":
            msgs.append({"role": "error", "text": text})
        elif kind == "tool":
            n_tools += 1
    return {
        "state": r.get("state"),
        "limited": bool(r.get("limited")),
        "messages": msgs,
        "pendingQuestions": pending,
        "nTools": n_tools,
    }, None


def _same(a, b):
    return a["role"] == b["role"] and a["text"] == b["text"]


def merge_messages(old, new, observed_at, cap=500):
    """把新窗口（全量消息的尾段）并进旧缓存。

    返回 (合并结果, 中间是否有缺口)。observed_at 记在新看到的消息上；首次回填传 None。
    """
    fresh = [{"role": m["role"], "text": m["text"], "observedAt": observed_at} for m in new]
    if not old:
        return fresh[-cap:], False
    if not fresh:
        return old, False
    for drop in (0, 1, 2):  # 旧缓存最后几条可能在中途被改写（流式输出），允许替换
        base = old[: len(old) - drop] if drop else old
        for k in range(min(len(base), len(fresh)), 0, -1):
            if all(_same(x, y) for x, y in zip(base[-k:], fresh[:k])):
                if drop and not fresh[k:]:
                    break
                return (base + fresh[k:])[-cap:], False
    return (old + fresh)[-cap:], True


NO_REPLY = "NO_REPLY"  # 智能体被别的智能体或定时任务叫醒、又没话对主人说时的回执，不是回复


def pick_parts(messages):
    """主人在这个会话里最后说的话，和它之后智能体给主人的回复、报错。

    别人（worker、其它智能体、定时任务）插进来的话不算主人的话；智能体回给它们的「NO_REPLY」也不算回复。
    返回 (主人的话, [回复], [报错])。"""
    asked, answers, errors = None, [], []
    for m in messages:
        role = m.get("role")
        if role == "user":
            if m.get("owner", True):
                asked, answers, errors = m, [], []  # 主人又说话了：之前的回复和报错都翻篇
        elif asked is None:
            continue  # 主人还没说过话：前面那些是它跟别人的往来，不算回主人的
        elif role == "assistant":
            if (m.get("text") or "").strip() != NO_REPLY:
                answers.append(m)
        elif role == "error":
            errors.append(m)
    return asked, answers, errors
