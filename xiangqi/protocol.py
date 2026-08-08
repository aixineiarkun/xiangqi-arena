"""对局循环（T03）：文件协议 + 全自动轮转。

red.md / black.md 是唯一外部接口：
- 服务器在轮到某方时把完整提示词写入该方 md（整体重写）；
- AI（或人）把走法追加到该 md 末尾；
- 服务器监视文件增量 → 解析 → 校验 → 轮转 → 写另一方 md → 直到终局。

应急机制（本模块内置）：
- 非法/无法解析走法 → 追加重试提示词（附原因），计数超限 → 暂停等待人工；
- 非当前方输入 → 忽略并记录；
- 每步落子后原子落盘 state.json，重启可从 state.json 恢复。
"""

import json
import os
import time

from .rules import opponent, color_of
from .game import Game, InvalidMove
from .notation import parse_move, format_zh, coord_str


# ---------------------------------------------------------------- 提示词

def render_prompt(game, side):
    """渲染给 side 方 AI 的完整提示词（写入 md 的内容）。"""
    color_name = "红" if side == "r" else "黑"
    lines = []
    lines.append("# 中国象棋对局 — 你执%s方" % color_name)
    lines.append("")
    lines.append("当前棋盘（%s方视角，左侧为 a 列，下方为第 1 行）：" % color_name)
    lines.append("```")
    lines.append(game.board.to_ascii())
    lines.append("```")
    lines.append("")
    lines.append("轮到 %s方走棋。" % color_name)
    if game.in_check():
        lines.append("")
        lines.append("⚠ 你正被将军！必须应将。")
    if game.history:
        lines.append("")
        lines.append("最近着法：")
        for e in game.history[-6:]:
            m = (e["from"][0], e["from"][1], e["to"][0], e["to"][1])
            zh = format_zh(e["piece"], m, e["side"])
            lines.append("- %s方 %s（%s）" % ("红" if e["side"] == "r" else "黑", zh, coord_str(m)))
    lines.append("")
    lines.append("请只回复一步走法（一行），使用以下任一格式：")
    lines.append("1) 坐标：<起点列><起点行>-<终点列><终点行>，例如 c2-c6")
    lines.append("2) 中文记谱：例如 炮二平五（红方）或 马8进7（黑方）")
    lines.append("只输出走法本身，不要解释。")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 对局循环

class GameLoop:
    def __init__(self, game_dir, game=None, retry_limit=5, poll_interval=0.5):
        self.game_dir = game_dir
        self.game = game if game is not None else Game()
        self.retry_limit = retry_limit
        self.poll_interval = poll_interval
        self.retry_counts = {"r": 0, "b": 0}
        self.paused = False
        self.pause_reason = None
        self.log_lines = []
        self.file_map = {"r": "red.md", "b": "black.md"}  # 交换先后手时互换
        self._base = {"r": 0, "b": 0}
        os.makedirs(game_dir, exist_ok=True)
        self._init_baseline()  # 已有文件视为已消费，只读新增内容（崩溃恢复关键）

    def _init_baseline(self):
        for s in ("r", "b"):
            try:
                self._base[s] = os.path.getsize(self._path(s))
            except OSError:
                self._base[s] = 0

    # ---------------- 日志 ----------------

    def log(self, msg):
        entry = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        self.log_lines.append(entry)
        try:
            with open(os.path.join(self.game_dir, "log.txt"), "a", encoding="utf-8") as f:
                f.write(entry + "\n")
        except OSError:
            pass

    # ---------------- 文件 ----------------

    def _path(self, side):
        return os.path.join(self.game_dir, self.file_map[side])

    def write_prompt(self, side):
        content = render_prompt(self.game, side)
        with open(self._path(side), "w", encoding="utf-8") as f:
            f.write(content)
        self._reset_base(side)
        self.log("已把提示词写入 %s（轮到%s）" % (self.file_map[side],
                                              "红" if side == "r" else "黑"))
        return content

    def append_retry(self, side, bad, reason, attempt):
        with open(self._path(side), "a", encoding="utf-8") as f:
            f.write("\n\n---\n你上一步「%s」%s。请重新走（只回一行走法）。"
                    "（第 %d/%d 次重试）\n" % (bad.strip()[:40], reason, attempt, self.retry_limit))
        self.log("已向 %s 追加重试提示" % self.file_map[side])

    def _reset_base(self, side):
        try:
            self._base[side] = os.path.getsize(self._path(side))
        except OSError:
            self._base[side] = 0

    def _read_appended(self, side):
        path = self._path(side)
        try:
            size = os.path.getsize(path)
        except OSError:
            return ""
        base = self._base[side]
        if size < base:  # 文件被外部整体重写 → 回退读全文
            base = 0
        if size == base:
            return ""
        with open(path, "rb") as f:
            f.seek(base)
            return f.read().decode("utf-8", errors="replace")

    def _consume(self, side):
        try:
            self._base[side] = os.path.getsize(self._path(side))
        except OSError:
            self._base[side] = 0

    # ---------------- 走法处理 ----------------

    def submit_move(self, side, text):
        """处理一方提交的走法文本（文件追加或网页输入）。返回事件 dict。"""
        if self.paused:
            return {"event": "paused", "reason": self.pause_reason}
        if self.game.is_over():
            return {"event": "over", "result": self.game.result_text()}
        if side != self.game.turn:
            self.log("忽略非当前方(%s)的输入" % side)
            return {"event": "ignored", "side": side}

        move, reason = parse_move(self.game.board, self.game.turn, text)
        if move is None:
            return self._invalid(side, text, reason)
        try:
            self.game.apply(move)
        except InvalidMove as e:
            return self._invalid(side, text, e.reason)

        self.retry_counts[side] = 0
        m = self.game.history[-1]
        zh = format_zh(m["piece"], (m["from"][0], m["from"][1], m["to"][0], m["to"][1]), side)
        self.log("%s 走：%s（%s）" % ("红" if side == "r" else "黑", zh, coord_str(move)))
        self.save_state()

        if self.game.is_over():
            self.log("终局：" + self.game.result_text())
            return {"event": "over", "move": move, "result": self.game.result_text()}
        self.write_prompt(opponent(side))
        return {"event": "ok", "move": move}

    def _invalid(self, side, text, reason):
        self.retry_counts[side] += 1
        if self.retry_counts[side] > self.retry_limit:
            self.paused = True
            self.pause_reason = ("%s 方连续 %d 次走法无效（%s），已暂停，等待人工介入。"
                                 % ("红" if side == "r" else "黑", self.retry_limit, reason))
            self.log("暂停：" + self.pause_reason)
            self.save_state()
            return {"event": "paused", "reason": self.pause_reason}
        self.append_retry(side, text, reason, self.retry_counts[side])
        self.log("%s 走法无效：%s（第%d次重试）"
                 % ("红" if side == "r" else "黑", reason, self.retry_counts[side]))
        return {"event": "retry", "reason": reason, "attempt": self.retry_counts[side]}

    # ---------------- 监视循环 ----------------

    def process(self, side):
        """检查当前方及对方文件的新内容并处理。返回事件或 None。"""
        other = opponent(side)
        extra = self._read_appended(other)
        if extra.strip():
            self._consume(other)
            self.log("忽略非当前方(%s)的输入" % other)
        content = self._read_appended(side)
        if not content.strip():
            return None
        self._consume(side)
        return self.submit_move(side, content)

    def run(self, stop=None, max_steps=None):
        """阻塞主循环，直到终局/暂停/收到停止信号。"""
        if self.game.is_over():
            self.log("已终局：" + self.game.result_text())
            return
        if not os.path.exists(self._path(self.game.turn)):
            self.write_prompt(self.game.turn)
        steps = 0
        while stop is None or not stop.is_set():
            if self.paused or self.game.is_over():
                break
            self.process(self.game.turn)
            steps += 1
            if max_steps is not None and steps >= max_steps:
                break
            time.sleep(self.poll_interval)

    # ---------------- 状态/持久化 ----------------

    def state_dict(self):
        """供网页轮询的完整状态。"""
        prompts = {}
        for s in ("r", "b"):
            try:
                with open(self._path(s), encoding="utf-8") as f:
                    prompts[s] = f.read()
            except OSError:
                prompts[s] = ""
        status = "over" if self.game.is_over() else ("paused" if self.paused else "playing")
        history = []
        for e in self.game.history:
            m = (e["from"][0], e["from"][1], e["to"][0], e["to"][1])
            history.append({
                **e,
                "zh": format_zh(e["piece"], m, e["side"]),
                "coord": coord_str(m),
            })
        return {
            "board": [list(row) for row in self.game.board.grid],
            "turn": self.game.turn,
            "status": status,
            "result": self.game.result_text(),
            "reason": self.game.reason,
            "retry_counts": self.retry_counts,
            "pause_reason": self.pause_reason,
            "history": history,
            "logs": self.log_lines[-200:],
            "prompts": prompts,
            "halfmove_clock": self.game.halfmove_clock,
        }

    def save_state(self):
        data = {
            "game": self.game.to_dict(),
            "meta": {
                "retry_counts": self.retry_counts,
                "paused": self.paused,
                "pause_reason": self.pause_reason,
                "file_map": self.file_map,
            },
        }
        path = os.path.join(self.game_dir, "state.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    @classmethod
    def from_dir(cls, game_dir, **kw):
        """从 game_dir 恢复（存在 state.json 时）；否则新建对局。"""
        path = os.path.join(game_dir, "state.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            loop = cls(game_dir, game=Game.from_dict(data["game"]), **kw)
            meta = data.get("meta", {})
            loop.retry_counts = meta.get("retry_counts", {"r": 0, "b": 0})
            loop.paused = meta.get("paused", False)
            loop.pause_reason = meta.get("pause_reason")
            loop.file_map = meta.get("file_map", {"r": "red.md", "b": "black.md"})
            return loop
        return cls(game_dir, **kw)

    # ---------------- 重开 ----------------

    def adjudicate_manual(self, result):
        """人工介入判终：result ∈ r / b / draw。返回是否生效。"""
        if self.game.is_over():
            return False
        self.game._end(result, "manual")
        self.paused = False
        self.pause_reason = None
        self.log("人工判终：" + self.game.result_text())
        self.save_state()
        return True

    def reset(self, swap=False):
        """开新局。swap=True 时红黑两方交换 md 文件身份（交换先后手）。"""
        for s in ("r", "b"):
            p = self._path(s)
            if os.path.exists(p):
                os.replace(p, p + ".prev")
        self.game = Game()
        self.retry_counts = {"r": 0, "b": 0}
        self.paused = False
        self.pause_reason = None
        if swap:
            self.file_map = {"r": "black.md", "b": "red.md"}
            self.log("已交换先后手，开启新局（%s 现在收红方提示词）" % self.file_map["r"])
        else:
            self.file_map = {"r": "red.md", "b": "black.md"}
            self.log("已开启新局")
        self._base = {"r": 0, "b": 0}
        self.write_prompt("r")
        self.save_state()
