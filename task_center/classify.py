"""判断一个会话是不是主人亲口说话的对话。"""
import re

RUN_TITLE = re.compile(r"^(.+?)\s+run\s+(\d+)$")
MAIL_HEAD = re.compile(r"^[\u2500\-]{3,}\s*From:")
MAIL_TITLE_PREFIXES = ("your owner's agent:", "plugin:")


def classify_chat(chat, automation_names, has_open_item):
    """返回 (类别, 依据)。类别只有三种：automation_run、bot_mail、user。"""
    title = (chat.get("title") or "").strip()
    last_asked = chat.get("lastAsked") or ""
    m = RUN_TITLE.match(title)
    if m:
        name = m.group(1).strip()
        if any(n and (name == n or name.startswith(n)) for n in automation_names):
            return "automation_run", f"定时任务「{name}」的运行记录"
        return "automation_run", f"标题像定时任务的运行记录（没有对上任务名）：{title}"
    if chat.get("home"):
        return "user", "Home 会话"
    if has_open_item:
        return "user", "挂着未关闭的事项"
    if MAIL_HEAD.match(last_asked) or title.startswith(MAIL_TITLE_PREFIXES):
        return "bot_mail", "智能体之间的来信或插件事件"
    return "user", "默认算主人的对话"
