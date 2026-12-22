"""对真实采集结果做结构自检。全部通过返回 0，否则 1。"""
from pathlib import Path

from .store import load_json

def run(data_dir):
    board = load_json(Path(data_dir) / "board.json", None)
    if not board:
        print("还没有看板数据，先跑 collect")
        return 1
    topics = board.get("topics", [])
    ok = True

    def check(name, cond, detail=""):
        nonlocal ok
        ok = ok and bool(cond)
        print(("通过    " if cond else "未通过  ") + name + (f"：{detail}" if detail else ""))

    cov = board.get("coverage", [])
    check("至少一个数据源", bool(cov))
    ids = [t.get("id") for t in topics]
    check("主题标识有效且唯一", all(ids) and len(set(ids)) == len(ids))
    check("主题有分组", all(t.get("effectiveLane") for t in topics))
    info = [t["id"] for t in topics for f in ("lastUser", "lastAssistant") if (t.get(f) or {}).get("text", "").endswith("…")]
    print(f"提示    正文以省略号结尾的主题 {len(info)} 个（原文本身可能就这样，仅提示）")
    counts = board.get("counts", {})
    print("各栏数量：" + "，".join(f"{k} {v}" for k, v in counts.items()))
    return 0 if ok else 1
