"""本地对局服务器（T04/T06）：Web 服务 + HTTP API 对局循环。

agent（外部 AI）通过 HTTP API 参赛，不涉及任何文件读写：
- GET  /api/state?trim=1    对局状态（agent 精简视图；?ascii=1 纯 ASCII；?flip=1 黑方视角）
- GET  /api/notify          长轮询：挂起等待状态变化（对手走子/暂停/恢复/终局）
- POST /api/move    {side, text} 或 {side, from, to}，提交走法
                   （force 用于暂停后人工强制走子；side 缺省=按当前轮次）

用法：
    python server.py                 # 启动并自动打开浏览器
    python server.py --new           # 忽略旧存档，强制开新局
    python server.py --port 8000
    python server.py --no-browser

API：
    GET  /api/state                 对局全量状态（网页用）或精简视图（agent 用）
    GET  /api/notify?seq=N&timeout=30   长轮询等待状态变化
    GET  /api/pgn                   全谱 PGN 导出
    GET  /api/game                  完整对局 JSON 导出
    GET  /api/agent/{red,black}.md  下载参赛提示词（附件名 red/black_agent.md）
    POST /api/move   {side?, text | from+to, force?}
    POST /api/reset  {swap?}         开新局（swap=交换先后手）
    POST /api/pause / POST /api/resume
    POST /api/adjudicate {result}    人工判终（r/b/draw）
"""

import argparse
import json
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from xiangqi.protocol import GameLoop, render_agent_prompt, DEFAULT_BASE_URL  # noqa: E402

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
    """持有对局循环，集中加锁；提供长轮询通知（Condition 绑同一把锁）。"""

    def __init__(self, game_dir, new=False, retry_limit=5, base_url=DEFAULT_BASE_URL):
        if new and os.path.exists(game_dir):
            # 清理旧存档（保留日志）；旧版本遗留的 md 协议文件一并清掉
            for name in ("state.json", "red.md", "black.md",
                         "red.md.prev", "black.md.prev"):
                p = os.path.join(game_dir, name)
                if os.path.exists(p):
                    os.remove(p)
        self.loop = GameLoop.from_dir(game_dir, retry_limit=retry_limit,
                                      base_url=base_url)
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)  # 长轮询：状态变化唤醒等待者

    def state(self, trim=False, ascii_only=False, flip=False):
        with self.lock:
            return self.loop.state_dict(trim=trim, ascii_only=ascii_only, flip=flip)

    def _notify(self):
        # 必须在持锁状态下调用：状态已变化，唤醒所有 notify 等待者
        self.cond.notify_all()

    def move(self, text=None, force=False, side=None, from_=None, to_=None):
        with self.lock:
            if force and self.loop.paused:
                self.loop.paused = False
                self.loop.pause_reason = None
                self.loop.retry_counts = {"r": 0, "b": 0}
                self.loop._clock_start()  # 人工介入解除暂停 → 计时续走
                self.loop.log("人工介入：解除暂停，继续对局")
            ev = self.loop.submit_move(side, text=text, from_=from_, to_=to_)
            self._notify()
            return ev

    def reset(self, swap=False):
        with self.lock:
            ev = self.loop.reset(swap=swap)
            self._notify()
            return ev

    def pause(self):
        with self.lock:
            ev = self.loop.pause()
            self._notify()
            return ev

    def resume(self):
        with self.lock:
            ev = self.loop.resume()
            self._notify()
            return ev

    def adjudicate(self, result):
        with self.lock:
            ev = {"ok": self.loop.adjudicate_manual(result)}
            self._notify()
            return ev

    def wait_change(self, last_seq, timeout=60):
        """长轮询：等待对局状态变化（change_seq 递增）。

        返回 {"changed", "seq", "timed_out"}：超时 timed_out=true，变化 timed_out=false，
        客户端可据此区分"服务器超时"与"连接异常/断连"。
        """
        with self.lock:
            if self.loop.change_seq != last_seq:
                return {"changed": True, "seq": self.loop.change_seq,
                        "timed_out": False}
            waited = self.cond.wait_for(
                lambda: self.loop.change_seq != last_seq, timeout)
            return {"changed": waited, "seq": self.loop.change_seq,
                    "timed_out": not waited}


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
        parts = self.path.split("?", 1)
        path = parts[0]
        qs = parse_qs(parts[1]) if len(parts) > 1 else {}
        if path == "/api/state":
            # ?trim=1：agent 精简视图；?ascii=1：全 ASCII（recent_history 去中文）；
            # ?flip=1：board_ascii/fen 按黑方视角（行列镜像）
            trim = qs.get("trim", ["0"])[0] in ("1", "true", "yes")
            ascii_only = qs.get("ascii", ["0"])[0] in ("1", "true", "yes")
            flip = qs.get("flip", ["0"])[0] in ("1", "true", "yes")
            return self._json(self.arena.state(trim=trim, ascii_only=ascii_only,
                                               flip=flip))
        if path == "/api/notify":
            # 长轮询：挂起等待对局状态变化（对手走子/暂停/恢复/终局），变化或超时后返回
            try:
                last_seq = int(qs.get("seq", ["0"])[0])
            except ValueError:
                last_seq = 0
            try:
                timeout = min(120, max(1, int(qs.get("timeout", ["60"])[0])))
            except ValueError:
                timeout = 60
            return self._json(self.arena.wait_change(last_seq, timeout))
        if path == "/api/pgn":
            return self._send(self.arena.loop.pgn(), "text/plain; charset=utf-8")
        if path == "/api/game":
            return self._json(self.arena.loop.game_export())
        if path.startswith("/api/agent/"):
            # 参赛提示词下载（附件名与真正的 red.md/black.md 严格区分）
            name = path.rsplit("/", 1)[-1]
            side = {"red.md": "r", "black.md": "b"}.get(name)
            if side is None:
                return self._json({"error": "bad file"}, 400)
            content = render_agent_prompt(side, self.arena.loop.base_url)
            fname = "red_agent.md" if side == "r" else "black_agent.md"
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % fname)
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
            side = data.get("side")
            if side is not None and side not in ("r", "b"):
                return self._json({"error": "bad side"}, 400)
            text = data.get("text")
            text = str(text) if text is not None else None
            return self._json(self.arena.move(text, force=bool(data.get("force")),
                                              side=side, from_=data.get("from"),
                                              to_=data.get("to")))
        if path == "/api/reset":
            self.arena.reset(swap=bool(data.get("swap")))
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
    ap.add_argument("--host", default="127.0.0.1", help="监听地址")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--new", action="store_true", help="忽略旧存档开新局")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    base_url = "http://%s:%d" % (args.host, args.port)
    arena = Arena(args.dir, new=args.new, base_url=base_url)
    Handler.arena = arena
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    url = base_url
    print("=" * 56)
    print("  象棋竞技场 对局服务器已启动")
    print("  观战/操作网页：%s" % url)
    print("  对局文件目录：%s" % args.dir)
    print("  agent 参赛：网页「参赛提示词」复制/下载后发给 AI，AI 经 HTTP API 参赛")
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
