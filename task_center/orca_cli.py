"""调用 orca 命令行：统一超时、JSON 解析和并发。"""
import json
import os
import shlex
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor


def _orca_binary():
    cmd = os.environ.get("ORCA_CLI_COMMAND") or shutil.which("orca") or "/Applications/Orca.app/Contents/Resources/bin/orca"
    return shlex.split(cmd) if " " in cmd else [cmd]


ORCA = _orca_binary()
TIMEOUT = 90


def orca(args, env=None, timeout=TIMEOUT):
    """跑 orca <args> --json，返回 (result, None) 或 (None, 错误说明)。从不抛异常。"""
    cmd = ORCA + list(args)
    if env:
        cmd += ["--environment", env]
    cmd.append("--json")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f"超时（{timeout} 秒）"
    except OSError as e:
        return None, f"无法运行 orca：{e}"
    out = (p.stdout or "").strip()
    if not out:
        return None, ((p.stderr or "").strip() or f"退出码 {p.returncode}")[:300]
    try:
        d = json.loads(out)
    except ValueError:
        return None, out[:300]
    if isinstance(d, dict) and d.get("ok") is False:
        err = d.get("error") or {}
        return None, (err.get("message") if isinstance(err, dict) else str(err)) or "unknown error"
    return (d.get("result", d) if isinstance(d, dict) else d), None


def pmap(fn, items, max_workers=4):
    """并发跑 fn(item)，保持原顺序返回结果列表。fn 自己负责不抛异常。"""
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        return list(ex.map(fn, items))
