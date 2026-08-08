"""T03 对局循环测试：文件协议 + 全自动轮转。"""

import os
import random
import tempfile
import io
import unittest

from xiangqi.protocol import GameLoop, render_prompt
from xiangqi.notation import coord_str


def append_move(loop, move):
    with open(loop._path(loop.game.turn), "a", encoding="utf-8") as f:
        f.write("\n" + move + "\n")


def dumb_move(loop, rng):
    legal = loop.game.legal_moves()
    return coord_str(rng.choice(legal))


class TestPrompt(unittest.TestCase):
    def test_prompt_contains_board_and_rules(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            content = loop.write_prompt("r")
            self.assertIn("执红方", content)
            self.assertIn("a b c d e f g h i", content)
            self.assertIn("c2-c6", content)
            self.assertIn("炮二平五", content)
            self.assertTrue(os.path.exists(loop._path("r")))


class TestSubmit(unittest.TestCase):
    def _loop(self, **kw):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name, **kw)
        loop.write_prompt("r")
        return loop

    def test_ok_rotates_to_other_side(self):
        loop = self._loop()
        first = coord_str(loop.game.legal_moves()[0])
        ev = loop.submit_move("r", first)
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(loop.game.turn, "b")
        self.assertTrue(os.path.exists(loop._path("b")))
        self.assertIn("执黑方", io.open(loop._path("b"), encoding="utf-8").read())
        self.assertTrue(os.path.exists(os.path.join(loop.game_dir, "state.json")))

    def test_illegal_move_retry_appends(self):
        loop = self._loop()
        ev = loop.submit_move("r", "e1-e4")  # 王不能出宫
        self.assertEqual(ev["event"], "retry")
        self.assertEqual(loop.retry_counts["r"], 1)
        self.assertEqual(loop.game.turn, "r")  # 局面未变
        content = io.open(loop._path("r"), encoding="utf-8").read()
        self.assertIn("不合法", content)
        self.assertIn("重试", content)

    def test_retry_limit_pauses(self):
        loop = self._loop(retry_limit=2)
        for _ in range(3):
            ev = loop.submit_move("r", "完全无法解析")
            self.assertIsNotNone(ev)
        self.assertTrue(loop.paused)
        self.assertEqual(loop.state_dict()["status"], "paused")

    def test_non_current_side_ignored(self):
        loop = self._loop()
        ev = loop.submit_move("b", "e1-e4")
        self.assertEqual(ev["event"], "ignored")
        self.assertEqual(loop.game.turn, "r")
        self.assertEqual(len(loop.game.history), 0)

    def test_move_after_over_rejected(self):
        loop = self._loop()
        # 直接用终局判定：构造无子可走的棋局
        from xiangqi.game import Game
        from xiangqi.rules import Board
        from xiangqi.protocol import GameLoop as GL
        # 简化：让对局先走到终局再提交
        loop2 = self._loop()
        rng = random.Random(1)
        guard = 0
        while not loop2.game.is_over() and guard < 600:
            append_move(loop2, dumb_move(loop2, rng))
            loop2.process(loop2.game.turn)
            guard += 1
        self.assertTrue(loop2.game.is_over() or loop2.paused)
        ev = loop2.submit_move(loop2.game.turn, "e1-e4")
        self.assertIn(ev["event"], ("over", "paused"))


class TestProcess(unittest.TestCase):
    def _loop(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        loop.write_prompt("r")
        return loop

    def test_process_ignores_other_file_content(self):
        loop = self._loop()
        with open(loop._path("b"), "a", encoding="utf-8") as f:
            f.write("\n垃圾输入\n")
        ev = loop.process("r")
        self.assertIsNone(ev)  # 只记录忽略，不消费当前方
        self.assertEqual(loop.game.turn, "r")

    def test_full_game_via_files(self):
        loop = self._loop()
        rng = random.Random(42)
        guard = 0
        while not loop.game.is_over() and not loop.paused and guard < 800:
            append_move(loop, dumb_move(loop, rng))
            ev = loop.process(loop.game.turn)
            guard += 1
        self.assertTrue(loop.game.is_over() or loop.paused)
        self.assertTrue(len(loop.game.history) > 0)
        # 终局时状态与日志完备
        st = loop.state_dict()
        self.assertIn(st["status"], ("over", "paused"))
        if loop.game.is_over():
            self.assertIsNotNone(st["result"])
        self.assertTrue(st["logs"])


class TestPersistence(unittest.TestCase):
    def test_save_load_resume(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            first = coord_str(loop.game.legal_moves()[0])
            loop.submit_move("r", first)
            loop.submit_move("b", coord_str(loop.game.legal_moves()[0]))

            loop2 = GameLoop.from_dir(td)
            self.assertEqual(loop2.game.turn, loop.game.turn)
            self.assertEqual(loop2.game.board, loop.game.board)
            self.assertEqual(loop2.game.history, loop.game.history)

            nxt = coord_str(loop2.game.legal_moves()[0])
            ev = loop2.submit_move(loop2.game.turn, nxt)
            self.assertEqual(ev["event"], "ok")

    def test_from_dir_no_state_new_game(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop.from_dir(td)
            self.assertEqual(loop.game.turn, "r")
            self.assertEqual(len(loop.game.history), 0)


class TestReset(unittest.TestCase):
    def test_reset_swap_exchanges_files(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            loop.reset(swap=True)
            self.assertEqual(loop.file_map["r"], "black.md")
            self.assertEqual(loop.file_map["b"], "red.md")
            # 红方提示词现在写在 black.md
            self.assertIn("执红方", io.open(loop._path("r"), encoding="utf-8").read())
            self.assertEqual(loop.game.turn, "r")
            self.assertEqual(len(loop.game.history), 0)

    def test_reset_same_sides(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            loop.reset(swap=False)
            self.assertEqual(loop.file_map["r"], "red.md")
            self.assertEqual(len(loop.game.history), 0)


if __name__ == "__main__":
    unittest.main()
