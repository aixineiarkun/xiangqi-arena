"""对局状态机（T02）：终局判定与状态持久化。

Game 是对局管理的心脏：持有棋盘、轮次、历史、自然限着时钟与重复局面计数；
apply() 校验并落子后自动判终；to_dict/from_dict + save_game/load_game 提供
原子落盘与崩溃恢复（T03/T06 依赖）。
"""

import ast
import json
import os
import tempfile

from .rules import Board, opponent, color_of, EMPTY


class InvalidMove(ValueError):
    """走法不合法。reason 为人类可读原因（提示词重试用）。"""

    def __init__(self, move, reason):
        self.move = move
        self.reason = reason
        super().__init__("非法走法 %s: %s" % (move, reason))


# 终局原因（中文，供提示词/网页直接展示）
WIN_REASON = {
    "checkmate": "将死",
    "stalemate": "困毙（无子可动）",
    "perpetual_check": "长将判负",
    "manual": "人工判负",
}
DRAW_REASON = {
    "threefold_repetition": "三次重复局面判和",
    "sixty_move_rule": "自然限着（60回合无吃子无兵动）判和",
    "insufficient_material": "双方无子可胜判和",
    "manual": "人工判和",
}

NATURAL_LIMIT_HALFMOVES = 120  # 60 回合

# 有取胜手段的进攻子力（车马炮兵）
_ATTACKERS = "RHCP"


class Game:
    def __init__(self, board=None, turn="r", history=None, halfmove_clock=0,
                 position_keys=None, status="playing", result=None, reason=None):
        self.board = board if board is not None else Board()
        self.turn = turn
        self.history = history if history is not None else []
        self.halfmove_clock = halfmove_clock
        self.position_keys = position_keys if position_keys is not None else [self._key()]
        self.status = status
        self.result = result
        self.reason = reason

    # ---------------------------------------------------------------- 基础

    def _key(self):
        """局面唯一键（含轮次）：重复局面判定与持久化共用。"""
        return (self.turn, self.board.key())

    def legal_moves(self):
        return self.board.legal_moves(self.turn)

    def in_check(self):
        return self.board.in_check(self.turn)

    def is_over(self):
        return self.status == "over"

    def adjudicate(self):
        """对外暴露的终局判定入口（构造/加载时也可调用，幂等）。"""
        self._adjudicate()
        return self

    # ---------------------------------------------------------------- 走法

    def apply(self, move):
        """应用一步棋，更新状态并判定终局。非法走法抛 InvalidMove。"""
        if self.is_over():
            raise InvalidMove(move, "棋局已终")
        legal = self.board.legal_moves(self.turn)
        if move not in legal:
            raise InvalidMove(move, self._illegal_reason(move))

        r1, c1, r2, c2 = move
        captured_piece = self.board.grid[r2][c2]
        captured = captured_piece != EMPTY
        moved_piece = self.board.grid[r1][c1]
        nb = self.board.apply(move)
        gave_check = nb.in_check(opponent(self.turn))

        # 自然限着时钟：吃子或兵/卒动则清零
        self.halfmove_clock = 0 if (captured or moved_piece.upper() == "P") else self.halfmove_clock + 1

        self.history.append({
            "from": [r1, c1],
            "to": [r2, c2],
            "side": self.turn,
            "piece": moved_piece,
            "captured": captured,
            "captured_piece": captured_piece if captured else None,
            "check": gave_check,
        })
        self.board = nb
        self.turn = opponent(self.turn)
        self.position_keys.append(self._key())

        self._adjudicate()
        return self

    def _illegal_reason(self, move):
        """为非法走法给出人类可读原因（T03 重试提示词要用）。"""
        r1, c1, r2, c2 = move
        if not (0 <= r1 < 10 and 0 <= c1 < 9 and 0 <= r2 < 10 and 0 <= c2 < 9):
            return "坐标越界"
        piece = self.board.grid[r1][c1]
        if piece == EMPTY:
            return "该位置没有棋子"
        if color_of(piece) != self.turn:
            return "不能移动对方棋子"
        target = self.board.grid[r2][c2]
        if target != EMPTY and color_of(target) != self.turn:
            return "目标格是己方棋子"
        if (r1, c1, r2, c2) in self.board.all_pseudo_moves(self.turn):
            return "走完后己方将帅仍被将军（含将帅对脸）"
        return "不符合该棋子的走法规则"

    # ---------------------------------------------------------------- 终局判定

    def _adjudicate(self):
        if self.is_over():
            return
        # 1) 无子可走：将死 / 困毙（中国象棋中均判该方负）
        if not self.board.legal_moves(self.turn):
            self._end(opponent(self.turn),
                      "checkmate" if self.board.in_check(self.turn) else "stalemate")
            return
        # 2) 自然限着
        if self.halfmove_clock >= NATURAL_LIMIT_HALFMOVES:
            self._end("draw", "sixty_move_rule")
            return
        # 3) 三次重复 / 长将
        key = self._key()
        if self.position_keys.count(key) >= 3:
            self._adjudicate_repetition()
            return
        # 4) 无子可胜
        if self._insufficient_material():
            self._end("draw", "insufficient_material")

    def _adjudicate_repetition(self):
        """重复局面：循环内某方步步将军 → 长将判负；否则判和。"""
        key = self._key()
        idxs = [i for i, k in enumerate(self.position_keys) if k == key]
        if len(idxs) >= 3:
            cycle = self.history[idxs[-2]:]  # 最近一个完整循环的着法
        else:
            cycle = self.history
        per_side_all_check = {"r": True, "b": True}
        for entry in cycle:
            per_side_all_check[entry["side"]] = (
                per_side_all_check[entry["side"]] and entry["check"])
        if per_side_all_check["r"] and not per_side_all_check["b"]:
            self._end("b", "perpetual_check")  # 红步步长将 → 红负
        elif per_side_all_check["b"] and not per_side_all_check["r"]:
            self._end("r", "perpetual_check")  # 黑步步长将 → 黑负
        else:
            self._end("draw", "threefold_repetition")

    def _insufficient_material(self):
        return not self._has_attacker("r") and not self._has_attacker("b")

    def _has_attacker(self, color):
        for row in self.board.grid:
            for p in row:
                if p != EMPTY and color_of(p) == color and p.upper() in _ATTACKERS:
                    return True
        return False

    def _end(self, result, reason):
        self.status = "over"
        self.result = result
        self.reason = reason

    # ---------------------------------------------------------------- 展示

    def result_text(self):
        """终局人类可读结果（无则 None）。"""
        if not self.is_over():
            return None
        if self.result == "draw":
            return "和棋：" + DRAW_REASON[self.reason]
        winner = "红方" if self.result == "r" else "黑方"
        return winner + "胜：" + WIN_REASON[self.reason]

    # ---------------------------------------------------------------- 序列化

    def to_dict(self):
        return {
            "board": [list(row) for row in self.board.grid],
            "turn": self.turn,
            "history": self.history,
            "halfmove_clock": self.halfmove_clock,
            "position_keys": [repr(k) for k in self.position_keys],
            "status": self.status,
            "result": self.result,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, d):
        keys = [ast.literal_eval(s) for s in d.get("position_keys", [])]
        return cls(
            board=Board(d["board"]),
            turn=d["turn"],
            history=d.get("history", []),
            halfmove_clock=d.get("halfmove_clock", 0),
            position_keys=keys if keys else None,
            status=d.get("status", "playing"),
            result=d.get("result"),
            reason=d.get("reason"),
        )


def save_game(game, path):
    """原子落盘：写临时文件后替换，避免写一半崩溃留下损坏存档。"""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(game.to_dict(), f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_game(path):
    with open(path, encoding="utf-8") as f:
        return Game.from_dict(json.load(f))
