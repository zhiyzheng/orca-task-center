"""给有新动静的主题写 3 行小结。写不出来不影响看板。"""
import hashlib
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

from . import orca_cli
from .store import load_json, save_json

DEFAULT_CMD = ""
ASK = (
    "你在给一个多智能体任务看板写主题小结。下面是主人和某个智能体的一段对话，以及它挂着的事项。"
    "只输出一个 JSON 对象，不要代码块，不要多余文字。字段固定四个，都用中文："
    "title（不超过 18 字的主题名）、what（主人要什么，一句话）、now（现在怎样，一句话）、"
    "waiting（在等谁：主人、智能体自己或别人，加半句原因）。"
)
MAX_PER_CYCLE = 8
CUT = 6000  # 只截给模型的材料，看板上显示的永远是全文


def _cut(s):
    return s if len(s) <= CUT else s[:CUT] + "\n（材料过长，后略）"


def build_prompt(t):
    u = (t.get("lastUser") or {}).get("text") or ""
    a = (t.get("lastAssistant") or {}).get("text") or ""
    items = "\n".join(
        f"- [{it.get('status')}] {it.get('title') or ''}" + (f"：{_cut(it.get('gist') or '')}" if it.get("gist") else "")
        for it in t.get("items") or []
    )
    return (
        f"{ASK}\n\n【主人最后说的】\n{_cut(u)}\n\n【智能体最后回的】\n{_cut(a)}\n\n【挂着的事项】\n{items or '无'}\n\n"
        f"【它的状态】{' '.join(f['text'] for f in t.get('flags') or []) or '无特殊标记'}\n"
    )


def run(cmd, prompt, timeout=90):
    """跑一次小结命令，返回四个字段的字典；失败返回 None。"""
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
    try:
        p = subprocess.run(shlex.split(cmd), input=prompt, capture_output=True, text=True, timeout=timeout, env=env, cwd="/tmp")
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None
    result = None
    for line in (p.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d.get("result"), str):
            result = d["result"]
    if not result:
        return None
    m = re.search(r"\{.*\}", result, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    out = {k: str(d.get(k) or "").strip() for k in ("title", "what", "now", "waiting")}
    return out if out["title"] or out["what"] else None


def summarize_board(data_dir, board, now=None):
    """给内容有变化的主题补小结；每轮最多 MAX_PER_CYCLE 个，结果记回 board['topics'][*]['summary']。"""
    cmd = load_json(Path(data_dir) / "config.json", {}).get("summarizer", DEFAULT_CMD)
    if not cmd:
        return
    now = now or int(time.time() * 1000)
    path = Path(data_dir) / "summaries.json"
    cache = load_json(path, {})
    failed = cache.get("_failed") or {}  # 同一份材料试过一次没成，6 小时内不再反复重试（免得每轮都卡几分钟）
    jobs = []
    for t in board.get("topics", []):
        if t.get("stale") or t.get("effectiveLane") in ("shelved", "ignored", "archive", "cleared"):
            continue
        if not ((t.get("lastUser") or {}).get("text") or (t.get("lastAssistant") or {}).get("text")):
            continue
        key = hashlib.sha1(build_prompt(t).encode("utf-8")).hexdigest()[:16]
        old = cache.get(t["id"])
        if old and old.get("key") == key:
            t["summary"] = {k: v for k, v in old.items() if k != "key"}
        elif (failed.get(t["id"]) or {}).get("key") == key and now - (failed[t["id"]].get("at") or 0) < 6 * 3600 * 1000:
            continue
        else:
            jobs.append((t, key))
    # 每轮名额先给「等你确认」和带标记的，再按最近活动排
    rank = {"needs_you": 0, "working": 1, "planned": 2, "done_unread": 3, "done_read": 4, "idle": 5}
    jobs.sort(key=lambda j: (rank.get(j[0].get("effectiveLane"), 9), not j[0].get("flags"), -(j[0].get("lastActivityAt") or 0)))
    batch = jobs[:MAX_PER_CYCLE]
    results = orca_cli.pmap(lambda j: run(cmd, build_prompt(j[0])), batch, 2)
    ok = 0
    for (t, key), res in zip(batch, results):
        if res:
            cache[t["id"]] = dict(res, key=key, at=now)
            failed.pop(t["id"], None)
            t["summary"] = res
            ok += 1
        else:
            failed[t["id"]] = {"key": key, "at": now}
    if failed:
        cache["_failed"] = failed
    save_json(path, cache)
    board["health"] = {"summaryOk": ok, "summaryFail": len(batch) - ok}
