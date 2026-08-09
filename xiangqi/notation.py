"""中国象棋记谱与走法解析（T03）。

两类走法文本格式：
1. 坐标：<起点列><起点行>-<终点列><终点行>，如 c2-c6（与视角无关，a-i / 1-10）
2. 中文记谱：<棋子><起点路><进退平><终点/步数>，如 炮二平五（红）马8进7（黑）
   - 红方路号用汉字数字（一~九，从红方右侧数起）
   - 黑方路号用阿拉伯数字（1~9，从黑方右侧数起）
   - 车/炮/兵/帅将：进/退后跟"步数"；平后跟"路号"
   - 马/相/仕：进/退后跟"目标路号"
"""

import re

from .rules import Board

CN_DIGITS = "一二三四五六七八九"

RED_PIECES = {"帅": "K", "仕": "A", "相": "E", "马": "H", "车": "R", "炮": "C", "兵": "P"}
BLACK_PIECES = {"将": "k", "士": "a", "象": "e", "马": "h", "车": "r", "炮": "c", "卒": "p"}
PIECE_NAMES_RED = {v: k for k, v in RED_PIECES.items()}
PIECE_NAMES_BLACK = {v: k for k, v in BLACK_PIECES.items()}

# 斜向子（进/退后跟目标路号，而非步数）
_DIAGONAL = "HEA"

_COORD_RE = re.compile(
    r"([a-hA-HiI])\s*([0-9]{1,2})\s*(?:[-–—xX×])?\s*([a-hA-HiI])\s*([0-9]{1,2})")
_ZH_RE = re.compile(
    r"([车马炮相象仕士帅将兵卒])([一二三四五六七八九0-9])([进退平])([一二三四五六七八九0-9])")


# ---------------------------------------------------------------- 数字/路号

def _cn_digit(ch):
    if ch in CN_DIGITS:
        return CN_DIGITS.index(ch) + 1
    if ch.isdigit():
        return int(ch)
    return None


def _cn_str(n):
    return CN_DIGITS[n - 1] if 1 <= n <= 9 else str(n)


def _col_to_file(side, col):
    """列(0-8) → 记谱路号。红方从右侧数（col0=九路），黑方从右侧数（col0=一路）。"""
    return (9 - col) if side == "r" else (col + 1)


def _file_to_col(side, num):
    return (9 - num) if side == "r" else (num - 1)


def coord_str(move):
    r1, c1, r2, c2 = move
    return "%s%d-%s%d" % ("abcdefghi"[c1], r1 + 1, "abcdefghi"[c2], r2 + 1)


# ---------------------------------------------------------------- 格式化

def format_zh(piece, move, side):
    """把一步走法格式化为中文记谱。piece 为走子前棋子字符（如 'R'）。

    红方全部数字用汉字（一~九），黑方全部用阿拉伯数字（1~9）。
    """
    r1, c1, r2, c2 = move
    names = PIECE_NAMES_RED if side == "r" else PIECE_NAMES_BLACK
    name = names[piece]

    def num(n):
        return _cn_str(n) if side == "r" else str(n)

    start = num(_col_to_file(side, c1))
    if r1 == r2:
        op = "平"
        end = num(_col_to_file(side, c2))
    else:
        forward = (side == "r" and r2 > r1) or (side == "b" and r2 < r1)
        op = "进" if forward else "退"
        if piece.upper() in _DIAGONAL:
            end = num(_col_to_file(side, c2))
        else:
            end = num(abs(r2 - r1))
    return name + start + op + end


# ---------------------------------------------------------------- 解析

def _map_piece(color, ch):
    return (RED_PIECES if color == "r" else BLACK_PIECES).get(ch)


def _resolve_zh(board, color, piece, start_col, op, end_num):
    """把中文记谱的（棋子、起路、动作、终点）解析为具体走法。

    返回 (move, reason, code)：move 或 (None, 具体原因, 错误码)。
    """
    cands = [(r, c) for r in range(10) for c in range(9)
             if board.grid[r][c] == piece and c == start_col]
    if not cands:
        return None, "该路没有对应的「%s」棋子" % PIECE_NAMES_RED.get(piece, piece), "NO_PIECE_ON_FILE"
    if len(cands) > 1:
        return None, "该路有多个同型棋子，记谱有歧义，请改用坐标格式", "AMBIGUOUS"
    r, c = cands[0]

    if op == "平":
        tc = _file_to_col(color, end_num)
        if tc == c:
            return None, "平走目标路与起点相同", "BAD_FORMAT"
        tr, tc = r, tc
    else:
        sign = 1 if color == "r" else -1  # 进 的方向（红向行号增大，黑向减小）
        if op == "退":
            sign = -sign
        if piece.upper() in _DIAGONAL:
            tc = _file_to_col(color, end_num)
            dcol = abs(tc - c)
            if piece.upper() == "H":
                drowoff = 2 if dcol == 1 else (1 if dcol == 2 else None)
            elif piece.upper() == "E":
                drowoff = 2 if dcol == 2 else None
            else:  # A 仕/士
                drowoff = 1 if dcol == 1 else None
            if drowoff is None:
                return None, "「%s」按记谱走不到目标路" % PIECE_NAMES_RED.get(piece, piece), "BAD_FORMAT"
            tr = r + sign * drowoff
        else:
            if end_num == 0:
                return None, "步数不能为 0", "BAD_FORMAT"
            tr = r + sign * end_num
            tc = c
    if not board.in_bounds(tr, tc):
        return None, "目标越界", "OUT_OF_BOUNDS"
    return (r, c, tr, tc), None, None


def parse_move(board, color, text):
    """从回复文本中提取一步走法。

    返回 (move, None, None) 或 (None, reason, code)：reason 人类可读、code 机器可读。
    文本可含前后缀（如"我的走法：炮二平五"）。

    容错关键：扫描**全部**候选走法，取第一个**合法**者——防止重试提示消息里
    残留的旧坐标遮蔽 AI 后续给出的合法走法（S1 修复）。
    """
    failures = []
    # 坐标候选
    for m in _COORD_RE.finditer(text):
        move = (int(m.group(2)) - 1, ord(m.group(1).lower()) - ord("a"),
                int(m.group(4)) - 1, ord(m.group(3).lower()) - ord("a"))
        ok, reason, code = _check_legal(board, color, move)
        if ok:
            return move, None, None
        failures.append((reason, code))
    # 中文记谱候选
    for m in _ZH_RE.finditer(text):
        piece = _map_piece(color, m.group(1))
        s = _cn_digit(m.group(2))
        e = _cn_digit(m.group(4))
        if piece is None:
            failures.append(("棋子名无法识别", "BAD_FORMAT"))
            continue
        if s is None or e is None:
            failures.append(("数字无法识别", "BAD_FORMAT"))
            continue
        move, reason, code = _resolve_zh(board, color, piece, _file_to_col(color, s),
                                         m.group(3), e)
        if move is None:
            failures.append((reason, code))
            continue
        ok, reason, code = _check_legal(board, color, move)
        if ok:
            return move, None, None
        failures.append((reason, code))
    if failures:
        return None, failures[0][0], failures[0][1]
    return None, "无法从回复中识别出走法（请用坐标或中文记谱）", "BAD_FORMAT"


def _check_legal(board, color, move):
    if move not in board.legal_moves(color):
        reason, code = board.illegal_info(color, move)
        return False, reason, code
    return True, None, None
