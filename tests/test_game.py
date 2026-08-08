"""T02 对局状态机测试：终局判定与状态持久化。

测试原则：只测外部行为——给定局面/着法序列 → 终局结果与原因；
保存/加载 → 状态一致、可无缝续局。

坐标约定同 test_rules：B() 第 n 行 = 0-index 行 (9-n)。
"""

import json
import os
import tempfile
import unittest

from xiangqi.game import (
    Game, InvalidMove, save_game, load_game,
    WIN_REASON, DRAW_REASON,
)
from xiangqi.rules import Board


def B(*rows):
    return Board(list(reversed([list(r) for r in rows])))


def make_game(grid_rows, turn="r", **kw):
    return Game(board=B(*grid_rows), turn=turn, **kw)


# 双车错：黑王(9,4)被红车(9,1)底线将军，红车(8,1)封死行8
DOUBLE_ROOK_MATE = (
    ".R.k.....",  # 9  <- 红车(9,1) 黑王(9,4)
    ".R.......",  # 8  <- 红车 (8,1)
    ".........",  # 7
    ".........",  # 6
    ".........",  # 5
    ".........",  # 4
    ".........",  # 3
    ".........",  # 2
    ".........",  # 1
    "...K.....",  # 0  <- 红王 (0,3)
)


class TestCheckmate(unittest.TestCase):
    def test_double_rook_mate(self):
        g = make_game(DOUBLE_ROOK_MATE, turn="b")
        self.assertTrue(g.in_check())
        self.assertEqual(g.legal_moves(), [])
        g.adjudicate()
        self.assertTrue(g.is_over())
        self.assertEqual(g.result, "r")
        self.assertEqual(g.reason, "checkmate")


class TestStalemate(unittest.TestCase):
    def test_stalemate_is_loss(self):
        # 困毙：黑王(9,4)无子可动且未被将军 → 按中国象棋规则判负
        g = make_game(
            (
                "....k....",  # 9  <- 黑王 (9,4)
                ".R.......",  # 8  <- 红车 (8,1) 封行8
                "..H...H..",  # 7  <- 红马(7,2) 红马(7,6) 封(9,3)/(9,5)
                ".........",  # 6
                ".........",  # 5
                ".........",  # 4
                ".........",  # 3
                ".........",  # 2
                ".........",  # 1
                "...K.....",  # 0  <- 红王 (0,3)
            ),
            turn="b",
        )
        self.assertFalse(g.in_check())
        self.assertEqual(g.legal_moves(), [])
        g.adjudicate()
        self.assertTrue(g.is_over())
        self.assertEqual(g.result, "r")
        self.assertEqual(g.reason, "stalemate")


class TestPerpetualCheck(unittest.TestCase):
    def test_perpetual_check_checker_loses(self):
        # 红车在 9/8 行间来回将军，黑王在(9,4)/(8,4)间避让，车始终不可被吃
        g = make_game(
            (
                "....k....",  # 9  <- 黑王 (9,4)
                ".R.......",  # 8  <- 红车 (8,1)
                ".........",  # 7
                ".........",  # 6
                ".........",  # 5
                ".........",  # 4
                ".........",  # 3
                ".........",  # 2
                ".........",  # 1
                "...K.....",  # 0  <- 红王 (0,3)
            ),
            turn="r",
        )
        seq = [
            (8, 1, 9, 1),  # 1 红车到9行将军
            (9, 4, 8, 4),  # 2 黑王避到8行
            (9, 1, 8, 1),  # 3 红车到8行将军
            (8, 4, 9, 4),  # 4 黑王回9行 → 回到初始局面（重复2）
            (8, 1, 9, 1),  # 5 红车将军
            (9, 4, 8, 4),  # 6
            (9, 1, 8, 1),  # 7
            (8, 4, 9, 4),  # 8 初始局面第3次重复 → 红方长将判负
        ]
        for m in seq:
            g.apply(m)
        self.assertTrue(g.is_over())
        self.assertEqual(g.result, "b")  # 红方长将 → 黑方胜
        self.assertEqual(g.reason, "perpetual_check")


class TestThreefoldRepetition(unittest.TestCase):
    def test_non_check_repetition_draws(self):
        # 两车对晃，无吃子无兵动，无将军 → 三次重复判和
        g = make_game(
            (
                ".....k...",  # 9  <- 黑王 (9,5)
                ".........",  # 8
                ".........",  # 7
                ".........",  # 6
                ".........",  # 5
                ".........",  # 4
                ".........",  # 3
                ".........",  # 2
                "R.......r",  # 1  <- 红车(1,0) 黑车(1,8)
                "....K....",  # 0  <- 红王 (0,4)
            ),
            turn="r",
        )
        seq = [
            (1, 0, 1, 1),
            (1, 8, 1, 7),
            (1, 1, 1, 0),
            (1, 7, 1, 8),
            (1, 0, 1, 1),
            (1, 8, 1, 7),
            (1, 1, 1, 0),
            (1, 7, 1, 8),
        ]
        for m in seq:
            g.apply(m)
        self.assertTrue(g.is_over())
        self.assertEqual(g.result, "draw")
        self.assertEqual(g.reason, "threefold_repetition")


# 双方仅王+士的局面（无进攻子力），供自然限着/无子可胜复用
KINGS_AND_GUARDS = (
    "...aak...",  # 9  <- 黑王(9,5) 黑士(9,3)(9,4)
    ".........",  # 8
    ".........",  # 7
    ".........",  # 6
    ".........",  # 5
    ".........",  # 4
    ".........",  # 3
    ".........",  # 2
    ".........",  # 1
    "...AKA...",  # 0  <- 红王(0,4) 红仕(0,3)(0,5)
)


class TestSixtyMoveRule(unittest.TestCase):
    def test_natural_limit_draws(self):
        # 红士走一步使时钟到 120（无吃子无兵动）→ 自然限着判和
        g = make_game(KINGS_AND_GUARDS, turn="r", halfmove_clock=119)
        g.apply((0, 3, 1, 4))  # 红仕进一
        self.assertTrue(g.is_over())
        self.assertEqual(g.result, "draw")
        self.assertEqual(g.reason, "sixty_move_rule")


class TestInsufficientMaterial(unittest.TestCase):
    def test_only_kings_and_guards_draws(self):
        g = make_game(KINGS_AND_GUARDS, turn="r")
        g.apply((0, 3, 1, 4))
        self.assertTrue(g.is_over())
        self.assertEqual(g.result, "draw")
        self.assertEqual(g.reason, "insufficient_material")


class TestInvalidMove(unittest.TestCase):
    def _g(self):
        # 红王(0,4)正被黑车(0,7)底线将军；红车(1,0)
        return make_game(
            (
                ".........",  # 9
                ".........",  # 8
                ".........",  # 7
                ".........",  # 6
                ".........",  # 5
                ".........",  # 4
                ".........",  # 3
                ".........",  # 2
                "R........",  # 1  <- 红车 (1,0)
                "....K...r",  # 0  <- 红王(0,4) 黑车(0,7)
            ),
            turn="r",
        )

    def test_move_leaving_king_in_check_raises(self):
        g = self._g()
        with self.assertRaises(InvalidMove):
            g.apply((0, 4, 0, 5))  # 王横移仍被将军

    def test_moving_enemy_piece_raises(self):
        g = self._g()
        with self.assertRaises(InvalidMove):
            g.apply((0, 7, 0, 6))  # 黑车，红方不能动

    def test_empty_square_raises(self):
        g = self._g()
        with self.assertRaises(InvalidMove):
            g.apply((5, 5, 5, 6))

    def test_move_after_game_over_raises(self):
        g = make_game(DOUBLE_ROOK_MATE, turn="b")
        g.adjudicate()
        self.assertTrue(g.is_over())
        with self.assertRaises(InvalidMove):
            g.apply((9, 4, 9, 3))


class TestApplyMetadata(unittest.TestCase):
    def test_history_and_check_flag(self):
        g = make_game(
            (
                ".....k...",  # 9  <- 黑王 (9,5)
                ".........",  # 8
                ".........",  # 7
                ".........",  # 6
                ".........",  # 5
                ".........",  # 4
                ".........",  # 3
                ".........",  # 2
                "R.......r",  # 1  <- 红车(1,0) 黑车(1,8)
                "....K....",  # 0  <- 红王 (0,4)
            ),
            turn="r",
        )
        g.apply((1, 0, 1, 1))
        self.assertEqual(len(g.history), 1)
        h = g.history[0]
        self.assertEqual(h["side"], "r")
        self.assertEqual(h["from"], [1, 0])
        self.assertEqual(h["to"], [1, 1])
        self.assertEqual(h["piece"], "R")
        self.assertFalse(h["captured"])
        self.assertFalse(h["check"])


class TestPersistence(unittest.TestCase):
    def _mid_game(self):
        g = make_game(
            (
                ".....k...",  # 9  <- 黑王 (9,5)
                ".........",  # 8
                ".........",  # 7
                ".........",  # 6
                ".........",  # 5
                ".........",  # 4
                ".........",  # 3
                ".........",  # 2
                "R.......r",  # 1  <- 红车(1,0) 黑车(1,8)
                "....K....",  # 0  <- 红王 (0,4)
            ),
            turn="r",
        )
        g.apply((1, 0, 1, 1))
        g.apply((1, 8, 1, 7))
        g.apply((1, 1, 1, 0))
        return g

    def test_dict_roundtrip(self):
        g = self._mid_game()
        g2 = Game.from_dict(g.to_dict())
        self.assertEqual(g.board, g2.board)
        self.assertEqual(g.turn, g2.turn)
        self.assertEqual(g.history, g2.history)
        self.assertEqual(g.halfmove_clock, g2.halfmove_clock)
        self.assertEqual(g.position_keys, g2.position_keys)
        self.assertEqual(g.status, g2.status)
        self.assertEqual(g.result, g2.result)
        self.assertEqual(g.reason, g2.reason)

    def test_save_load_and_resume(self):
        g = self._mid_game()
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "state.json")
            save_game(g, path)
            self.assertTrue(os.path.exists(path))
            g2 = load_game(path)
        self.assertEqual(g2.board, g.board)
        m = (1, 7, 1, 8)  # 黑车回原位
        g.apply(m)
        g2.apply(m)
        self.assertEqual(g.to_dict(), g2.to_dict())

    def test_save_atomic_creates_clean_file(self):
        g = self._mid_game()
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "state.json")
            save_game(g, path)
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        self.assertEqual(data["turn"], "b")
        self.assertEqual(data["status"], "playing")


class TestResultText(unittest.TestCase):
    def test_result_text(self):
        g = make_game(DOUBLE_ROOK_MATE, turn="b")
        g.adjudicate()
        text = g.result_text()
        self.assertIn("红方胜", text)
        self.assertIn(WIN_REASON["checkmate"], text)

        g2 = make_game(KINGS_AND_GUARDS, turn="r")
        g2.adjudicate()
        text2 = g2.result_text()
        self.assertIn("和棋", text2)
        self.assertIn(DRAW_REASON["insufficient_material"], text2)


if __name__ == "__main__":
    unittest.main()
