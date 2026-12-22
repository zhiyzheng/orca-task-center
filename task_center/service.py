"""本机常驻服务：定时采集，并提供看板网页和操作接口。"""
import json
import secrets
import subprocess
import sys
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import collect, orca_cli, userstate
from .store import load_json, save_json

WEB = Path(__file__).resolve().parent.parent / "web"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
LOOPBACK = ("127.0.0.1", "::1")


class App:
    """采集循环、操作锁和访问令牌。锁只罩住「读写状态并落盘」这一小段，不罩网络采集。"""

    def __init__(self, data_dir, interval):
        self.data_dir = Path(data_dir)
        self.interval = interval
        self.lock = threading.RLock()
        self.collecting = threading.Event()
        self.last_error = None

    def token(self):
        path = self.data_dir / "access_token"
        if not path.exists():
            with self.lock:
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(secrets.token_urlsafe(24), encoding="utf-8")
        return path.read_text(encoding="utf-8").strip()

    def collect_now(self, wait=False):
        if self.collecting.is_set():
            return False
        self.collecting.set()

        def run():
            try:
                collect.run_cycle(self.data_dir, lock=self.lock)
                self.last_error = None
            except Exception as e:  # 采集出错不能拖垮服务
                self.last_error = f"{type(e).__name__}: {e}"
                print(f"采集出错：{self.last_error}", file=sys.stderr, flush=True)
            finally:
                self.collecting.clear()

        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()
        return True

    def loop(self):
        while True:
            self.collect_now()
            time.sleep(self.interval)


def open_in_orca(app, topic_id, target, number):
    """回到 Orca：事项和远端智能体走 orca:// 链接，本机会话直接调打开命令。"""
    with app.lock:
        board = load_json(app.data_dir / "board.json", {})
    t = next((x for x in board.get("topics", []) if x["id"] == topic_id), None)
    if t is None:
        return {"ok": False, "error": "没有这个主题"}
    if target == "item" and number:
        subprocess.run(["open", f"orca://bot/{t['botId']}?botItem={number}"], capture_output=True, timeout=10)
        return {"ok": True, "how": "item", "number": number}
    if t["env"] == "local":
        _r, err = orca_cli.orca(["bot", "chats", "open", t["chatId"], "--bot", t["bot"], "--focus"])
        return {"ok": err is None, "how": "chat", "error": err}
    if t.get("isHome"):
        subprocess.run(["open", t["links"]["homeDeepLink"]], capture_output=True, timeout=10)
        return {"ok": True, "how": "home"}
    # 远端智能体的指定会话：让那台机器把这个会话开出来，本机只能跳到它的 Home
    _r, err = orca_cli.orca(["bot", "chats", "open", t["chatId"], "--bot", t["bot"], "--focus"], t["env"])
    subprocess.run(["open", t["links"]["homeDeepLink"]], capture_output=True, timeout=10)
    return {"ok": err is None, "how": "remote-chat", "error": err,
            "command": " ".join("'" + a + "'" for a in t["links"]["openChat"])}


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "TaskCenter/1.0"

        def log_message(self, fmt, *args):
            print(time.strftime("%H:%M:%S"), self.client_address[0], fmt % args, file=sys.stderr, flush=True)

        def _send(self, code, body, ctype="application/json; charset=utf-8", cookie=None):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _authed(self, query):
            """本机访问不用令牌；其它设备要带令牌（链接里的 k，或它换来的 cookie）。"""
            host = self.headers.get("Host", "").lower()
            port = self.server.server_port
            if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                return False, None
            if self.client_address[0] in LOOPBACK:
                return True, None
            token = app.token()
            k = (query.get("k") or [""])[0]
            cookies = SimpleCookie()
            try:
                cookies.load(self.headers.get("Cookie") or "")
            except Exception:  # cookie 头格式坏了就当没带
                pass
            got = k or (cookies["tc_token"].value if "tc_token" in cookies else "") or self.headers.get("X-TC-Token") or ""
            if got == token:
                return True, (f"tc_token={token}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax" if k else None)
            return False, None

        def do_GET(self):
            url = urlparse(self.path)
            ok, cookie = self._authed(parse_qs(url.query))
            if not ok:
                return self._send(401, "需要访问令牌：请用带 ?k=… 的完整链接打开本页。", "text/plain; charset=utf-8")
            if url.path == "/api/board":
                board = load_json(app.data_dir / "board.json", {})
                board["refreshing"] = app.collecting.is_set()
                board["serviceError"] = app.last_error
                return self._send(200, json.dumps(board, ensure_ascii=False), cookie=cookie)
            name = "index.html" if url.path in ("/", "") else unquote(url.path).lstrip("/")
            path = (WEB / name).resolve()
            if WEB.resolve() not in path.parents or not path.is_file():
                return self._send(404, "没有这个页面", "text/plain; charset=utf-8")
            return self._send(200, path.read_bytes(), TYPES.get(path.suffix, "application/octet-stream"), cookie=cookie)

        def do_POST(self):
            url = urlparse(self.path)
            ok, _cookie = self._authed(parse_qs(url.query))
            if not ok:
                return self._send(401, '{"ok":false,"error":"需要访问令牌"}')
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            # 自定义请求头挡住别的网页跨站提交；「回到 Orca」会在本机执行命令，只许本机页面调用
            if self.headers.get("X-TC") != "1" or (origin and origin.split("://")[-1] != host):
                return self._send(403, '{"ok":false,"error":"拒绝跨站请求"}')
            if url.path == "/api/open" and self.client_address[0] not in LOOPBACK:
                return self._send(403, '{"ok":false,"error":"只有在装了 Orca 的这台电脑上才能跳转"}')
            try:
                size = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(min(size, 1 << 20)) or b"{}")
            except ValueError:
                return self._send(400, '{"ok":false,"error":"请求不是合法的 JSON"}')
            tid = str(req.get("topicId") or "")
            if url.path == "/api/user":
                # 记下主人做了什么：面板或页面上「点了没反应」时，靠这行分清是没送到，还是没刷新
                self.log_message("%s %s %s", self.command, url.path, f"{req.get('action')} {tid[:48]}")
            if url.path == "/api/user":
                with app.lock:
                    ok, msg = userstate.apply(app.data_dir, tid, str(req.get("action") or ""), req.get("value"))
                return self._send(200 if ok else 400, json.dumps({"ok": ok, "message": msg}, ensure_ascii=False))
            if url.path == "/api/open":
                return self._send(200, json.dumps(open_in_orca(app, tid, str(req.get("target") or "chat"), req.get("number")), ensure_ascii=False))
            if url.path == "/api/read":
                t, err = collect.read_one(app.data_dir, tid)
                return self._send(200, json.dumps({"ok": t is not None, "error": err}, ensure_ascii=False))
            if url.path == "/api/refresh":
                return self._send(200, json.dumps({"ok": app.collect_now()}, ensure_ascii=False))
            return self._send(404, '{"ok":false,"error":"没有这个接口"}')

    return Handler


def main(data_dir, port, interval):
    app = App(data_dir, interval)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    print(f"Task Center http://127.0.0.1:{port}/", flush=True)
    threading.Thread(target=app.loop, daemon=True).start()
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
