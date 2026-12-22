"""任务中心的单元测试：python3 -m unittest discover -s tests -v"""
import json
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from task_center import collect, lanes, service, summarize, transcript, userstate  # noqa: E402
from task_center.classify import classify_chat  # noqa: E402
from task_center.store import load_json, save_json  # noqa: E402

NOW = 1_800_000_000_000
HOUR = lanes.HOUR
DAY = lanes.DAY
PROMPT = "主人已暂停所有 worker。先看现场，做完后，没有需要主人知道或决定的事，最后只回 NO_REPLY。"
assert len(PROMPT) >= 40


def item(number, status, updated=NOW, **kw):
    return dict({"number": number, "title": f"事项 {number}", "status": status, "updatedAt": updated, "decisions": [], "links": []}, **kw)


def topic(**kw):
    base = {"id": "local:c1", "env": "local", "botId": "b1", "bot": "甲", "chatId": "c1", "chatTitle": "t", "items": [],
            "messages": [], "lastActivityAt": NOW, "agentState": "unknown", "pendingQuestions": []}
    base.update(kw)
    return base


def msg(role, text, owner=True, observed=None):
    m = {"role": role, "text": text}
    if role == "user":
        m["owner"] = owner
    if observed:
        m["observedAt"] = observed
    return m


class ClassifyTests(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(classify_chat({"title": "微信待办整理 run 11", "lastAsked": "x"}, ["微信待办整理"], False)[0], "automation_run")
        cls, reason = classify_chat({"title": "旧任务名 run 7"}, [], False)
        self.assertEqual(cls, "automation_run")
        self.assertIn("没有对上", reason)
        self.assertEqual(classify_chat({"title": "Home", "home": True}, [], False)[0], "user")
        self.assertEqual(classify_chat({"title": "x", "lastAsked": "──── From: A (a) (handoff) ──── Subject: s"}, [], True)[0], "user")
        self.assertEqual(classify_chat({"title": "x", "lastAsked": "──── From: A (a) (handoff) ──── Subject: s"}, [], False)[0], "bot_mail")
        self.assertEqual(classify_chat({"title": "your owner's agent: 微信 · 1", "lastAsked": ""}, [], False)[0], "bot_mail")
        self.assertEqual(classify_chat({"title": "帮我看看这个", "lastAsked": "帮我看看这个"}, [], False)[0], "user")


class TranscriptTests(unittest.TestCase):
    def test_owner_text(self):
        self.assertFalse(transcript.is_owner_text("──── From: TERM_1 (term_1) (handoff) ──── Subject: x\n正文"))
        self.assertFalse(transcript.is_owner_text(PROMPT + " 补充", [PROMPT]))
        self.assertFalse(transcript.is_owner_text("主人你好。" * 60 + " 做完后只回 NO_REPLY"))  # 别的智能体写的任务书
        self.assertTrue(transcript.is_owner_text("帮我看看这个会话为什么卡住了"))
        self.assertTrue(transcript.is_owner_text("主人" * 100))  # 长但没有调度用语，仍是主人打的

    def test_merge(self):
        old = [msg("user", "a"), msg("assistant", "b")]
        self.assertEqual(transcript.merge_messages([], [msg("user", "x")], None)[0][0]["observedAt"], None)
        merged, gap = transcript.merge_messages(old, [msg("user", "x")], 5)
        self.assertEqual((gap, len(merged), merged[-1]["observedAt"]), (True, 3, 5))
        merged, gap = transcript.merge_messages(old, [msg("assistant", "b"), msg("user", "c")], 5)
        self.assertEqual((gap, [m["text"] for m in merged]), (False, ["a", "b", "c"]))
        merged, gap = transcript.merge_messages(old, [msg("user", "a"), msg("assistant", "b 完整版")], 5)  # 流式输出改写了最后一条
        self.assertEqual((gap, [m["text"] for m in merged]), (False, ["a", "b 完整版"]))
        self.assertEqual(len(transcript.merge_messages([msg("user", str(i)) for i in range(400)], [msg("user", str(i)) for i in range(300, 500)], 5)[0]), 500)

    def test_read_transcript(self):
        entries = [{"kind": "message", "role": "user", "text": "问"},
                   {"kind": "tool", "name": "Bash", "state": "completed"},
                   {"kind": "question", "pending": True, "text": "选哪个？"},
                   {"kind": "question", "pending": False, "text": "旧的"},
                   {"kind": "message", "role": "assistant", "text": "API Error: boom"},
                   {"kind": "error", "text": "又挂了"}]
        with mock.patch.object(transcript, "orca", return_value=({"state": "working", "limited": False, "entries": entries}, None)):
            r, err = transcript.read_transcript("c1", None)
        self.assertIsNone(err)
        self.assertEqual([m["role"] for m in r["messages"]], ["user", "error", "error"])
        self.assertEqual((r["pendingQuestions"], r["state"], r["nTools"]), (["选哪个？"], "working", 1))


class LaneTests(unittest.TestCase):
    def test_needs_you_and_wait(self):
        t = lanes.derive(topic(items=[item(1, "needs_you", NOW - 25 * HOUR)]), NOW, 0)
        self.assertEqual((t["lane"], t["flags"][0]["text"]), ("needs_you", "已等 25 小时"))
        self.assertEqual(lanes.derive(topic(pendingQuestions=["选哪个？"]), NOW, 0)["lane"], "needs_you")
        self.assertEqual(lanes.derive(topic(agentState="blocked"), NOW, 0)["lane"], "needs_you")

    def test_working_flags(self):
        t = lanes.derive(topic(items=[item(2, "in_progress", NOW - 3 * DAY), item(3, "waiting", NOW, wait={"note": "CI"})]), NOW, 0)
        self.assertEqual(t["lane"], "working")
        kinds = sorted(f["kind"] for f in t["flags"])
        self.assertEqual(kinds, ["stalled_item", "waiting_external"])
        self.assertIn("CI", next(f["text"] for f in t["flags"] if f["kind"] == "waiting_external"))
        t = lanes.derive(topic(messages=[msg("user", "在吗", observed=NOW - 2 * HOUR)], agentState="done"), NOW, 0)
        self.assertEqual((t["lane"], t["flags"][0]["kind"]), ("working", "no_reply"))
        t = lanes.derive(topic(messages=[msg("user", "在吗"), msg("error", "API Error: x")]), NOW, 0)
        self.assertEqual((t["lane"], t["flags"][-1]["kind"], t["doing"]), ("working", "api_error", "上一轮报错中断，没有回复"))

    def test_planned_done_idle(self):
        self.assertEqual(lanes.derive(topic(items=[item(4, "planned")]), NOW, 0)["lane"], "planned")
        replied = topic(messages=[msg("user", "做", owner=True, observed=1), msg("assistant", "好了", observed=NOW - 5)], lastActivityAt=NOW - 5)
        self.assertEqual(lanes.derive(replied, NOW, NOW - 1000)["lane"], "done_unread")
        self.assertEqual(lanes.derive(replied, NOW, NOW - 1)["lane"], "idle")
        closed = topic(items=[item(5, "done", NOW - 5)], messages=[], lastActivityAt=NOW - 10)
        self.assertEqual(lanes.derive(closed, NOW, NOW - 1000)["lane"], "done_unread")
        self.assertEqual(lanes.derive(closed, NOW, NOW - 1)["lane"], "idle")

    def test_worker_mail_is_background(self):
        mail = msg("user", "──── From: STRUCTWORKER_1 (structworker_1) (handoff) ──── Subject: x\n正文", owner=False)
        # 主人问过、它答过；之后 worker 来信、它回了 NO_REPLY、又报错——这些都不是主人这个主题的动静
        t = lanes.derive(topic(messages=[msg("user", "进度如何"), msg("assistant", "进度 35%"), mail, msg("assistant", "NO_REPLY"), msg("error", "API Error: 429")],
                               lastActivityAt=NOW - 60_000), NOW, NOW - DAY)
        self.assertEqual((t["lane"], t["turnOpen"], t["flags"]), ("idle", False, []))
        self.assertEqual((t["lastUser"]["text"], t["lastAssistant"]["text"], t["lastError"]), ("进度如何", "进度 35%", None))
        # 主人的话和它的回复之间隔着 worker 来信，回复照样算数
        t = lanes.derive(topic(messages=[msg("user", "跑完就暂停"), mail, msg("assistant", "已经停了，可以迁移了")], lastActivityAt=NOW - 1000), NOW, 0)
        self.assertEqual((t["lane"], t["lastAssistant"]["text"]), ("idle", "已经停了，可以迁移了"))
        # 它在为 worker 的来信奔忙，主人说过的话又还没回完：仍然是「在做」，但不冒充成新动静
        t = lanes.derive(topic(messages=[msg("user", "问"), mail], agentState="working", lastActivityAt=NOW - 1000), NOW, 0)
        self.assertEqual(t["lane"], "working")
        self.assertTrue(t["doing"].startswith("正在处理你"), t["doing"])

    def test_only_items_when_owner_did_not_speak(self):
        mail = msg("user", "──── From: TERM_1 (term_1) (handoff) ──── Subject: x\n正文", owner=False)
        chatter = topic(messages=[mail, msg("assistant", "收到"), mail], items=[item(9, "in_progress", NOW - 2 * HOUR)], lastActivityAt=NOW - 1000)
        t = lanes.derive(chatter, NOW, 0)
        self.assertEqual((t["lane"], t["ownerTalk"], t["hidden"], t["lastUser"], t["lastAssistant"], t["doing"]),
                         ("working", False, False, None, None, "事项在推进（2 小时前有更新）"))
        t = lanes.derive(topic(messages=[mail, msg("assistant", "收到")], lastActivityAt=NOW - 1000), NOW, 0)
        self.assertTrue(t["hidden"])  # 既没有主人的话也没有事项：智能体之间的往来，不上看板
        t = lanes.derive(topic(messages=[mail], agentState="blocked"), NOW, 0)
        self.assertEqual((t["hidden"], t["lane"]), (False, "needs_you"))  # 但它卡在等主人批准，还是要让主人看见

    def test_rel(self):
        self.assertEqual(lanes.rel(NOW - 30_000, NOW), "刚刚")
        self.assertEqual(lanes.rel(NOW - 25 * HOUR, NOW, "", 2 * DAY), "25 小时")
        self.assertEqual(lanes.rel(NOW - 3 * 86400_000, NOW), "3 天前")
        self.assertEqual(lanes.rel(None, NOW), "—")


class UserStateTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.state = {}

    def tearDown(self):
        self.dir.cleanup()

    def test_first_seen_and_shelve_and_ignore_are_exclusive(self):
        t = topic(messages=[msg("user", "做"), msg("assistant", "好")], lastActivityAt=NOW - 50)
        userstate.ensure_seen(self.state, [t], NOW)
        self.assertEqual(self.state["local:c1"]["seenAt"], NOW - 50)
        t = lanes.derive(t, NOW, NOW - 50)
        userstate.overlay({"topics": [t]}, self.state, NOW)
        self.assertEqual(t["effectiveLane"], "idle")
        s = self.state["local:c1"]
        s.update(shelvedAt=NOW, knownQuestions=userstate.question_keys(t), snapLastAssistant=userstate.text_hash("好"))
        assert t["lane"] == "idle"
        userstate.overlay({"topics": [t]}, self.state, NOW)
        self.assertEqual(t["effectiveLane"], "shelved")
        s.update(ignoredAt=NOW, shelvedAt=None)
        userstate.overlay({"topics": [t]}, self.state, NOW)
        self.assertEqual((t["effectiveLane"], t["user"]["shelvedAt"]), ("ignored", None))
        # 通过主人的操作改时也一样：搁置和忽略只能占一个
        data = Path(self.dir.name)
        save_json(data / "board.json", {"topics": [t]})
        save_json(data / "userstate.json", self.state)
        userstate.apply(data, "local:c1", "shelve", now=NOW)
        st = userstate.load(data)["local:c1"]
        self.assertEqual((st["shelvedAt"] is not None, st["ignoredAt"]), (True, None))
        userstate.apply(data, "local:c1", "ignore", now=NOW)
        st = userstate.load(data)["local:c1"]
        self.assertEqual((st["shelvedAt"], st["ignoredAt"] is not None), (None, True))

    def test_shelve_returns_on_new_question_or_reply(self):
        q = dict(item(1, "needs_you", NOW - 5 * HOUR), decisions=[{"question": "留不留？", "options": [{"label": "留"}, {"label": "删"}]}])

        def shelved(t, known=None, reply="旧的"):
            # 归档那一刻：它问过哪些问题、它最后回了什么。没特别指定时，手上这些问题都算问过的
            return {**t, "id": "local:c1", "user": {"shelvedAt": NOW - HOUR, "knownQuestions": userstate.question_keys(t) if known is None else known,
                    "snapLastAssistant": userstate.text_hash(reply), "seenAt": 0, "tags": []}}

        same = shelved(lanes.derive(topic(items=[q], lastActivityAt=NOW - 5 * HOUR), NOW, 0), reply=None)
        self.assertEqual(userstate.review_filing({"local:c1": same["user"]}, [same], NOW), 0)
        known = same["user"]["knownQuestions"]
        touched = shelved(lanes.derive(topic(items=[dict(q, updatedAt=NOW - 1000)], lastActivityAt=NOW - 1000), NOW, 0), known=known, reply=None)
        self.assertEqual(userstate.review_filing({"local:c1": touched["user"]}, [touched], NOW), 0)  # 事项有动静，但问的还是同一件事
        moved = shelved(lanes.derive(topic(items=[dict(q, decisions=[{"question": "删不删？"}])], lastActivityAt=NOW - 1000), NOW, 0), known=known, reply=None)
        self.assertEqual(userstate.review_filing({"local:c1": moved["user"]}, [moved], NOW), 1)
        self.assertEqual((moved["user"]["shelvedAt"], moved["user"]["returnedReason"]), (None, "needs_you"))
        working = shelved(topic(lane="working", lastActivityAt=NOW - 10, turnOpen=True, lastAssistant={"text": "新的"}))
        self.assertEqual(userstate.review_filing({"local:c1": working["user"]}, [working], NOW), 0)  # 还在做，不转出
        replied = shelved(topic(lane="done_unread", lastActivityAt=NOW - 10, turnOpen=False, lastAssistant={"text": "做完了"}))
        self.assertEqual(userstate.review_filing({"local:c1": replied["user"]}, [replied], NOW), 1)

    def test_ignored_stays_hidden_until_a_new_question(self):
        q = dict(item(1, "needs_you", NOW - 5 * HOUR), decisions=[{"question": "留不留？"}])

        def ignored(t, known=None, reply="旧的"):
            return {**t, "id": "local:c1", "user": {"ignoredAt": NOW - HOUR, "shelvedAt": None, "knownQuestions": userstate.question_keys(t) if known is None else known,
                    "snapLastAssistant": userstate.text_hash(reply), "seenAt": 0, "tags": []}}

        same = ignored(lanes.derive(topic(items=[q], lastActivityAt=NOW - 1000), NOW, 0), reply=None)
        userstate.overlay({"topics": [same]}, {"local:c1": same["user"]}, NOW)
        self.assertEqual(same["effectiveLane"], "ignored")  # 还在等你，但你忽略了：不再出现在「等你」
        self.assertEqual(userstate.review_filing({"local:c1": same["user"]}, [same], NOW), 0)
        known = same["user"]["knownQuestions"]
        moved = ignored(lanes.derive(topic(items=[dict(q, decisions=[{"question": "删不删？"}])], lastActivityAt=NOW - 1000), NOW, 0), known=known, reply=None)
        self.assertEqual(userstate.review_filing({"local:c1": moved["user"]}, [moved], NOW), 1)  # 没见过的新问题才提醒
        self.assertEqual((moved["user"]["ignoredAt"], moved["user"]["returnedReason"]), (None, "needs_you"))
        back = ignored(lanes.derive(topic(items=[q], pendingQuestions=["老问题"], lastActivityAt=NOW - 1000), NOW, 0), known=known + [userstate.text_hash("老问题")], reply=None)
        self.assertEqual(userstate.review_filing({"local:c1": back["user"]}, [back], NOW), 0)  # 问过的问题滚出对话窗口又回来，不算新问题
        replied = ignored(topic(lane="done_unread", lastActivityAt=NOW - 10, turnOpen=False, lastAssistant={"text": "回话了"}))
        self.assertEqual(userstate.review_filing({"local:c1": replied["user"]}, [replied], NOW), 0)  # 只是回了话：不打扰
        legacy = ignored(lanes.derive(topic(items=[q]), NOW, 0))
        legacy["user"].pop("knownQuestions")  # 改口径之前忽略的记录没存问题清单
        self.assertEqual(userstate.review_filing({"local:c1": legacy["user"]}, [legacy], NOW), 0)  # 把手上这个问题当作已经知道
        working = ignored(topic(lane="working", lastActivityAt=NOW - 10))
        userstate.overlay({"topics": [working]}, {"local:c1": working["user"]}, NOW)
        self.assertEqual(working["effectiveLane"], "ignored")

    def test_recent_keeps_seven_days(self):
        quiet = [msg("user", "做"), msg("assistant", "好", observed=NOW - 8 * DAY)]  # 它这句回复是看板运行时才看到的
        fresh = lanes.derive(topic(id="local:c1", messages=quiet, lastActivityAt=NOW - 3 * DAY), NOW, NOW - 3 * DAY)
        old = lanes.derive(topic(id="local:c2", messages=quiet, lastActivityAt=NOW - 8 * DAY), NOW, NOW - 7.5 * DAY)  # 看过，没待办
        unseen = lanes.derive(topic(id="local:c3", messages=quiet, lastActivityAt=NOW - 8 * DAY), NOW, NOW - 10 * DAY)  # 它回了话，你一直没看
        board = {"topics": [fresh, old, unseen]}
        userstate.overlay(board, {}, NOW)
        self.assertEqual([t["effectiveLane"] for t in board["topics"]], ["idle", "archive", "done_unread"])
        self.assertEqual((board["counts"]["idle"], board["counts"]["archive"], board["counts"]["done_unread"]), (1, 1, 1))

    def test_ignored_is_cleared_after_a_week(self):
        a = dict(topic(id="local:c1", lastActivityAt=NOW - 1000), lane="working")
        b = dict(topic(id="local:c2", lastActivityAt=NOW - 1000), lane="idle")
        board = {"topics": [a, b]}
        st = {"local:c1": {"ignoredAt": NOW - 3 * DAY, "seenAt": 0, "tags": []}, "local:c2": {"ignoredAt": NOW - 8 * DAY, "seenAt": 0, "tags": []}}
        userstate.overlay(board, st, NOW)
        self.assertEqual([t["effectiveLane"] for t in board["topics"]], ["ignored", "cleared"])  # 忽略满 7 天的清掉
        self.assertEqual((board["counts"]["ignored"], board["counts"]["cleared"]), (1, 1))
        back = {**topic(id="local:c2", lane="needs_you", items=[dict(item(1, "needs_you"), decisions=[{"question": "新的？"}])]),
                "user": dict(st["local:c2"], knownQuestions=[])}
        self.assertEqual(userstate.review_filing({"local:c2": back["user"]}, [back], NOW), 1)  # 清掉的也只是不显示：有新问题照样回来

    def test_seen_moves_done_unread_to_done_read(self):
        t2 = lanes.derive(topic(id="local:c2", messages=[msg("user", "做"), msg("assistant", "好", observed=NOW - 5)], lastActivityAt=NOW - 5), NOW, NOW - 1000)
        st = {"local:c2": {"seenAt": NOW - 1000, "tags": []}}
        userstate.overlay({"topics": [t2]}, st, NOW)
        self.assertEqual(t2["effectiveLane"], "done_unread")
        save_json(Path(self.dir.name) / "board.json", {"topics": [t2]})
        save_json(Path(self.dir.name) / "userstate.json", st)
        self.assertEqual(userstate.apply(self.dir.name, "local:c2", "seen", now=NOW)[0], True)
        board = load_json(Path(self.dir.name) / "board.json", {})
        self.assertEqual((board["topics"][0]["effectiveLane"], board["counts"]["done_read"], board["counts"]["idle"]), ("done_read", 1, 0))


class FakeOrca:
    """一套假数据：本机两个 bot（其中一个是远端的，不该在本机重复出现），远端两台（其中一台连不上）。"""

    def __init__(self):
        self.calls = []

    def __call__(self, args, env=None, timeout=90):
        self.calls.append((env, args[0:2]))
        if env == "dead":
            return None, "连不上"
        if args[:2] == ["environment", "list"]:
            return {"environments": [{"id": "e1", "name": "demo-orca"}, {"id": "e2", "name": "dead"}]}, None
        if args[:2] == ["bot", "list"]:
            # 丁带 server：是远端的 bot 被本机列表一起带出来，不该算本机的
            local = [{"id": "a", "name": "甲"}, {"id": "b", "name": "乙"}, {"id": "z", "name": "丁", "server": {"name": "demo-orca"}}]
            return {"bots": local if env is None else [{"id": "c", "name": "丙"}]}, None
        if args[:2] == ["automations", "list"]:
            return {"automations": [{"name": "巡检", "bot": {"botId": "a"}, "lastRunAt": NOW - 9, "enabled": True, "prompt": PROMPT}]}, None
        if args[:2] == ["agent", "list"]:
            return {"agents": [{"orcaSessionId": "a-home", "state": "done"}]}, None
        if args[:2] == ["agent", "read"]:
            cid = args[2]
            text = {"a-home": [("user", "在吗"), ("assistant", "在的，" + "很长的回复" * 80)],
                    "b-talk": [("user", "帮我修"), ("error", "API Error: x")],
                    "c-item": [("user", PROMPT), ("assistant", "好的"), ("user", "──── From: T ──── Subject: y 来信正文")]}.get(cid, [])
            entries = [{"kind": "message", "role": "error" if r == "error" else r, "text": t} for r, t in text]
            return {"state": "done", "limited": False, "entries": entries}, None
        name = args[args.index("--bot") + 1]
        if args[:2] == ["bot", "chats"]:
            chats = {
                "甲": [{"id": "a-home", "title": "Home", "home": True, "lastActivityAt": NOW - 5},
                       {"id": "a-run", "title": "巡检 run 3", "lastActivityAt": NOW - 9, "lastAsked": PROMPT},
                       {"id": "a-mail", "title": "接管 #1", "lastActivityAt": NOW - 9, "lastAsked": "──── From: TERM_1 (handoff) ──── Subject: x"},
                       {"id": "a-closed", "title": "旧的", "closed": True, "lastActivityAt": NOW - 10 * DAY},
                       {"id": "a-empty", "title": "", "lastActivityAt": NOW - 10 * DAY}],
                "乙": [{"id": "b-talk", "title": "帮我修", "lastActivityAt": NOW - HOUR}],
                "丙": [{"id": "c-item", "title": "项目", "lastActivityAt": NOW - 2 * HOUR}],
            }[name]
            return {"chats": chats}, None
        if args[:3] == ["bot", "item", "list"]:
            items = {"丙": [item(7, "needs_you", NOW - 30 * HOUR, chat={"id": "c-item", "title": "项目"}, question={
                "gist": "卡住了", "decisions": [{"question": "留不留？", "replies": [{"label": "留", "recommended": True}, {"label": "删"}]}]})]}.get(name, [])
            return {"items": items, "counts": {}}, None
        raise AssertionError(f"意外的命令：{args}")


def patched(fake):
    """把采集和读会话两处的 orca 调用都换成假实现。"""
    return mock.patch.multiple(collect.orca_cli, orca=fake), mock.patch.object(transcript, "orca", fake)


class CollectTests(unittest.TestCase):
    def test_cycle(self):
        with tempfile.TemporaryDirectory() as d, patched(FakeOrca())[0], patched(FakeOrca())[1]:
            board = collect.run_cycle(d, summaries=False)
            by_id = {t["id"]: t for t in board["topics"]}
        self.assertEqual(sorted(by_id), ["demo-orca:c-item", "local:a-home", "local:b-talk"])  # 没有定时任务、来信、空会话、已关闭会话
        self.assertEqual([c["env"] for c in board["coverage"]], ["local", "demo-orca", "dead"])
        self.assertEqual([c["ok"] for c in board["coverage"]], [True, True, False])
        self.assertIn("连不上", board["coverage"][2]["error"])
        self.assertEqual(sorted(b["name"] for b in board["bots"]), ["丙", "乙", "甲"])  # 本机只算没有 server 的
        self.assertEqual((board["background"][0]["name"], board["background"][0]["bot"]), ("巡检", "甲"))
        home = by_id["local:a-home"]
        self.assertEqual((home["agentState"], len(home["lastAssistant"]["text"]), home["lane"]), ("done", 403, "idle"))
        talk = by_id["local:b-talk"]
        self.assertEqual((talk["lane"], talk["flags"][-1]["kind"], talk["user"]["seenAt"]), ("working", "api_error", NOW - HOUR))
        remote = by_id["demo-orca:c-item"]
        self.assertEqual((remote["lane"], remote["items"][0]["decisions"][0]["options"][0]["label"]), ("needs_you", "留"))
        self.assertIn("botItem=7", remote["items"][0]["deepLink"])
        self.assertEqual([m["text"] for m in remote["messages"] if m["role"] == "user" and m["owner"]], [])  # 任务书和来信都不是主人打的

    def test_dead_host_keeps_previous_topics(self):
        dead = lambda args, env=None, timeout=90: (None, "断线") if env else FakeOrca()(args, env)  # noqa: E731
        with tempfile.TemporaryDirectory() as d, patched(FakeOrca())[0], patched(FakeOrca())[1]:
            first = collect.run_cycle(d, summaries=False)
            stale = [t for t in first["topics"] if t["env"] == "demo-orca"]
            with patched(dead)[0], patched(dead)[1]:
                second = collect.run_cycle(d, summaries=False)
        cov = next(c for c in second["coverage"] if c["env"] == "demo-orca")
        self.assertEqual((cov["ok"], cov["staleSince"]), (False, second["generatedAt"]))
        kept = [t for t in second["topics"] if t["env"] == "demo-orca"]
        self.assertEqual([t["id"] for t in kept], [t["id"] for t in stale])
        self.assertTrue(all(t["stale"] for t in kept))


class SummarizeTests(unittest.TestCase):
    def test_cache_and_fallback(self):
        t = topic(messages=[msg("user", "帮我看看这个会话为什么卡住了，谢谢。后面还有很多字"), msg("assistant", "好")], lane="working", effectiveLane="working",
                  lastUser={"text": "帮我看看这个会话为什么卡住了，谢谢。后面还有很多字"}, lastAssistant={"text": "好"})
        with tempfile.TemporaryDirectory() as d:
            replies = [{"title": "会话卡住", "what": "看看为什么卡", "now": "在查", "waiting": "等智能体自己"}]
            save_json(Path(d) / "config.json", {"summarizer": "mock"})
            with mock.patch.object(summarize, "run", return_value=replies[0]):
                summarize.summarize_board(d, {"topics": [t]}, now=NOW)
                self.assertEqual(t["summary"]["title"], "会话卡住")
                with mock.patch.object(summarize, "run", side_effect=AssertionError("内容没变就不该再调模型")):
                    summarize.summarize_board(d, {"topics": [t]}, now=NOW)
            save_json(Path(d) / "config.json", {"summarizer": ""})
            with mock.patch.object(summarize, "run", side_effect=AssertionError("关掉小结后不该调模型")):
                summarize.summarize_board(d, {"topics": [t]}, now=NOW)
        self.assertEqual(collect.fallback_title(t), "帮我看看这个会话为什么卡住了，谢谢")

    def test_prompt_is_full_text(self):
        long_text = "很长的原话" * 300
        prompt = summarize.build_prompt(topic(lastUser={"text": long_text}, lastAssistant=None, items=[item(1, "in_progress")]))
        self.assertIn(long_text, prompt)  # 给模型的材料是全文
        self.assertIn(json.dumps({"ok": 1}), json.dumps({"ok": 1}))


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        save_json(Path(self.dir.name) / "board.json", {"topics": [], "coverage": [], "counts": {}})
        self.app = service.App(self.dir.name, 10_000)
        self.server = service.ThreadingHTTPServer(("127.0.0.1", 0), service.make_handler(self.app))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def get(self, path, headers=None):
        c = HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", path, headers=headers or {})
        r = c.getresponse()
        body = r.read()
        c.close()
        return r.status, body

    def post(self, path, body, headers=None):
        c = HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Content-Type": "application/json", "X-TC": "1"}
        h.update(headers or {})
        c.request("POST", path, body=json.dumps(body).encode(), headers=h)
        r = c.getresponse()
        out = r.read()
        c.close()
        return r.status, out

    def test_page_and_api(self):
        status, body = self.get("/")
        self.assertEqual((status, b'id="board"' in body), (200, True))
        self.assertEqual(self.get("/../task_center/service.py")[0], 404)
        self.assertEqual(json.loads(self.get("/api/board")[1])["refreshing"], False)
        self.assertEqual(self.post("/api/user", {"topicId": "x", "action": "seen"}, {"X-TC": ""})[0], 403)  # 跨站提交
        self.assertEqual(self.post("/api/user", {"topicId": "x", "action": "seen"}, {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.post("/api/user", {"topicId": "x", "action": "seen"})[0], 400)  # 没有这个主题
        self.assertEqual(self.post("/api/user", {"topicId": "x", "action": "dance"})[0], 400)

    def test_other_devices_need_token(self):
        handler = self.server.RequestHandlerClass
        original = handler._authed
        results = {}
        try:
            def fake_auth(self, query):
                results["loopback"] = original(self, query)
                self.client_address = ("100.1.2.3", 1111)
                results["no_token"] = original(self, query)
                results["query_token"] = original(self, {"k": [self.server.app_token()]})
                return results["query_token"]
            handler._authed = fake_auth
            self.server.app_token = self.app.token
            self.get("/api/board")
        finally:
            handler._authed = original
        self.assertEqual(results["loopback"][0], True)
        self.assertEqual(results["no_token"][0], False)
        self.assertEqual(results["query_token"], (True, "tc_token=" + self.app.token() + "; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"))

    def test_open_in_orca(self):
        local = {"id": "local:c", "env": "local", "botId": "b", "bot": "甲", "chatId": "c", "links": {"homeDeepLink": "orca://bot/b", "openChat": ["orca", "x"]}}
        remote = {"id": "demo-orca:c", "env": "demo-orca", "botId": "r", "bot": "丙", "chatId": "c", "isHome": False, "links": local["links"]}
        save_json(Path(self.dir.name) / "board.json", {"topics": [local, remote]})
        with mock.patch.object(service.orca_cli, "orca", return_value=({"ok": 1}, None)) as cli, mock.patch.object(service.subprocess, "run") as run:
            self.assertEqual(service.open_in_orca(self.app, "local:c", "chat", None)["how"], "chat")
            cli.assert_called_with(["bot", "chats", "open", "c", "--bot", "甲", "--focus"])
            self.assertEqual(len(cli.call_args.args), 1)  # 本机会话不带 --environment
            r = service.open_in_orca(self.app, "demo-orca:c", "item", 7)
            self.assertEqual(run.call_args.args[0], ["open", "orca://bot/r?botItem=7"])
            r = service.open_in_orca(self.app, "demo-orca:c", "chat", None)
            self.assertEqual((r["how"], cli.call_args.args[1]), ("remote-chat", "demo-orca"))
            self.assertEqual(run.call_args.args[0], ["open", "orca://bot/b"])


if __name__ == "__main__":
    unittest.main()
