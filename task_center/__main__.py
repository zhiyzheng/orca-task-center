"""命令行入口：collect / print / user / verify / serve。"""
import argparse
import sys
from pathlib import Path

from . import collect, render_md, userstate
from .store import load_json

DEFAULT_DATA = str(Path.home() / "Library" / "Application Support" / "orca-task-center")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="task_center", description="任务中心：按主题看每个智能体跟主人说到哪了")
    ap.add_argument("--data-dir", default=DEFAULT_DATA, help="数据目录（默认 %(default)s）")
    ap.add_argument("--no-summaries", action="store_true", help="collect 时先不写模型小结")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", default=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("collect", help="跑一轮采集", parents=[common])
    sub.add_parser("print", help="把看板打成 Markdown", parents=[common])
    sub.add_parser("verify", help="对真实数据做结构自检", parents=[common])
    u = sub.add_parser("user", help="改一个主题的用户状态", parents=[common])
    u.add_argument("action", choices=userstate.ACTIONS)
    u.add_argument("topic_id")
    u.add_argument("value", nargs="?")
    s = sub.add_parser("serve", help="常驻：定时采集，并提供网页和接口", parents=[common])
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--interval", type=int, default=120, help="采集间隔秒数")
    args = ap.parse_args(argv)

    if args.cmd == "collect":
        board = collect.run_cycle(args.data_dir, summaries=not args.no_summaries)
        counts = board.get("counts", {})
        print(f"已采集 {len(board.get('topics', []))} 个主题，耗时 {round(board.get('cycleMs', 0) / 1000, 1)} 秒："
              + "，".join(f"{k} {v}" for k, v in counts.items() if v))
        for e in board.get("errors", []):
            print("  问题：" + e, file=sys.stderr)
    elif args.cmd == "print":
        board = load_json(Path(args.data_dir) / "board.json", None)
        if not board:
            sys.exit("还没有看板数据，先跑 collect")
        print(render_md.render(board))
    elif args.cmd == "user":
        ok, msg = userstate.apply(args.data_dir, args.topic_id, args.action, args.value)
        print(msg if ok else "失败：" + msg)
        sys.exit(0 if ok else 1)
    elif args.cmd == "verify":
        from . import verify

        sys.exit(verify.run(args.data_dir))
    elif args.cmd == "serve":
        from . import service

        service.main(args.data_dir, args.port, args.interval)


if __name__ == "__main__":
    main()
