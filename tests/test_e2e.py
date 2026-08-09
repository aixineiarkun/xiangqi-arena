"""T06 端到端联调测试。

覆盖验收清单：
- 脚本 AI 经 HTTP API 全自动对弈（多局，含红黑互换）
- 中途"崩溃"后从 state.json 恢复续局
- 非法走法重试、重试超限 → 暂停等待人工
- 长对局自然限着判和
- 真实 HTTP 服务器：一条命令启动 + 脚本 AI 经 API 下完整多局
- agent 协议：side 绑定、wrong_turn 拒绝、结构化 from/to 提交
"""

import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

from xiangqi.game import Game
from xiangqi.protocol import GameLoop
from xiangqi.notation import coord_str
from xiangqi.rules import Board


def B(*rows):
    return Board(list(reversed([list(r) for r in rows])))


def random_move(board, side, rng):
    """脚本 AI：随机选一步合法走法，返回坐标字符串。"""
    return coord_str(rng.choice(board.legal_moves(side)))


class TestScriptedAIsFullGame(unittest.TestCase):
    def test_two_games_with_color_swap(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td, retry_limit=5)
            for game_no in range(2):
                if game_no == 1:
                    loop.reset(swap=True)
                    # 新语义：颜色绑定在 side 参数，服务器不互换角色
                rng = random.Random(1000 + game_no)
                guard = 0
                while not loop.game.is_over() and not loop.paused and guard < 800:
                    ev = loop.submit_move(loop.game.turn, text=random_move(
                        loop.game.board, loop.game.turn, rng))
                    self.assertIn(ev["event"], ("ok", "over"))
                    guard += 1
                self.assertTrue(loop.game.is_over() or loop.paused)
                if loop.game.is_over():
                    self.assertIn(loop.game.result, ("r", "b", "draw"))
                    self.assertIsNotNone(loop.game.result_text())
                self.assertEqual(loop.state_dict()["status"],
                                 "over" if loop.game.is_over() else "paused")


class TestEmergencyScripts(unittest.TestCase):
    def test_crash_recovery_mid_game(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            rng = random.Random(5)
            for _ in range(3):
                ev = loop.submit_move(loop.game.turn, text=random_move(
                    loop.game.board, loop.game.turn, rng))
                self.assertIn(ev["event"], ("ok", "over"))
            saved_turn = loop.game.turn
            saved_board = loop.game.board

            # 模拟进程重启：从目录全新恢复
            loop2 = GameLoop.from_dir(td)
            self.assertEqual(loop2.game.board, saved_board)
            self.assertEqual(loop2.game.turn, saved_turn)

            # 恢复后续走一着
            ev = loop2.submit_move(loop2.game.turn, text=random_move(
                loop2.game.board, loop2.game.turn, rng))
            self.assertEqual(ev["event"], "ok")

    def test_pollution_text_retries_not_crash(self):
        # 垃圾文本 → 重试（不是崩溃；局面保持完好）
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            ev = loop.submit_move("r", text="!!! 乱写 123 abc ！！！@@@")
            self.assertEqual(ev["event"], "retry")
            self.assertEqual(loop.game.turn, "r")
            self.assertEqual(len(loop.game.history), 0)

    def test_retry_exhaustion_pauses(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td, retry_limit=2)
            for _ in range(3):
                ev = loop.submit_move("r", text="bogus move text")
                self.assertIsNotNone(ev)
            self.assertTrue(loop.paused)
            self.assertEqual(loop.state_dict()["status"], "paused")

    def test_sixty_move_rule_through_loop(self):
        # 双方仅王士的局面，时钟 119，走一着 → 120 → 自然限着判和
        g = Game(board=B(
            "...aak...",  # 9 黑王(9,5) 士(9,3)(9,4)
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            "...AKA...",  # 0 红王(0,4) 仕(0,3)(0,5)
        ), turn="r", halfmove_clock=119)
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td, game=g)
            ev = loop.submit_move("r", text="d1-e2")  # 红仕 (0,3)->(1,4)
            self.assertTrue(loop.game.is_over())
            self.assertEqual(loop.game.reason, "sixty_move_rule")
            self.assertEqual(loop.game.result, "draw")
            self.assertIsNotNone(ev)


# ---------------------------------------------------------------- HTTP 全栈

def http_get(port, path):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def http_post(port, path, data):
    req = urllib.request.Request(
        "http://127.0.0.1:%d%s" % (port, path),
        data=json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


class TestHTTPServerE2E(unittest.TestCase):
    PORT = 8321

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.proc = subprocess.Popen(
            [sys.executable, "server.py", "--dir", self.td.name, "--new",
             "--no-browser", "--port", str(self.PORT)],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.proc.terminate)
        # 等待就绪
        for _ in range(60):
            try:
                http_get(self.PORT, "/api/state")
                break
            except Exception:
                time.sleep(0.25)
        else:
            self.fail("服务器未在超时内就绪")

    def _drive_to_end(self, seed):
        # 走 trim 视图（agent 精简视图）+ 用结构化 board 数组还原局面算走法，
        # 端到端验证 agent 实际使用的通道。
        rng = random.Random(seed)
        guard = 0
        while guard < 1200:
            st = http_get(self.PORT, "/api/state?trim=1")
            if st["status"] != "playing":
                return st
            board = Board(st["board"])
            legal = board.legal_moves(st["turn"])
            move = coord_str(rng.choice(legal))
            ev = http_post(self.PORT, "/api/move", {"text": move})
            # 最后一手可能直接致胜（over），其余为 ok
            self.assertIn(ev["event"], ("ok", "over"))
            guard += 1
        self.fail("对局未在步数上限内结束")

    def test_full_game_and_rematch_over_http(self):
        st = self._drive_to_end(11)
        self.assertIn(st["status"], ("over", "paused"))
        if st["status"] == "over":
            self.assertIn(st["result"].split("：")[0], ("红方", "黑方", "和棋"))

        # 交换先后手再来一局
        http_post(self.PORT, "/api/reset", {"swap": True})
        st2 = self._drive_to_end(22)
        self.assertIn(st2["status"], ("over", "paused"))
        if st2["status"] == "over":
            self.assertIsNotNone(st2["result"])

    def test_index_served_and_has_core_elements(self):
        with urllib.request.urlopen("http://127.0.0.1:%d/" % self.PORT, timeout=5) as r:
            html = r.read().decode("utf-8")
        for token in ("象棋竞技场", "prompt-r", "prompt-b", "manual-input",
                      "result-banner", "history", "app.js", "capture-toast"):
            self.assertIn(token, html)

    def test_agent_prompt_endpoint(self):
        # 参赛提示词下载接口：内容为 HTTP API 协议（不再含任何文件读写指令）
        req = urllib.request.Request("http://127.0.0.1:%d/api/agent/red.md" % self.PORT)
        with urllib.request.urlopen(req, timeout=5) as r:
            body = r.read().decode("utf-8")
            disposition = r.headers.get("Content-Disposition", "")
        self.assertIn("红方", body)
        self.assertIn("/api/state", body)
        self.assertIn("/api/move", body)
        self.assertIn("trim=1", body)
        self.assertIn("自身", body)     # 必须用自身棋力参赛
        self.assertIn("脚本", body)     # 禁止写脚本/外部引擎
        self.assertIn("red_agent.md", disposition)
        self.assertNotIn("自行", body)
        self.assertNotIn(">>", body)
        req2 = urllib.request.Request("http://127.0.0.1:%d/api/agent/black.md" % self.PORT)
        with urllib.request.urlopen(req2, timeout=5) as r:
            body2 = r.read().decode("utf-8")
            disp2 = r.headers.get("Content-Disposition", "")
        self.assertIn("黑方", body2)
        self.assertIn("black_agent.md", disp2)

    def test_trim_state_view(self):
        # ?trim=1：agent 精简视图，含结构化 board，不含网页字段，且与全量视图一致
        st = http_get(self.PORT, "/api/state?trim=1")
        for k in ("status", "turn", "board", "board_ascii", "fen", "in_check",
                  "recent_history", "retry_counts", "pause_reason", "seq"):
            self.assertIn(k, st)
        for k in ("history", "logs", "agent_prompts"):
            self.assertNotIn(k, st)
        # 结构化棋盘与全量视图的二维数组是同一局面
        full = http_get(self.PORT, "/api/state")
        self.assertEqual(Board(st["board"]), Board(full["board"]))
        self.assertEqual(Board.from_ascii(st["board_ascii"]), Board(full["board"]))

    def test_notify_long_poll_wakes_on_move(self):
        # 长轮询：notify 请求挂起 → 对手/自己走子 → 立即返回 changed
        st = http_get(self.PORT, "/api/state?trim=1")
        seq0 = st["seq"]
        result = {}

        def waiter():
            result["resp"] = http_get(self.PORT,
                                      "/api/notify?seq=%d&timeout=15" % seq0)
        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.5)
        ev = http_post(self.PORT, "/api/move", {"side": "r", "text": "h3-e3"})
        self.assertEqual(ev["event"], "ok")
        t.join(timeout=5)
        self.assertFalse(t.is_alive())
        self.assertTrue(result["resp"]["changed"])
        self.assertFalse(result["resp"]["timed_out"])
        self.assertGreater(result["resp"]["seq"], seq0)

    def test_notify_timeout_returns_changed_false(self):
        # 长轮询：无变化时按 timeout 超时返回 changed=false + timed_out=true（可区分断连）
        st = http_get(self.PORT, "/api/state?trim=1")
        resp = http_get(self.PORT, "/api/notify?seq=%d&timeout=1" % st["seq"])
        self.assertFalse(resp["changed"])
        self.assertTrue(resp["timed_out"])
        self.assertEqual(resp["seq"], st["seq"])

    def test_pgn_endpoint(self):
        http_post(self.PORT, "/api/move", {"side": "r", "text": "h3-e3"})
        with urllib.request.urlopen("http://127.0.0.1:%d/api/pgn" % self.PORT,
                                    timeout=5) as r:
            pgn = r.read().decode("utf-8")
        self.assertIn('[Variant "Xiangqi"]', pgn)
        self.assertIn("h3-e3", pgn)
        self.assertIn("1.", pgn)

    def test_game_export(self):
        http_post(self.PORT, "/api/move", {"side": "r", "text": "h3-e3"})
        g = http_get(self.PORT, "/api/game")
        self.assertEqual(len(g["history"]), 1)
        self.assertIn("fen", g)
        self.assertIn("clock", g)

    def test_ascii_and_flip_params(self):
        http_post(self.PORT, "/api/move", {"side": "r", "text": "h3-e3"})
        st = http_get(self.PORT, "/api/state?trim=1&ascii=1")
        body = json.dumps(st, ensure_ascii=False)
        for ch in body:
            self.assertLess(ord(ch), 128)
        stf = http_get(self.PORT, "/api/state?trim=1&flip=1")
        self.assertNotEqual(stf["board_ascii"], st["board_ascii"])

    def test_retry_remaining_http(self):
        # 非法走法返回具体原因 + remaining 剩余次数（h1-f2 蹩马腿）
        ev = http_post(self.PORT, "/api/move", {"side": "r", "text": "h1-f2"})
        self.assertEqual(ev["event"], "retry")
        self.assertEqual(ev["attempt"], 1)
        self.assertEqual(ev["remaining"], 4)
        self.assertIn("蹩马腿", ev["reason"])

    def test_win_rate_and_captured_in_web_view(self):
        st = http_get(self.PORT, "/api/state")
        self.assertIn("win_rate", st)
        self.assertIn("captured", st)
        self.assertAlmostEqual(st["win_rate"]["r"] + st["win_rate"]["b"],
                               100.0, delta=0.2)
        trim = http_get(self.PORT, "/api/state?trim=1")
        self.assertNotIn("win_rate", trim)
        self.assertNotIn("captured", trim)

    def test_agent_move_with_side_and_structured(self):
        # agent 协议：带 side 提交、结构化 from/to、错误 side 被 wrong_turn 拒绝
        st = http_get(self.PORT, "/api/state")
        self.assertEqual(st["turn"], "r")
        # 黑方抢走 → wrong_turn（不消耗重试、局面不变）
        ev = http_post(self.PORT, "/api/move", {"side": "b", "text": "h10-g8"})
        self.assertEqual(ev["event"], "wrong_turn")
        self.assertEqual(ev["turn"], "r")
        # 红方结构化 from/to 走一步合法棋
        legal = Board(st["board"]).legal_moves("r")
        m = legal[0]
        f = "abcdefghi"[m[1]] + str(m[0] + 1)
        t = "abcdefghi"[m[3]] + str(m[2] + 1)
        ev = http_post(self.PORT, "/api/move", {"side": "r", "from": f, "to": t})
        self.assertEqual(ev["event"], "ok")
        self.assertIn("seq", ev)  # 响应带最新 seq，可直接发 notify
        st2 = http_get(self.PORT, "/api/state")
        self.assertEqual(st2["turn"], "b")

    def test_pause_resume_reset_api(self):
        r = http_post(self.PORT, "/api/pause", {})
        self.assertTrue(r["ok"])
        st = http_get(self.PORT, "/api/state")
        self.assertEqual(st["status"], "paused")
        # 暂停中提交走法应被拒绝
        ev = http_post(self.PORT, "/api/move", {"text": "h3-e3"})
        self.assertEqual(ev["event"], "paused")
        r = http_post(self.PORT, "/api/resume", {})
        self.assertTrue(r["ok"])
        st = http_get(self.PORT, "/api/state")
        self.assertEqual(st["status"], "playing")
        # 重新开始：历史清空，回到初始局面
        r = http_post(self.PORT, "/api/reset", {})
        self.assertTrue(r["ok"])
        st = http_get(self.PORT, "/api/state")
        self.assertEqual(len(st["history"]), 0)
        self.assertEqual(st["turn"], "r")
        self.assertEqual(st["status"], "playing")


if __name__ == "__main__":
    unittest.main()
