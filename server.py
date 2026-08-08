"""本地对局服务器（T04/T06）：Web 服务 + 对局循环后台线程。

用法：
    python server.py                 # 启动并自动打开浏览器
    python server.py --new           # 忽略旧存档，强制开新局
    python server.py --port 8000
    python server.py --no-browser

API：
    GET  /api/state                  对局全量状态（网页轮询）
    GET  /api/file/{red,black}.md    下载某方提示词
    POST /api/move   {text, force?}  提交走法（force 用于暂停后人工强制走子）
    POST /api/reset  {swap?}         开新局（swap=交换先后手）
    POST /api/adjudicate {result}    人工判终（r/b/draw）
"""

import argparse
import json
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xiangqi.protocol import GameLoop, render_agent_prompt  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(ROOT, "web")
DEFAULT_GAME_DIR = os.path.join(ROOT, "game")

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


class Arena:
    """持有对局循环 + 后台线程，集中加锁。"""

    def __init__(self, game_dir, new=False, retry_limit=5, poll_interval=0.5):
        if new and os.path.exists(game_dir):
            # 清理旧存档（保留日志）
            for name in ("state.json", "red.md", "black.md"):
                p = os.path.join(game_dir, name)
                if os.path.exists(p):
                    os.remove(p)
        self.loop = GameLoop.from_dir(game_dir, retry_limit=retry_limit,
                                      poll_interval=poll_interval)
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            self.loop.run()
        except Exception:
            self.loop.log("后台循环异常（详见控制台）")

    def state(self):
        with self.lock:
            return self.loop.state_dict()

    def move(self, text, force=False):
        with self.lock:
            if force and self.loop.paused:
                self.loop.paused = False
                self.loop.pause_reason = None
                self.loop.retry_counts = {"r": 0, "b": 0}
                self.loop.log("人工介入：解除暂停，继续对局")
            return self.loop.submit_move(self.loop.game.turn, text)

    def reset(self, swap=False):
        with self.lock:
            return self.loop.reset(swap=swap)

    def pause(self):
        with self.lock:
            return self.loop.pause()

    def resume(self):
        with self.lock:
            return self.loop.resume()

    def adjudicate(self, result):
        with self.lock:
            return {"ok": self.loop.adjudicate_manual(result)}


class Handler(BaseHTTPRequestHandler):
    arena = None

    def log_message(self, *args):
        pass

    def _send(self, body, ctype="application/json; charset=utf-8", code=200):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False), code=code)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/state":
            return self._json(self.arena.state())
        if path.startswith("/api/agent/"):
            # 参赛提示词下载（附件名与真正的 red.md/black.md 严格区分）
            name = path.rsplit("/", 1)[-1]
            side = {"red.md": "r", "black.md": "b"}.get(name)
            if side is None:
                return self._json({"error": "bad file"}, 400)
            content = render_agent_prompt(side, self.arena.loop.game_dir)
            fname = "red_agent.md" if side == "r" else "black_agent.md"
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % fname)
            self.send_header("Content-Length", str(len(content.encode("utf-8"))))
            self.end_headers()
            return self.wfile.write(content.encode("utf-8"))
        if path.startswith("/api/file/"):
            name = path.rsplit("/", 1)[-1]
            if name not in ("red.md", "black.md"):
                return self._json({"error": "bad file"}, 400)
            fp = os.path.join(self.arena.loop.game_dir, name)
            try:
                with open(fp, encoding="utf-8") as f:
                    content = f.read()
            except OSError:
                content = ""
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % name)
            self.send_header("Content-Length", str(len(content.encode("utf-8"))))
            self.end_headers()
            return self.wfile.write(content.encode("utf-8"))
        if path == "/":
            path = "/index.html"
        fp = os.path.normpath(os.path.join(WEB_DIR, path.lstrip("/")))
        if not fp.startswith(WEB_DIR):
            return self._json({"error": "forbidden"}, 403)
        if os.path.isfile(fp):
            ctype = _CONTENT_TYPES.get(os.path.splitext(fp)[1].lower(),
                                       "application/octet-stream")
            with open(fp, "rb") as f:
                return self._send(f.read(), ctype)
        return self._json({"error": "not found"}, 404)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        text = None
        for enc in ("utf-8", "gbk"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = raw.decode("utf-8", errors="replace")
        try:
            return json.loads(text or "{}")
        except json.JSONDecodeError:
            return {}

    def do_POST(self):
        path = self.path.split("?")[0]
        data = self._read_json()
        if path == "/api/move":
            return self._json(self.arena.move(str(data.get("text", "")),
                                              force=bool(data.get("force"))))
        if path == "/api/reset":
            self.arena.reset(swap=bool(data.get("swap")))
            return self._json({"ok": True})
        if path == "/api/restart":
            self.arena.reset(swap=False)
            return self._json({"ok": True})
        if path == "/api/pause":
            return self._json({"ok": self.arena.pause()})
        if path == "/api/resume":
            return self._json({"ok": self.arena.resume()})
        if path == "/api/adjudicate":
            result = data.get("result")
            if result not in ("r", "b", "draw"):
                return self._json({"error": "bad result"}, 400)
            return self._json(self.arena.adjudicate(result))
        return self._json({"error": "not found"}, 404)


def main():
    ap = argparse.ArgumentParser(description="象棋竞技场对局服务器")
    ap.add_argument("--dir", default=DEFAULT_GAME_DIR, help="对局文件目录")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--new", action="store_true", help="忽略旧存档开新局")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    arena = Arena(args.dir, new=args.new)
    Handler.arena = arena
    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = "http://127.0.0.1:%d" % args.port
    print("=" * 56)
    print("  象棋竞技场 对局服务器已启动")
    print("  观战/操作网页：%s" % url)
    print("  对局文件目录：%s" % args.dir)
    print("  提示词文件：red.md / black.md（在该目录下）")
    print("  按 Ctrl+C 停止")
    print("=" * 56)
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()
