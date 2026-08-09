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

# 棋子编码 → 展示名（单一事实来源）：前端 board-config.js 与素材生成均由此派生，
# 由 tools/gen_assets.py 编译进 web/board-config.js。
# 注意与 notation.py 的记谱表区分：记谱解析/格式化用简体（帅/将/炮…），
# 这里用繁体展示名（帥/將/砲…）以匹配观战界面风格——两表用途不同、各司其职。
PIECE_NAMES = {
    "K": "帥", "A": "仕", "E": "相", "H": "馬", "R": "車", "C": "炮", "P": "兵",
    "k": "將", "a": "士", "e": "象", "h": "馬", "r": "車", "c": "砲", "p": "卒",
}

# 简体棋名（错误提示/路径描述用；与 PIECE_NAMES 的繁体展示名区分，提示语用简体更统一）
_SIMPLE_NAMES = {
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

    def _path_desc(self, r1, c1, r2, c2):
        """对齐路径上各棋子的描述（供"被挡"提示），如 "b8 c（黑炮）、d8 R（红车）"。

        无棋子时返回空串；未对齐返回空串。
        """
        items = []
        for r, c in self._between(r1, c1, r2, c2):
            p = self.grid[r][c]
            if p != EMPTY:
                color = "红" if p.isupper() else "黑"
                items.append("%s%s %s（%s%s）"
                             % ("abcdefghi"[c], r + 1, p, color, _SIMPLE_NAMES[p]))
        return "、".join(items)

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

    def illegal_info(self, color, move):
        """给出一手非法走法的具体原因与机器可读错误码。

        返回 (reason, code)：reason 供 retry 提示 / API 事件展示，code 供客户端分支
        （如 FLYING_GENERAL / KING_IN_CHECK / ROOK_BLOCKED / CANNON_SCREEN 等）。
        覆盖：坐标越界、无子、移动对方棋子、目标为己方子、帅出九宫、塞象眼、
        蹩马腿、炮无炮架、兵未过河横走、兵后退、未应将/送将、将帅对脸、车被挡等。
        """
        r1, c1, r2, c2 = move
        if not (0 <= r1 < self.ROWS and 0 <= c1 < self.COLS
                and 0 <= r2 < self.ROWS and 0 <= c2 < self.COLS):
            return "坐标越界（列 a~i、行 1~10）", "OUT_OF_BOUNDS"
        piece = self.grid[r1][c1]
        if piece == EMPTY:
            return "该位置没有棋子", "NO_PIECE"
        if color_of(piece) != color:
            return "不能移动对方棋子", "OPPONENT_PIECE"
        target = self.grid[r2][c2]
        if target != EMPTY and color_of(target) == color:
            return "目标格是己方棋子", "TARGET_OWN_PIECE"
        # 走法规则本身成立，但走完送将/未应将（含将帅对脸）
        if (r1, c1, r2, c2) in self.all_pseudo_moves(color):
            nb = self.apply(move)
            k = nb.find_king(color)
            ek = nb.find_king(opponent(color))
            # 将帅对脸：走后两将同列且中间无子 → 专属原因（与"被将军"区分）
            if (k is not None and ek is not None and k[1] == ek[1]
                    and nb._count_between(k[0], k[1], ek[0], ek[1]) == 0):
                return "走完后将帅对脸（两将同列直视，中间无子，不得对脸）", "FLYING_GENERAL"
            return "走完后己方将帅仍被将军（未应将或送将）", "KING_IN_CHECK"
        pt = piece.upper()
        if pt == "K":
            if not self.in_palace(r2, c2, color):
                return "帅/将不能出九宫", "KING_PALACE"
            return "帅/将只能沿横竖方向走一格", "KING_STEP"
        if pt == "A":
            if not self.in_palace(r2, c2, color):
                return "仕/士不能出九宫", "ADVISOR_PALACE"
            return "仕/士只能沿九宫斜线走一格", "ADVISOR_STEP"
        if pt == "E":
            if (color == "r" and r2 > 4) or (color == "b" and r2 < 5):
                return "相/象不能过河", "ELEPHANT_RIVER"
            if abs(r2 - r1) != 2 or abs(c2 - c1) != 2:
                return "相/象只能走田字（斜两格）", "ELEPHANT_STEP"
            lr, lc = (r1 + r2) // 2, (c1 + c2) // 2
            if self.grid[lr][lc] != EMPTY:
                return "塞象眼，相/象不能飞", "ELEPHANT_EYE"
        if pt == "H":
            if (abs(r2 - r1), abs(c2 - c1)) not in ((1, 2), (2, 1)):
                return "马只能走日字", "HORSE_STEP"
            leg = ((r1 + r2) // 2, c1) if abs(r2 - r1) == 2 else (r1, (c1 + c2) // 2)
            if self.grid[leg[0]][leg[1]] != EMPTY:
                return "蹩马腿，马不能跳", "HORSE_LEG"
        if pt == "C":
            if r1 != r2 and c1 != c2:
                return "炮只能走直线", "CANNON_LINE"
            cnt = self._count_between(r1, c1, r2, c2)
            if target == EMPTY:
                if cnt != 0:
                    desc = self._path_desc(r1, c1, r2, c2)
                    return "炮不能越过棋子走（路径上有 %s；直线无子可走，吃子才隔炮架）" % desc, "CANNON_PATH"
            else:
                if cnt != 1:
                    return "炮吃子必须且只能隔一个炮架（当前中间有 %d 个子）" % cnt, "CANNON_SCREEN"
        if pt == "R":
            if r1 != r2 and c1 != c2:
                return "车只能走直线", "ROOK_LINE"
            if self._count_between(r1, c1, r2, c2) != 0:
                desc = self._path_desc(r1, c1, r2, c2)
                return "车被棋子挡住，不能越过（路径上有 %s）" % desc, "ROOK_BLOCKED"
        if pt == "P":
            forward_ok = (r2 == r1 + 1) if color == "r" else (r2 == r1 - 1)
            crossed = self.crossed_river(r1, color)
            if (color == "r" and r2 < r1) or (color == "b" and r2 > r1):
                return "兵/卒不能后退", "PAWN_BACK"
            if forward_ok:
                pass
            elif r2 == r1 and abs(c2 - c1) == 1:
                if not crossed:
                    return "兵/卒未过河不能横走", "PAWN_SIDEWAYS"
            else:
                return "兵/卒每次只能走一格（向前或过河后横走）", "PAWN_STEP"
        return "不符合该棋子的走法规则", "INVALID_MOVE"

    def illegal_reason(self, color, move):
        """给出一手非法走法的具体原因（供 retry 提示 / API 事件）。"""
        return self.illegal_info(color, move)[0]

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

    def mirror(self):
        """行列都镜像的新棋盘（黑方视角：黑底在下、a↔i 对调）。"""
        g = [[EMPTY] * self.COLS for _ in range(self.ROWS)]
        for r in range(self.ROWS):
            for c in range(self.COLS):
                g[self.ROWS - 1 - r][self.COLS - 1 - c] = self.grid[r][c]
        return Board(g)

    def to_fen(self):
        """FEN 棋盘部分（行 10→1，数字表示空位，红大写黑小写）。"""
        ranks = []
        for r in range(self.ROWS - 1, -1, -1):
            empty = 0
            rank = []
            for c in range(self.COLS):
                p = self.grid[r][c]
                if p == EMPTY:
                    empty += 1
                else:
                    if empty:
                        rank.append(str(empty))
                        empty = 0
                    rank.append(p)
            if empty:
                rank.append(str(empty))
            ranks.append("".join(rank))
        return "/".join(ranks)

    @classmethod
    def from_fen(cls, fen):
        """从 FEN 棋盘部分还原（行 10→1）。"""
        g = [[EMPTY] * cls.COLS for _ in range(cls.ROWS)]
        ranks = fen.split()[0].split("/")
        for i, rank in enumerate(ranks):  # i=0 → 行 10
            r = cls.ROWS - 1 - i
            c = 0
            for ch in rank:
                if ch.isdigit():
                    c += int(ch)
                else:
                    g[r][c] = ch
                    c += 1
        return cls(g)

    # ---------------------------------------------------------------- 相等/哈希

    def key(self):
        return tuple(tuple(row) for row in self.grid)

    def __eq__(self, other):
        return isinstance(other, Board) and self.key() == other.key()

    def __hash__(self):
        return hash(self.key())
