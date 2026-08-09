"""局面评估与吃子统计（观战用启发式，非 AI 引擎）。

子力价值采用与主流象棋引擎可比的 cp 刻度（兵=100）：
  车 900 / 马 400 / 炮 450 / 士 200 / 相 200 / 兵 100（过河兵 200）
并叠加 3 条廉价位置项（中炮镇中、卧槽马）与行棋方 tempo。

胜率映射用 lichess 观战口径（期望分，双方和为 100）：
  win% = 50 + 50·(2/(1+e^(-0.00368208·cp)) - 1)
中国象棋无公认专用胜率模型，这是国际象棋 logistic 映射的通行做法。
"""

import math

from .rules import EMPTY, color_of

# 子力价值（cp 刻度）
PIECE_VALUES = {"R": 900, "H": 400, "C": 450, "E": 200, "A": 200, "P": 100}
RIVER_PAWN = 200  # 过河兵
TEMPO = 25        # 行棋方 tempo（cp）


def _material(board, side):
    total = 0
    for r in range(10):
        for c in range(9):
            p = board.grid[r][c]
            if p == EMPTY or color_of(p) != side:
                continue
            pt = p.upper()
            if pt == "K":
                continue  # 将帅不计子力（永不兑掉）
            v = PIECE_VALUES[pt]
            if pt == "P" and board.crossed_river(r, side):
                v = RIVER_PAWN
            total += v
    return total


def _positional(board, side):
    """简单位置项：中炮镇中 +40、卧槽马 +60。"""
    s = 0
    for r in range(10):
        for c in range(9):
            p = board.grid[r][c]
            if p == EMPTY or color_of(p) != side:
                continue
            pt = p.upper()
            # 中炮镇中：炮在中路且位于己方半场前部（瞄准对方中卒/中马方向）
            if pt == "C" and c == 4:
                if (side == "r" and 0 <= r <= 4) or (side == "b" and 5 <= r <= 9):
                    s += 40
            # 卧槽马：深入对方九宫侧翼
            if pt == "H":
                if side == "r" and r >= 7 and c in (2, 6):
                    s += 60
                if side == "b" and r <= 2 and c in (2, 6):
                    s += 60
    return s


def evaluate(game):
    """红方视角局面分（cp），正=红优；含行棋方 tempo。"""
    board = game.board
    cp = (_material(board, "r") + _positional(board, "r")) \
       - (_material(board, "b") + _positional(board, "b"))
    if game.turn == "r":
        cp += TEMPO
    else:
        cp -= TEMPO
    return cp


def win_rate(game):
    """双方胜率百分比（lichess 期望分口径，和为 100）。"""
    cp = evaluate(game)
    wc = 2 / (1 + math.exp(-0.00368208 * cp)) - 1
    red = 50 + 50 * wc
    return {"r": round(red, 1), "b": round(100 - red, 1)}


def captured_stats(game):
    """各侧吃到的对方棋子码列表：{"r": [黑子码...], "b": [红子码...]}。"""
    out = {"r": [], "b": []}
    for e in game.history:
        if e.get("captured") and e.get("captured_piece"):
            out[e["side"]].append(e["captured_piece"])
    return out
