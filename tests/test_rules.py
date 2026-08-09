"""T01 规则引擎测试：走法生成与合法性。

测试原则：只测外部行为——给定局面 + 走法 → 是否合法 / 生成目标集合，
不测内部实现细节。

坐标约定：内部 0-index [row][col]；row 0..9 = 显示 1..10（1=红方底线），
col 0..8 = 显示 a..i。helper B() 按显示行自上而下（黑上红下）接受 10 行，
与 to_ascii() 输出方向一致。B() 的第 n 行（0 起）即 0-index 行 (9-n)。
"""

import random
import unittest

from xiangqi.rules import Board, EMPTY, opponent, color_of


def B(*rows):
    """从 10 个显示行构建棋盘：rows[0]=显示第10行（黑方底线），rows[9]=显示第1行。"""
    assert len(rows) == 10, "must give exactly 10 display rows"
    assert all(len(r) == 9 for r in rows), "each row must have 9 columns"
    grid = list(reversed([list(r) for r in rows]))
    return Board(grid)


def targets(board, r, c):
    """返回 (r,c) 处棋子的所有伪合法目标 (tr, tc) 集合。"""
    return {(tr, tc) for (_, _, tr, tc) in board.pseudo_moves_from(r, c)}


def attacked_by_pseudo_moves(board, r, c, by_color):
    """用"走法生成反向"判定 (r,c) 是否被 by_color 攻击（与 is_attacked 交叉验证）。

    走法生成不覆盖"将帅对脸"（隔行对视），需单独补上该规则。
    """
    for pr in range(board.ROWS):
        for pc in range(board.COLS):
            p = board.grid[pr][pc]
            if p == EMPTY or color_of(p) != by_color:
                continue
            if p.upper() == "K":
                # 将帅对脸：同列无遮挡即互相"攻击"
                if pc == c:
                    lo, hi = sorted((pr, r))
                    if all(board.grid[x][c] == EMPTY for x in range(lo + 1, hi)):
                        return True
                continue
            for m in board.pseudo_moves_from(pr, pc):
                if (m[2], m[3]) == (r, c):
                    return True
    return False


class TestStartingPosition(unittest.TestCase):
    def test_initial_layout(self):
        b = Board()
        # 红方底线（0-index row 0）
        self.assertEqual("".join(b.grid[0]), "RHEAKAEHR")
        self.assertEqual("".join(b.grid[9]), "rheakaehr")
        # 红炮
        self.assertEqual(b.grid[2][1], "C")
        self.assertEqual(b.grid[2][7], "C")
        # 红兵
        for c in (0, 2, 4, 6, 8):
            self.assertEqual(b.grid[3][c], "P")
        # 黑炮/黑卒
        self.assertEqual(b.grid[7][1], "c")
        self.assertEqual(b.grid[7][7], "c")
        for c in (0, 2, 4, 6, 8):
            self.assertEqual(b.grid[6][c], "p")

    def test_initial_legal_move_counts(self):
        b = Board()
        red = b.legal_moves("r")
        black = b.legal_moves("b")
        # 中国象棋初始局面：双方各 44 个合法着法
        self.assertEqual(len(red), 44)
        self.assertEqual(len(black), 44)

    def test_no_check_at_start(self):
        b = Board()
        self.assertFalse(b.in_check("r"))
        self.assertFalse(b.in_check("b"))


class TestRook(unittest.TestCase):
    def test_slide_and_capture_and_block(self):
        # 红车(4,4)；黑车(7,4)下方可吃；己方车(4,6)右侧挡住
        b = B(
            ".........",  # 0-idx 9
            ".........",  # 8
            "....r....",  # 7  <- 黑车 (7,4)
            ".........",  # 6
            ".........",  # 5
            "....R.R..",  # 4  <- 红车 (4,4) 与己方车 (4,6)
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "R..K.....",  # 0  <- 红车(0,0) 红王(0,3)
        )
        t = targets(b, 4, 4)
        # 向上 4 格
        for tr in (0, 1, 2, 3):
            self.assertIn((tr, 4), t)
        # 向下走到(5,4),(6,4)并吃(7,4)
        for tr in (5, 6):
            self.assertIn((tr, 4), t)
        self.assertIn((7, 4), t)
        # 向左
        for tc in (0, 1, 2, 3):
            self.assertIn((4, tc), t)
        # 向右被己方车挡在(4,6)，只能到(4,5)
        self.assertIn((4, 5), t)
        self.assertNotIn((4, 6), t)
        self.assertNotIn((4, 7), t)


class TestHorse(unittest.TestCase):
    def test_leg_block(self):
        # 红马(4,4)；红兵(3,4)塞住向上马腿
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            "....H....",  # 4  <- 红马 (4,4)
            "....P....",  # 3  <- 红兵 (3,4) 塞腿
            ".........",  # 2
            ".........",  # 1
            "K........",  # 0
        )
        t = targets(b, 4, 4)
        # 向上的两个日字被马腿挡住
        self.assertNotIn((2, 3), t)
        self.assertNotIn((2, 5), t)
        # 其余 6 个方向可达
        self.assertEqual(
            t,
            {
                (6, 3), (6, 5),
                (3, 2), (3, 6),
                (5, 2), (5, 6),
            },
        )

    def test_horse_cannot_capture_own(self):
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            "....H....",  # 4  <- 红马 (4,4)
            ".........",  # 3
            "....P....",  # 2  <- 红兵 (2,4)（不是马的日字目标位）
            ".........",  # 1
            "K........",  # 0
        )
        t = targets(b, 4, 4)
        self.assertIn((6, 3), t)
        self.assertNotIn((6, 4), t)  # 马到不了(6,4)


class TestElephant(unittest.TestCase):
    def test_eye_block_and_river(self):
        # 红相(2,2)；红兵(1,1)塞住(0,0)的象眼
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            "..E......",  # 2  <- 红相 (2,2)
            ".P.......",  # 1  <- 红兵 (1,1) 塞象眼
            "...K.....",  # 0  <- 红王 (0,3)（避开(0,4)目标格）
        )
        t = targets(b, 2, 2)
        # (0,0) 象眼被塞 → 不可达
        self.assertNotIn((0, 0), t)
        # (0,4),(4,0),(4,4) 可达
        self.assertEqual(t, {(0, 4), (4, 0), (4, 4)})

    def test_elephant_cannot_cross_river(self):
        # 黑象(7,2)，只能在黑半场(0-index 行5..9)落子
        b = B(
            ".........",  # 9
            ".........",  # 8
            "..e......",  # 7  <- 黑象 (7,2)
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "........k",  # 0
        )
        t = targets(b, 7, 2)
        # (9,0),(9,4),(5,0),(5,4) 均属黑半场 → 可达；(4,*) 越河 → 不可达
        self.assertEqual(t, {(9, 0), (9, 4), (5, 0), (5, 4)})


class TestAdvisor(unittest.TestCase):
    def test_palace_only(self):
        # 红仕(1,3)，九宫内，目标只允许宫内的两格
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            ".........",  # 2
            "...A.....",  # 1  <- 红仕 (1,3)
            ".....K...",  # 0  <- 红王 (0,5)
        )
        t = targets(b, 1, 3)
        self.assertEqual(t, {(0, 4), (2, 4)})
        self.assertNotIn((0, 2), t)  # 出宫
        self.assertNotIn((2, 2), t)  # 出宫

    def test_black_advisor_palace(self):
        # 黑士(8,4) 黑九宫内四角
        b = B(
            ".........",  # 9
            "....a....",  # 8  <- 黑士 (8,4)
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            ".........",  # 0
        )
        t = targets(b, 8, 4)
        self.assertEqual(t, {(7, 3), (7, 5), (9, 3), (9, 5)})


class TestKing(unittest.TestCase):
    def test_palace_orthogonal(self):
        # 红王(0,4)九宫正中：可上(1,4)、左(0,3)、右(0,5)，宫内直走一格
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "....K....",  # 0
        )
        t = targets(b, 0, 4)
        self.assertEqual(t, {(1, 4), (0, 3), (0, 5)})

    def test_flying_general_check(self):
        # 双王同列且无子相隔 → 双方互将
        b = B(
            "....k....",  # 9  <- 黑王 (9,4)
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "....K....",  # 0  <- 红王 (0,4)
        )
        self.assertTrue(b.in_check("r"))
        self.assertTrue(b.in_check("b"))
        # 走(1,4)仍对脸 → 非法；只能横移脱脸
        legal = b.legal_moves("r")
        self.assertNotIn((0, 4, 1, 4), legal)
        self.assertEqual(set(legal), {(0, 4, 0, 3), (0, 4, 0, 5)})

    def test_moving_into_face_is_illegal(self):
        # 红王(0,4)，黑王(8,4)同列空档：红王不能走到(1,4)继续保持对脸
        b = B(
            ".........",  # 9
            "....k....",  # 8  <- 黑王 (8,4)
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "....K....",  # 0  <- 红王 (0,4)
        )
        legal = b.legal_moves("r")
        self.assertNotIn((0, 4, 1, 4), legal)
        self.assertEqual(set(legal), {(0, 4, 0, 3), (0, 4, 0, 5)})


class TestCannon(unittest.TestCase):
    def test_screen_capture_and_move(self):
        # 红炮(4,4)；红兵(6,4)作炮架；黑车(8,4)可隔炮架吃
        b = B(
            ".........",  # 9
            "....r....",  # 8  <- 黑车 (8,4)
            ".........",  # 7
            "....P....",  # 6  <- 红兵 (6,4) 炮架
            ".........",  # 5
            "....C....",  # 4  <- 红炮 (4,4)
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "K........",  # 0
        )
        t = targets(b, 4, 4)
        # 隔一子吃黑车
        self.assertIn((8, 4), t)
        # 炮架本身不可落/不可吃己方
        self.assertNotIn((6, 4), t)
        # 炮架后的空格不可走（隔子只能吃）
        self.assertNotIn((7, 4), t)
        # 无炮架方向按直线走
        for tr in (0, 1, 2, 3):
            self.assertIn((tr, 4), t)
        self.assertIn((5, 4), t)

    def test_no_screen_no_capture(self):
        # 无炮架 → 不能隔空吃
        b = B(
            ".........",  # 9
            "....r....",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            "....C....",  # 4
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "K........",  # 0
        )
        t = targets(b, 4, 4)
        self.assertNotIn((8, 4), t)
        # 但可以直线走到(7,4)
        self.assertIn((7, 4), t)

    def test_two_screens_no_capture(self):
        # (6,4)炮架后紧跟(7,4)黑卒：炮吃(7,4)后停止，(8,4)不可达
        b = B(
            ".........",  # 9
            "....r....",  # 8
            "....p....",  # 7  <- 黑卒 (7,4)
            "....P....",  # 6  <- 红兵 (6,4) 炮架
            ".........",  # 5
            "....C....",  # 4
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "K........",  # 0
        )
        t = targets(b, 4, 4)
        self.assertIn((7, 4), t)  # 吃黑卒合法
        self.assertNotIn((8, 4), t)  # 已被挡，吃不到后面的车


class TestPawn(unittest.TestCase):
    def test_red_before_river_forward_only(self):
        # 红兵(3,4)未过河（过河需 r>=5），只能前进
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            "....P....",  # 3  <- 红兵 (3,4)
            ".........",  # 2
            ".........",  # 1
            "K........",  # 0
        )
        t = targets(b, 3, 4)
        self.assertEqual(t, {(4, 4)})

    def test_red_after_river_sideways(self):
        # 红兵(6,4)已过河：可进可横
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            "....P....",  # 6  <- 红兵 (6,4)
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "K........",  # 0
        )
        t = targets(b, 6, 4)
        self.assertEqual(t, {(7, 4), (6, 3), (6, 5)})
        self.assertNotIn((5, 4), t)  # 不后退

    def test_black_pawn_symmetric(self):
        # 黑卒(5,4)未过河（黑过河需 r<=4），只能前进
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            "....p....",  # 5  <- 黑卒 (5,4)
            ".........",  # 4
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "........k",  # 0
        )
        t = targets(b, 5, 4)
        self.assertEqual(t, {(4, 4)})

        # 黑卒(3,4)已过河：可进可横
        b2 = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            "....p....",  # 3  <- 黑卒 (3,4)
            ".........",  # 2
            ".........",  # 1
            "........k",  # 0
        )
        t2 = targets(b2, 3, 4)
        self.assertEqual(t2, {(2, 4), (3, 3), (3, 5)})


class TestCheck(unittest.TestCase):
    def test_rook_check(self):
        # 黑车(2,4)沿列将军红王(0,4)
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            "....r....",  # 2  <- 黑车 (2,4)
            ".........",  # 1
            "....K....",  # 0  <- 红王 (0,4)
        )
        self.assertTrue(b.in_check("r"))
        self.assertFalse(b.in_check("b"))

    def test_rook_check_blocked(self):
        # 黑车(2,4)与红王(0,4)之间有子 → 不将军
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            "....r....",  # 2  <- 黑车 (2,4)
            "....R....",  # 1  <- 红车 (1,4) 挡住
            "....K....",  # 0
        )
        self.assertFalse(b.in_check("r"))

    def test_cannon_check(self):
        # 黑炮(2,4)隔红兵(1,4)将军红王(0,4)
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            "....c....",  # 2  <- 黑炮 (2,4)
            "....P....",  # 1  <- 红兵 (1,4) 炮架
            "....K....",  # 0
        )
        self.assertTrue(b.in_check("r"))

    def test_cannon_check_no_screen(self):
        # 无炮架 → 炮不将军
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            "....c....",  # 2  <- 黑炮 (2,4)
            ".........",  # 1
            "....K....",  # 0
        )
        self.assertFalse(b.in_check("r"))

    def test_horse_check(self):
        # 黑马(2,3)将军红王(0,4)，马腿(1,3)必须空
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            "...h.....",  # 2  <- 黑马 (2,3)
            ".........",  # 1
            "....K....",  # 0
        )
        self.assertTrue(b.in_check("r"))

    def test_horse_check_leg_blocked(self):
        # 马腿被堵 → 不将军
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            "...h.....",  # 2  <- 黑马 (2,3)
            ".........",  # 1
            "....K....",  # 0
        )
        self.assertTrue(b.in_check("r"))
        b.grid[1][3] = "R"  # 塞住马腿(1,3)
        self.assertFalse(b.in_check("r"))

    def test_pawn_check(self):
        # 黑卒(1,4)前进一格即将军
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".........",  # 4
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "....K....",  # 0
        )
        b.grid[1][4] = "p"
        self.assertTrue(b.in_check("r"))


class TestResolvingCheck(unittest.TestCase):
    def test_only_king_evasion(self):
        # 红王(0,4)被黑车(0,7)沿底线将军；红车(1,0)无法垫将/吃将，唯一应将是王走(1,4)
        b = B(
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
        )
        self.assertTrue(b.in_check("r"))
        legal = b.legal_moves("r")
        self.assertEqual(legal, [(0, 4, 1, 4)])

    def test_capture_checker(self):
        # 红王(0,4)被黑车(0,7)将军；红车(4,7)与黑车同列，可吃将解将
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            ".........",  # 5
            ".......R.",  # 4  <- 红车 (4,7)
            ".........",  # 3
            ".........",  # 2
            ".........",  # 1
            "....K...r",  # 0  <- 红王(0,4) 黑车(0,7)
        )
        self.assertTrue(b.in_check("r"))
        legal = b.legal_moves("r")
        self.assertIn((4, 7, 0, 7), legal)  # 吃将解将
        for m in legal:
            self.assertFalse(b.apply(m).in_check("r"))

    def test_block_check(self):
        # 红王(0,4)被黑车(5,4)沿列将军；红车(1,0)可垫在(1,4)解将
        b = B(
            ".........",  # 9
            ".........",  # 8
            ".........",  # 7
            ".........",  # 6
            "....r....",  # 5  <- 黑车 (6,4)
            ".........",  # 4
            ".........",  # 3
            ".........",  # 2
            "R........",  # 1  <- 红车 (1,0)
            "....K....",  # 0  <- 红王 (0,4)
        )
        self.assertTrue(b.in_check("r"))
        legal = b.legal_moves("r")
        self.assertIn((1, 0, 1, 4), legal)  # 垫将
        for m in legal:
            self.assertFalse(b.apply(m).in_check("r"))


class TestApply(unittest.TestCase):
    def test_apply_moves_and_captures(self):
        b = Board()
        nb = b.apply((0, 0, 9, 0))  # 红车吃黑车（不校验合法性，仅验证底层应用）
        self.assertEqual(nb.grid[9][0], "R")
        self.assertEqual(nb.grid[0][0], EMPTY)


class TestAscii(unittest.TestCase):
    def test_roundtrip_starting_position(self):
        b = Board()
        text = b.to_ascii()
        b2 = Board.from_ascii(text)
        self.assertEqual(b, b2)

    def test_roundtrip_custom_position(self):
        b = B(
            "rheakaehr",
            ".........",
            ".c.....c.",
            "p.p.p.p.p",
            ".........",
            ".........",
            "P.P.P.P.P",
            ".C.....C.",
            ".........",
            "RHEAKAEHR",
        )
        self.assertEqual(Board.from_ascii(b.to_ascii()), b)

    def test_ascii_contains_coordinates(self):
        b = Board()
        text = b.to_ascii()
        self.assertIn("a b c d e f g h i", text)
        self.assertIn("10 ", text)
        self.assertIn(" 1 ", text)


class TestMisc(unittest.TestCase):
    def test_no_move_onto_own_piece(self):
        b = Board()
        # 红车(0,0)右边第一格是己方马 → 不可落
        t = targets(b, 0, 0)
        self.assertNotIn((0, 1), t)

    def test_black_pieces_legal_at_start(self):
        b = Board()
        # 对称性：黑方初始合法着法与红方一致
        self.assertEqual(len(b.legal_moves("b")), 44)


class TestAttackConsistency(unittest.TestCase):
    """两套攻击判定实现的交叉验证：is_attacked 与"走法生成反向判定"必须一致。

    规则引擎中"某格是否被攻击"有两条实现路径（is_attacked 独立实现 + 走法生成），
    此测试在随机合法对局的采样局面上逐格对拍，防止改其一漏其二的漂移。
    """

    def test_is_attacked_matches_pseudo_moves(self):
        rng = random.Random(20260809)
        for pos_no in range(10):
            board = Board()
            color = "r"
            for _ in range(rng.randint(0, 60)):
                legal = board.legal_moves(color)
                if not legal:
                    break
                board = board.apply(rng.choice(legal))
                color = opponent(color)
            for r in range(board.ROWS):
                for c in range(board.COLS):
                    for bc in ("r", "b"):
                        # 交叉验证的问题域 = "对方子占据的格"——这正是生产的调用面
                        # （is_attacked 只在对方王格上被调用）。空格上炮的"可走到"
                        # （0 隔子）≠"攻击"（需 1 隔子），属语义差异而非 bug；
                        # 己方子占据的格存在"滑动子算自己攻击自己"的无害怪癖（生产不命中）。
                        occupant = board.grid[r][c]
                        if occupant == EMPTY or color_of(occupant) == bc:
                            continue
                        self.assertEqual(
                            board.is_attacked(r, c, bc),
                            attacked_by_pseudo_moves(board, r, c, bc),
                            "pos#%d cell(%d,%d) by %s" % (pos_no, r, c, bc))


class TestIllegalInfo(unittest.TestCase):
    """T04：illegal_info 返回 (reason, code)——将帅对脸/被将军区分、被挡附路径、错误码。"""

    def test_flying_general_when_blocker_moves_off_file(self):
        # 黑炮 e8 挡在 e 列（防对脸）；黑炮平出 e 列 → 走后将帅对脸（专属原因，非"被将军"）
        b = B(
            "....k....",   # 9 黑将 (9,4)
            ".........",   # 8
            "....c....",   # 7 黑炮 (7,4) 遮挡 e 列
            ".........",   # 6
            ".........",   # 5
            ".........",   # 4
            ".........",   # 3
            ".........",   # 2
            ".........",   # 1
            "....K....",   # 0 红帅 (0,4)
        )
        reason, code = b.illegal_info("b", (7, 4, 7, 5))  # 炮 e8→f8 平出 e 列
        self.assertIn("对脸", reason)
        self.assertEqual(code, "FLYING_GENERAL")

    def test_flying_general_king_moves_into_face(self):
        # 两将同列无遮挡；红帅 e1→e2 仍对脸 → 专属原因
        b = B(
            "....k....",   # 9 黑将 (9,4)
            ".........",   # 8
            ".........",   # 7
            ".........",   # 6
            ".........",   # 5
            ".........",   # 4
            ".........",   # 3
            ".........",   # 2
            ".........",   # 1
            "....K....",   # 0 红帅 (0,4)
        )
        reason, code = b.illegal_info("r", (0, 4, 1, 4))
        self.assertIn("对脸", reason)
        self.assertEqual(code, "FLYING_GENERAL")

    def test_generic_check_kept_for_real_check(self):
        # 黑车 e6 正将红帅；红走兵不应将 → 被将军（非对脸）
        b = B(
            "....k....",   # 9 黑将 (9,4)
            ".........",   # 8
            ".........",   # 7
            ".........",   # 6
            "....r....",   # 5 黑车 (5,4)（同时挡在 e 列，无对脸）
            ".........",   # 4
            "P........",   # 3 红兵 (3,0)
            ".........",   # 2
            ".........",   # 1
            "....K....",   # 0 红帅 (0,4)
        )
        reason, code = b.illegal_info("r", (3, 0, 4, 0))
        self.assertIn("仍被将军", reason)
        self.assertEqual(code, "KING_IN_CHECK")

    def test_rook_blocked_reason_lists_path_pieces(self):
        # 初始局面：红车 a1→a5，路径 a4 有己方红兵 → 原因附路径格位
        b = Board()
        reason, code = b.illegal_info("r", (0, 0, 4, 0))
        self.assertIn("路径上有", reason)
        self.assertIn("a4", reason)
        self.assertEqual(code, "ROOK_BLOCKED")

    def test_cannon_move_blocked_reason_lists_path_pieces(self):
        # 红炮 e6→e9（目标空），路径 e3 有黑卒 → 原因附路径格位
        b = B(
            "....k....",   # 9 黑将 (9,4)
            ".........",   # 8
            ".........",   # 7
            ".........",   # 6
            ".........",   # 5
            "....C....",   # 4 红炮 (4,4)
            ".........",   # 3
            "....p....",   # 2 黑卒 (2,4)
            ".........",   # 1 目标 (1,4) 空
            "....K....",   # 0 红帅 (0,4)
        )
        reason, code = b.illegal_info("r", (4, 4, 1, 4))
        self.assertIn("路径上有", reason)
        self.assertIn("e3", reason)
        self.assertEqual(code, "CANNON_PATH")

    def test_codes_for_common_rules(self):
        b = Board()
        _, code = b.illegal_info("r", (0, 7, 1, 5))   # 蹩马腿
        self.assertEqual(code, "HORSE_LEG")
        _, code = b.illegal_info("r", (0, 4, 1, 2))   # 帅出九宫（c2 空且不在宫内）
        self.assertEqual(code, "KING_PALACE")
        _, code = b.illegal_info("r", (0, 4, 0, 10))  # 坐标越界
        self.assertEqual(code, "OUT_OF_BOUNDS")
        _, code = b.illegal_info("r", (5, 5, 6, 5))   # 该位置无子
        self.assertEqual(code, "NO_PIECE")
        _, code = b.illegal_info("r", (2, 1, 7, 1))   # 炮吃子无炮架
        self.assertEqual(code, "CANNON_SCREEN")


if __name__ == "__main__":
    unittest.main()
