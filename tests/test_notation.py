"""T03 记谱模块测试：中文记谱/坐标双向转换与解析。"""

import unittest

from xiangqi.game import Game
from xiangqi.notation import (
    format_zh, parse_move, coord_str,
)
from xiangqi.rules import Board


def B(*rows):
    return Board(list(reversed([list(r) for r in rows])))


class TestFormatZh(unittest.TestCase):
    def test_red_cannon_flat(self):
        b = Board()
        # 红炮二平五：炮在 red file 2（col7），平到 file 5（col4）
        move = (2, 7, 2, 4)
        self.assertEqual(format_zh("C", move, "r"), "炮二平五")
        self.assertEqual(coord_str(move), "h3-e3")

    def test_red_rook_advance(self):
        b = Board()
        # 车一进一：red file 1（col8）车向前一格
        move = (0, 8, 1, 8)
        self.assertEqual(format_zh("R", move, "r"), "车一进一")

    def test_black_horse_advance(self):
        # 马8进7：黑马 col7（file 8）进到 file 7（col6）
        move = (9, 7, 7, 6)
        self.assertEqual(format_zh("h", move, "b"), "马8进7")

    def test_diagonal_uses_column(self):
        # 红相三进五：相从 file 3（col6）进到 file 5（col4）→ 目标列
        move = (2, 6, 4, 4)
        self.assertEqual(format_zh("E", move, "r"), "相三进五")


class TestParseCoordinate(unittest.TestCase):
    def _game(self):
        return Game()

    def test_basic(self):
        g = self._game()
        move, reason, code = parse_move(g.board, "r", "a1-a2")
        self.assertIsNone(reason, reason)
        self.assertEqual(move, (0, 0, 1, 0))

    def test_no_separator_and_uppercase(self):
        g = self._game()
        move, _, _ = parse_move(g.board, "r", "A1A2")
        self.assertEqual(move, (0, 0, 1, 0))

    def test_with_prefix_text(self):
        g = self._game()
        move, _, _ = parse_move(g.board, "r", "我的走法：h3-e3，请确认")
        self.assertEqual(move, (2, 7, 2, 4))  # 炮二平五

    def test_illegal_coordinate_rejected(self):
        g = self._game()
        move, reason, code = parse_move(g.board, "r", "a1-a1")
        self.assertIsNone(move)
        self.assertIn("己方棋子", reason)  # 具体原因（起点=终点，目标格是己方棋子）
        self.assertEqual(code, "TARGET_OWN_PIECE")

    def test_first_legal_wins_over_earlier_illegal(self):
        # S1 回归：重试消息里残留的非法坐标不应遮蔽后续合法走法
        g = self._game()
        move, reason, code = parse_move(g.board, "r", "e1-e4 然后我走 h3-e3")
        self.assertIsNone(reason, reason)
        self.assertEqual(move, (2, 7, 2, 4))  # 炮二平五


class TestParseZh(unittest.TestCase):
    def test_red_cannon(self):
        g = Game()
        move, reason, code = parse_move(g.board, "r", "炮二平五")
        self.assertIsNone(reason, reason)
        self.assertEqual(move, (2, 7, 2, 4))

    def test_black_horse(self):
        g = Game()
        move, reason, code = parse_move(g.board, "b", "马8进7")
        self.assertIsNone(reason, reason)
        self.assertEqual(move, (9, 7, 7, 6))

    def test_red_rook_advance(self):
        g = Game()
        move, _, _ = parse_move(g.board, "r", "车一进一")
        self.assertEqual(move, (0, 8, 1, 8))

    def test_illegal_zh_rejected(self):
        g = Game()
        move, reason, code = parse_move(g.board, "r", "车一进五")  # 车一进五走不到（被挡）
        self.assertIsNone(move)
        self.assertIn("挡住", reason)  # 具体原因（车被棋子挡住）
        self.assertEqual(code, "ROOK_BLOCKED")

    def test_unparseable(self):
        g = Game()
        move, reason, code = parse_move(g.board, "r", "随便说说")
        self.assertIsNone(move)
        self.assertIn("无法", reason)
        self.assertEqual(code, "BAD_FORMAT")


class TestRoundtrip(unittest.TestCase):
    def test_format_then_parse(self):
        g = Game()
        for _ in range(4):
            legal = g.legal_moves()
            move = legal[0]
            side = g.turn
            piece = g.board.grid[move[0]][move[1]]
            zh = format_zh(piece, move, side)
            # 用记谱在"当前局面"下解析应得同一着法
            parsed, reason, code = parse_move(g.board, side, zh)
            self.assertIsNone(reason, "%s -> %s" % (zh, reason))
            self.assertEqual(parsed, move)
            g.apply(move)


if __name__ == "__main__":
    unittest.main()
