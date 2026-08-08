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

def render_agent_prompt(side, game_dir):
    """生成发给外部 AI 的「参赛提示词」（红/黑各一段，一次性发给 AI 即可）。

    要点：
    - 项目自己知道自己在哪：路径用 os.path.abspath(game_dir) 动态写入，
      项目挪位置重启后自动更新，不存在硬编码路径失效问题；
    - 不含"让 AI 自行搜索目录"的指令（由项目保证路径正确）；
    - 教 AI：身份/任务、监视 md → 读盘 → 用 >> 追加走法（绝不重写）、
      重试处理、终局停止。
    """
    color = "红" if side == "r" else "黑"
    fname = "red.md" if side == "r" else "black.md"
    example = "h3-e3" if side == "r" else "h10-g8"
    zh_example = "炮二平五" if side == "r" else "马8进7"
    half = "下半场" if side == "r" else "上半场"
    case_hint = ("大写字母 R H E A K C P（车马相仕帅炮兵）"
                 if side == "r" else "小写字母 r h e a k c p（车马象士将炮卒）")
    turn_word = "红方走棋" if side == "r" else "黑方走棋"
    path = os.path.join(os.path.abspath(game_dir), fname)

    return f"""你是中国象棋「{color}方」AI 选手，正在通过文件协议与对手进行正式对局。你的任务：一直参赛，直到对局结束。

【你的文件】{path}
（服务器把当前局面写在这里；你读完局面后，把走法【追加】到这里）

【怎么走】
1. 每隔 4~6 秒读取一次该文件（cat），对比内容是否变化。
2. 只有文件更新且写着「轮到 {turn_word}」（或「你执{color}方」）时才轮到你。
3. 读棋盘：9 列 a~i（a 在最左），10 行 1~10（第 1 行是红方底线）；你是{color}方，棋子在{half}，用{case_hint}表示。
   注意：蹩马腿、塞象眼、炮需隔子吃、将帅不能对脸、兵卒过河才能横走；被将军必须应将。
4. 想一步棋，用【追加】命令写回（只能 >> 追加，绝不能重写整个文件）：
   echo "走法" >> "{path}"
   格式二选一：坐标（如 {example}）或中文记谱（如 {zh_example}）。只写一步。
5. 若文件出现「上一步未被接受 / 请重新走」的提示，重新走一步，直到成功。
6. 出现「终局 / 胜负 / 和棋」即停止并简短总结。终局之前绝不退出、绝不停止循环。"""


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
        # 颜色绑定文件（红→red.md，黑→black.md），不再互换；
        # "交换先后手" = 把红/黑参赛提示词对调发给两个 AI（见 reset 说明）
        self.file_map = {"r": "red.md", "b": "black.md"}
        self._base = {"r": 0, "b": 0}
        # 计时（秒）：每手开始时刻 / 本手耗时 / 累计耗时
        self._turn_started = {"r": None, "b": None}
        self._last_time = {"r": None, "b": None}
        self._total_time = {"r": 0.0, "b": 0.0}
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
        self._turn_started[side] = time.monotonic()  # 计时起点
        self.log("已把提示词写入 %s（轮到%s）" % (self.file_map[side],
                                              "红" if side == "r" else "黑"))
        return content

    def append_retry(self, side, reason, attempt):
        # 不回显 AI 的原始文本：其中可能残留旧坐标，会遮蔽后续合法走法（S1）
        with open(self._path(side), "a", encoding="utf-8") as f:
            f.write("\n\n---\n你的上一步未被接受：%s。请重新走一步（只回一行走法）。"
                    "（第 %d/%d 次重试）\n" % (reason, attempt, self.retry_limit))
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
        # 计时：本手耗时 = 写提示词时刻 → 落子时刻
        started = self._turn_started.get(side)
        elapsed = (time.monotonic() - started) if started else None
        if elapsed is not None:
            self._total_time[side] += elapsed
            self._last_time[side] = elapsed
        m = self.game.history[-1]
        if elapsed is not None:
            m["time"] = round(elapsed, 1)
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
        self.append_retry(side, reason, self.retry_counts[side])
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
        """阻塞主循环：处理走法直到终局/收到停止信号。

        暂停时不处理走法但保持线程存活（可随时 resume 恢复，无需重启线程）。
        """
        if self.game.is_over():
            self.log("已终局：" + self.game.result_text())
            return
        if not os.path.exists(self._path(self.game.turn)):
            self.write_prompt(self.game.turn)
        steps = 0
        while stop is None or not stop.is_set():
            if self.game.is_over():
                break
            if not self.paused:
                self.process(self.game.turn)
            steps += 1  # 按轮次计数，暂停轮也计入（避免暂停时 max_steps 永不触发）
            if max_steps is not None and steps >= max_steps:
                break
            time.sleep(self.poll_interval)

    def pause(self, reason="用户手动暂停"):
        """手动暂停对局（停止处理走法，等待恢复）。返回是否生效。"""
        if self.game.is_over() or self.paused:
            return False
        self.paused = True
        self.pause_reason = reason
        self.log("已暂停：" + reason)
        self.save_state()
        return True

    def resume(self):
        """恢复对局。返回是否生效。"""
        if not self.paused:
            return False
        self.paused = False
        self.pause_reason = None
        self.log("已恢复对局")
        self.save_state()
        return True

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
            "log_seq": len(self.log_lines),  # 单调递增，前端据此判断是否有新日志（防200条冻结）
            "prompts": prompts,              # 逐手局面 md 原文（实时局面）
            "agent_prompts": {               # 参赛提示词：网页复制/下载的就是它
                "r": render_agent_prompt("r", self.game_dir),
                "b": render_agent_prompt("b", self.game_dir),
            },
            "times": {
                "r": {"last": self._last_time["r"], "total": round(self._total_time["r"], 1)},
                "b": {"last": self._last_time["b"], "total": round(self._total_time["b"], 1)},
            },
            "halfmove_clock": self.game.halfmove_clock,
        }

    def save_state(self):
        data = {
            "game": self.game.to_dict(),
            "meta": {
                "retry_counts": self.retry_counts,
                "paused": self.paused,
                "pause_reason": self.pause_reason,
                "base": dict(self._base),          # S2：文件基线持久化
                "times": {s: self._total_time[s] for s in ("r", "b")},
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
            loop._total_time = {s: float(meta.get("times", {}).get(s, 0.0))
                                for s in ("r", "b")}
            # S2 修复：恢复文件基线。若当前文件比已消费偏移大 → 存在在途未消费
            # 走法，基线保持原值，process() 会补读它；若文件被外部重写（更小）→ 回退读全文
            saved_base = meta.get("base", {})
            for s in ("r", "b"):
                try:
                    cur = os.path.getsize(loop._path(s))
                except OSError:
                    cur = 0
                base = int(saved_base.get(s, 0) or 0)
                loop._base[s] = base if cur >= base else 0
            loop._turn_started[loop.game.turn] = time.monotonic()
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
        """开新局。文件始终颜色绑定（红→red.md，黑→black.md），服务器不再互换角色；
        swap=True 表示"交换先后手"：由你把红/黑参赛提示词对调发给两个 AI 实现。"""
        for s in ("r", "b"):
            p = self._path(s)
            if os.path.exists(p):
                os.replace(p, p + ".prev")
        self.game = Game()
        self.retry_counts = {"r": 0, "b": 0}
        self.paused = False
        self.pause_reason = None
        self._total_time = {"r": 0.0, "b": 0.0}
        self._last_time = {"r": None, "b": None}
        self._turn_started = {"r": None, "b": None}
        if swap:
            self.log("已开启新局（交换先后手：请把红方/黑方参赛提示词对调发给两个 AI）")
        else:
            self.log("已开启新局")
        self._base = {"r": 0, "b": 0}
        self.write_prompt("r")
        self.save_state()
