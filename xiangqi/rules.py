"""中国象棋规则引擎（T01）。

坐标系统
--------
内部棋盘 10x9，索引 [row][col]：
  row 0..9   -> 显示第 1..10 行（第 1 行 = 红方底线，位于棋盘下方）
  col 0..8   -> 显示 a..i 列（a = 红方视角最左列）

棋子编码（红=大写，黑=小写）：
  K/k 帅/将   A/a 仕/士   E/e 相/象   H/h 马   R/r 车   C/c 炮   P/p 兵/卒

走法以 4 元组表示：(r1, c1, r2, c2)。
"""

EMPTY = "."

_PIECE_NAMES = {
    "K": "帅", "A": "仕", "E": "相", "H": "马", "R": "车", "C": "炮", "P": "兵",
    "k": "将", "a": "士", "e": "象", "h": "马", "r": "车", "c": "炮", "p": "卒",
}


def color_of(piece):
    """返回棋子颜色 'r' 或 'b'。"""
    return "r" if piece.isupper() else "b"


def opponent(color):
    return "b" if color == "r" else "r"


class Board:
    ROWS = 10
    COLS = 9

    def __init__(self, grid=None):
        if grid is None:
            self.grid = self._initial_grid()
        else:
            self.grid = [list(row) for row in grid]

    @staticmethod
    def _initial_grid():
        g = [[EMPTY] * Board.COLS for _ in range(Board.ROWS)]
        g[0] = list("RHEAKAEHR")          # 红方底线
        g[2][1] = g[2][7] = "C"           # 红炮
        for c in (0, 2, 4, 6, 8):
            g[3][c] = "P"                 # 红兵
        g[9] = list("rheakaehr")          # 黑方底线
        g[7][1] = g[7][7] = "c"           # 黑炮
        for c in (0, 2, 4, 6, 8):
            g[6][c] = "p"                 # 黑卒
        return g

    # ---------------------------------------------------------------- 基础

    def in_bounds(self, r, c):
        return 0 <= r < self.ROWS and 0 <= c < self.COLS

    def find_king(self, color):
        k = "K" if color == "r" else "k"
        for r in range(self.ROWS):
            for c in range(self.COLS):
                if self.grid[r][c] == k:
                    return (r, c)
        return None

    def in_palace(self, r, c, color):
        if not (3 <= c <= 5):
            return False
        return (0 <= r <= 2) if color == "r" else (7 <= r <= 9)

    def crossed_river(self, r, color):
        """该行上的兵/卒是否已过河。红向前为行号增大，过河即 r>=5；黑反之 r<=4。"""
        return r >= 5 if color == "r" else r <= 4

    def _is_enemy(self, piece, color):
        return piece != EMPTY and color_of(piece) == opponent(color)

    # ---------------------------------------------------------------- 直线工具

    def _between(self, r1, c1, r2, c2):
        """两个对齐格之间（不含端点）的所有格。未对齐返回空。"""
        res = []
        if r1 == r2:
            step = 1 if c2 > c1 else -1
            for c in range(c1 + step, c2, step):
                res.append((r1, c))
        elif c1 == c2:
            step = 1 if r2 > r1 else -1
            for r in range(r1 + step, r2, step):
                res.append((r, c1))
        return res

    def _aligned(self, r1, c1, r2, c2):
        return r1 == r2 or c1 == c2

    def _count_between(self, r1, c1, r2, c2):
        """两个对齐格之间（不含端点）的棋子数。"""
        return sum(
            1 for (r, c) in self._between(r1, c1, r2, c2)
            if self.grid[r][c] != EMPTY
        )

    # ---------------------------------------------------------------- 走法生成

    def pseudo_moves_from(self, r, c):
        """生成 (r,c) 处棋子的伪合法走法（不检查己方王是否被将）。"""
        piece = self.grid[r][c]
        if piece == EMPTY:
            return []
        color = color_of(piece)
        pt = piece.upper()
        if pt == "R":
            it = self._rook_targets(r, c, color)
        elif pt == "C":
            it = self._cannon_targets(r, c, color)
        elif pt == "H":
            it = self._horse_targets(r, c, color)
        elif pt == "E":
            it = self._elephant_targets(r, c, color)
        elif pt == "A":
            it = self._advisor_targets(r, c, color)
        elif pt == "K":
            it = self._king_targets(r, c, color)
        else:  # P
            it = self._pawn_targets(r, c, color)
        return [(r, c, tr, tc) for (tr, tc) in it]

    def _slide_targets(self, r, c, color, capture_only_after_screen=False):
        """直线滑动目标生成器。capture_only_after_screen 供炮使用。"""
        targets = []
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            tr, tc = r + dr, c + dc
            screened = False
            while self.in_bounds(tr, tc):
                p = self.grid[tr][tc]
                if not capture_only_after_screen:
                    if p == EMPTY:
                        targets.append((tr, tc))
                    elif self._is_enemy(p, color):
                        targets.append((tr, tc))
                        break
                    else:
                        break
                else:
                    if not screened:
                        if p == EMPTY:
                            targets.append((tr, tc))
                        else:
                            screened = True
                    else:
                        if p != EMPTY:
                            if self._is_enemy(p, color):
                                targets.append((tr, tc))
                            break
                tr += dr
                tc += dc
        return targets

    def _rook_targets(self, r, c, color):
        return self._slide_targets(r, c, color)

    def _cannon_targets(self, r, c, color):
        return self._slide_targets(r, c, color, capture_only_after_screen=True)

    _HORSE_STEPS = ((2, 1), (2, -1), (-2, 1), (-2, -1),
                    (1, 2), (1, -2), (-1, 2), (-1, -2))

    def _horse_targets(self, r, c, color):
        targets = []
        for dr, dc in self._HORSE_STEPS:
            tr, tc = r + dr, c + dc
            if not self.in_bounds(tr, tc):
                continue
            # 蹩马腿：沿长轴方向的相邻格必须为空
            lr, lc = (r + dr // 2, c) if abs(dr) == 2 else (r, c + dc // 2)
            if self.grid[lr][lc] != EMPTY:
                continue
            p = self.grid[tr][tc]
            if p == EMPTY or self._is_enemy(p, color):
                targets.append((tr, tc))
        return targets

    def _elephant_targets(self, r, c, color):
        targets = []
        for dr, dc in ((2, 2), (2, -2), (-2, 2), (-2, -2)):
            tr, tc = r + dr, c + dc
            if not self.in_bounds(tr, tc):
                continue
            if color == "r" and not (0 <= tr <= 4):
                continue
            if color == "b" and not (5 <= tr <= 9):
                continue
            # 塞象眼
            lr, lc = r + dr // 2, c + dc // 2
            if self.grid[lr][lc] != EMPTY:
                continue
            p = self.grid[tr][tc]
            if p == EMPTY or self._is_enemy(p, color):
                targets.append((tr, tc))
        return targets

    def _advisor_targets(self, r, c, color):
        targets = []
        for dr, dc in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            tr, tc = r + dr, c + dc
            if not self.in_bounds(tr, tc) or not self.in_palace(tr, tc, color):
                continue
            p = self.grid[tr][tc]
            if p == EMPTY or self._is_enemy(p, color):
                targets.append((tr, tc))
        return targets

    def _king_targets(self, r, c, color):
        targets = []
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            tr, tc = r + dr, c + dc
            if not self.in_bounds(tr, tc) or not self.in_palace(tr, tc, color):
                continue
            p = self.grid[tr][tc]
            if p == EMPTY or self._is_enemy(p, color):
                targets.append((tr, tc))
        return targets

    def _pawn_targets(self, r, c, color):
        targets = []
        if color == "r":
            fwd = (r + 1, c)
            sideways = ((r, c - 1), (r, c + 1))
            crossed = r >= 5
        else:
            fwd = (r - 1, c)
            sideways = ((r, c - 1), (r, c + 1))
            crossed = r <= 4
        cands = [fwd] + (list(sideways) if crossed else [])
        for tr, tc in cands:
            if not self.in_bounds(tr, tc):
                continue
            p = self.grid[tr][tc]
            if p == EMPTY or self._is_enemy(p, color):
                targets.append((tr, tc))
        return targets

    def all_pseudo_moves(self, color):
        moves = []
        for r in range(self.ROWS):
            for c in range(self.COLS):
                p = self.grid[r][c]
                if p != EMPTY and color_of(p) == color:
                    moves.extend(self.pseudo_moves_from(r, c))
        return moves

    # ---------------------------------------------------------------- 将军检测

    def is_attacked(self, r, c, by_color):
        """(r,c) 是否被 by_color 的任何棋子攻击。"""
        for pr in range(self.ROWS):
            for pc in range(self.COLS):
                p = self.grid[pr][pc]
                if p == EMPTY or color_of(p) != by_color:
                    continue
                pt = p.upper()
                if pt == "R":
                    if self._aligned(pr, pc, r, c) and self._count_between(pr, pc, r, c) == 0:
                        return True
                elif pt == "C":
                    if self._aligned(pr, pc, r, c) and self._count_between(pr, pc, r, c) == 1:
                        return True
                elif pt == "H":
                    for dr, dc in self._HORSE_STEPS:
                        if pr + dr == r and pc + dc == c:
                            lr, lc = (pr + dr // 2, pc) if abs(dr) == 2 else (pr, pc + dc // 2)
                            if self.grid[lr][lc] == EMPTY:
                                return True
                elif pt == "P":
                    if by_color == "r":
                        if pr + 1 == r and pc == c:
                            return True
                        if pr >= 5 and pr == r and abs(pc - c) == 1:
                            return True
                    else:
                        if pr - 1 == r and pc == c:
                            return True
                        if pr <= 4 and pr == r and abs(pc - c) == 1:
                            return True
                elif pt == "K":
                    # 将帅对脸
                    if pc == c and self._count_between(pr, pc, r, c) == 0:
                        return True
                # A/E 被困己方九宫/半场，永远攻击不到对方王，跳过
        return False

    def in_check(self, color):
        k = self.find_king(color)
        if k is None:
            return False
        return self.is_attacked(k[0], k[1], opponent(color))

    # ---------------------------------------------------------------- 走法应用与合法性

    def apply(self, move):
        """返回应用 move 后的新棋盘（不校验合法性，是底层原语）。"""
        r1, c1, r2, c2 = move
        g = [row[:] for row in self.grid]
        g[r2][c2] = g[r1][c1]
        g[r1][c1] = EMPTY
        return Board(g)

    def legal_moves(self, color):
        """所有合法着法：应用后己方王不被攻击（含将帅对脸），且不吞掉对方将/帅。"""
        enemy_king = "k" if color == "r" else "K"
        legal = []
        for m in self.all_pseudo_moves(color):
            # 防御：吃掉对方将/帅的走法不应作为合法着法列出
            # （合法对局中该局面本就不该出现；若出现说明棋局已终）
            if self.grid[m[2]][m[3]] == enemy_king:
                continue
            nb = self.apply(m)
            k = nb.find_king(color)
            if k is None:
                continue
            if not nb.is_attacked(k[0], k[1], opponent(color)):
                legal.append(m)
        return legal

    # ---------------------------------------------------------------- 序列化

    def to_ascii(self):
        lines = ["   " + " ".join("abcdefghi")]
        for r in range(self.ROWS - 1, -1, -1):
            cells = " ".join(self.grid[r])
            lines.append("%2d %s" % (r + 1, cells))
        return "\n".join(lines)

    def __str__(self):
        return self.to_ascii()

    @classmethod
    def from_ascii(cls, text):
        g = [[EMPTY] * cls.COLS for _ in range(cls.ROWS)]
        for line in text.strip().splitlines():
            parts = line.strip().split()
            if len(parts) == 10 and parts[0].isdigit():
                row = int(parts[0]) - 1
                for col, ch in enumerate(parts[1:]):
                    g[row][col] = ch
        return cls(g)

    # ---------------------------------------------------------------- 相等/哈希

    def key(self):
        return tuple(tuple(row) for row in self.grid)

    def __eq__(self, other):
        return isinstance(other, Board) and self.key() == other.key()

    def __hash__(self):
        return hash(self.key())


def describe_move(board, move):
    """把一步走法描述成人类可读文本（调试/演示用）。"""
    r1, c1, r2, c2 = move
    piece = board.grid[r1][c1]
    name = _PIECE_NAMES.get(piece, piece)
    captured = board.grid[r2][c2]
    act = "吃" if captured != EMPTY else "到"
    return "%s %c%d%s%c%d" % (name, "abcdefghi"[c1], r1 + 1, act,
                              "abcdefghi"[c2], r2 + 1)


if __name__ == "__main__":
    b = Board()
    print("== 初始局面 ==")
    print(b)
    print("\n红方合法着法数: %d" % len(b.legal_moves("r")))
    print("黑方合法着法数: %d" % len(b.legal_moves("b")))
    print("\n示例（红方前 10 个合法着法）：")
    for m in b.legal_moves("r")[:10]:
        print("  " + describe_move(b, m))
