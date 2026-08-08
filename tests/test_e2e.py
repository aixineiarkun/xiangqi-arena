"""T06 端到端联调测试。

覆盖验收清单：
- 脚本 AI 经 md 文件全自动对弈（多局，含红黑互换）
- 中途"崩溃"后从 state.json 恢复续局
- md 文件污染内容被忽略不崩
- 重试超限 → 暂停等待人工
- 长对局自然限着判和
- 真实 HTTP 服务器：一条命令启动 + 脚本 AI 经 API 下完整多局
"""

import json
import os
import random
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

from xiangqi.game import Game
from xiangqi.protocol import GameLoop
from xiangqi.notation import coord_str
from xiangqi.rules import Board


def B(*rows):
    return Board(list(reversed([list(r) for r in rows])))


def append_text(loop, text):
    with open(loop._path(loop.game.turn), "a", encoding="utf-8") as f:
        f.write("\n" + text + "\n")


def scripted_move(loop, rng):
    return coord_str(rng.choice(loop.game.legal_moves()))


class TestScriptedAIsFullGame(unittest.TestCase):
    def test_two_games_with_color_swap(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td, retry_limit=5)
            for game_no in range(2):
                if game_no == 1:
                    loop.reset(swap=True)
                    # 新语义：文件始终颜色绑定，服务器不再互换角色
                    self.assertEqual(loop.file_map["r"], "red.md")
                rng = random.Random(1000 + game_no)
                guard = 0
                while not loop.game.is_over() and not loop.paused and guard < 800:
                    append_text(loop, scripted_move(loop, rng))
                    loop.process(loop.game.turn)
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
            loop.write_prompt("r")
            rng = random.Random(5)
            for _ in range(3):
                append_text(loop, scripted_move(loop, rng))
                loop.process(loop.game.turn)
            saved_turn = loop.game.turn
            saved_board = loop.game.board

            # 模拟进程重启：从目录全新恢复
            loop2 = GameLoop.from_dir(td)
            self.assertEqual(loop2.game.board, saved_board)
            self.assertEqual(loop2.game.turn, saved_turn)

            # 恢复后续走一着
            append_text(loop2, scripted_move(loop2, rng))
            ev = loop2.process(loop2.game.turn)
            self.assertEqual(ev["event"], "ok")

    def test_file_pollution_ignored_not_crash(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            append_text(loop, "!!! 乱写 123 abc ！！！@@@")
            ev = loop.process(loop.game.turn)
            # 不可解析 → 重试（不是崩溃；局面保持完好）
            self.assertEqual(ev["event"], "retry")
            self.assertEqual(loop.game.turn, "r")
            self.assertEqual(len(loop.game.history), 0)

    def test_retry_exhaustion_pauses(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td, retry_limit=2, poll_interval=0.01)
            loop.run(max_steps=1)  # 写初始提示词
            for _ in range(3):
                append_text(loop, "bogus move text")
                loop.run(max_steps=5)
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
            loop.write_prompt("r")
            append_text(loop, "d1-e2")  # 红仕 (0,3)->(1,4)
            ev = loop.process(loop.game.turn)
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
        rng = random.Random(seed)
        guard = 0
        while guard < 1200:
            st = http_get(self.PORT, "/api/state")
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
        # 参赛提示词下载接口：内容含角色与正确路径；附件名与真正的 red.md 区分
        req = urllib.request.Request("http://127.0.0.1:%d/api/agent/red.md" % self.PORT)
        with urllib.request.urlopen(req, timeout=5) as r:
            body = r.read().decode("utf-8")
            disposition = r.headers.get("Content-Disposition", "")
        self.assertIn("红方", body)
        self.assertIn("red_agent.md", disposition)
        self.assertNotIn("自行", body)
        req2 = urllib.request.Request("http://127.0.0.1:%d/api/agent/black.md" % self.PORT)
        with urllib.request.urlopen(req2, timeout=5) as r:
            body2 = r.read().decode("utf-8")
            disp2 = r.headers.get("Content-Disposition", "")
        self.assertIn("黑方", body2)
        self.assertIn("black_agent.md", disp2)


    def test_pause_resume_restart_api(self):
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
        r = http_post(self.PORT, "/api/restart", {})
        self.assertTrue(r["ok"])
        st = http_get(self.PORT, "/api/state")
        self.assertEqual(len(st["history"]), 0)
        self.assertEqual(st["turn"], "r")
        self.assertEqual(st["status"], "playing")


if __name__ == "__main__":
    unittest.main()
