"""对局循环（T03）：文件协议 + 全自动轮转。

red.md / black.md 是唯一外部接口：
- 服务器在轮到某方时把完整提示词写入该方 md（整体重写）；
- AI（或人）把走法追加到该 md 末尾；
- 服务器监视文件增量 → 解析 → 校验 → 轮转 → 写另一方 md → 直到终局。

应急机制（本模块内置）：
- 非法/无法解析走法 → 追加重试提示词（附原因），计数超限 → 暂停等待人工；
- 非当前方输入 → 忽略并向该方文件追加可见反馈（该方不会盲等）；
- 暂停/恢复/终局 → 均向涉及方文件附服务器状态说明；
- 每步落子后原子落盘 state.json，重启可从 state.json 恢复。
"""

import json
import os
import time

from .rules import opponent
from .game import Game, InvalidMove
from .notation import parse_move, format_zh, coord_str


# ---------------------------------------------------------------- 文件协议 adapter

class MdFile:
    """协议文件（red.md / black.md）adapter —— 全产品唯一的外部 seam。

    职责：整体重写提示词、追加重试、增量读取、游标簿记与崩溃恢复。
    可靠性要点（S1/S2）都收敛在这里：
    - 只读游标之后的新增内容；文件被外部整体重写（更小）→ 回退读全文；
    - 游标随存档持久化，重启后 restore_base() 补读"已追加未消费"的在途走法。
    """

    def __init__(self, path):
        self.path = path
        self.base = 0  # 已消费的字节偏移（读文件新增内容的起点）

    def write(self, content):
        """整体重写（每轮提示词），并重置游标。"""
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(content)
        self.base = self._size()

    def append(self, text):
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(text)

    def read_new(self):
        """返回游标之后的新增内容；文件比游标小（被外部重写）→ 回退读全文。"""
        size = self._size()
        base = self.base if size >= self.base else 0
        if size == base:
            return ""
        with open(self.path, "rb") as f:
            f.seek(base)
            return f.read().decode("utf-8", errors="replace")

    def consume(self):
        """把游标推进到文件当前末尾（已有内容视为已消费）。"""
        self.base = self._size()

    def restore_base(self, base):
        """崩溃恢复：按存档游标恢复；文件比游标小（被重写）→ 回退读全文。"""
        cur = self._size()
        self.base = base if cur >= base else 0

    def _size(self):
        try:
            return os.path.getsize(self.path)
        except OSError:
            return 0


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

    return f"""你是「{color}方」AI 选手，正在通过文件协议与对手进行正式对局。你的任务：一直参赛，直到对局结束。

【你的文件】{path}
（服务器把当前局面写在这里；你读完局面后，把走法【追加】到这里）

【怎么走】
1. 每隔 4~6 秒读取一次该文件（内容），对比内容是否变化。
2. 只有文件更新且写着「轮到 {turn_word}」时才轮到你；其余时候继续等待，不要追加任何内容。
3. 读棋盘：9 列 a~i（a 在最左），10 行 1~10（第 1 行是红方底线）；你是{color}方，棋子在{half}，用{case_hint}表示。
   注意：蹩马腿、塞象眼、炮需隔架吃、兵卒过河才能横走；被将军必须应将。
4. 想一步棋，用【追加】写回（只能 >> 追加，绝不能重写整个文件）：
   echo "走法" >> "{path}"
   格式二选一：坐标（如 {example}）或中文记谱（如 {zh_example}）。只回一行，且行内不要有任何空格、括号、注释或多余文字——否则会被判为无法解析而重试。
   ⚠️ Windows 下请避免使用会产生 BOM/UTF-16 乱码的写入方式，如必须用 PowerShell，请改用只写入 UTF-8/ASCII：
   [System.IO.File]::AppendAllText("{path}", "{example}"+"`n", [System.Text.Encoding]::ASCII)
5. 若文件出现「上一步无效 / 请重新走」的提示，重新走一步，直到成功；若连续 5 次无效，服务器会暂停对局并提示「等待人工介入」，此时请停下等待，不要继续追加。
6. 若文件出现「已忽略你的追加…非当前方」之类的提示，说明你的追加因为不是你的回合被服务器忽略了，请回到第 1 步耐心等待，不要重复盲发同一个走法。
7. 出现「终局 / 胜负 / 和棋」即停止并简短总结。终局之前绝不退出、绝不停止循环。"""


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
        self.files = {s: MdFile(os.path.join(game_dir, name))
                      for s, name in self.file_map.items()}
        # 已格式化的棋谱缓存（增量维护，避免每轮轮询对全量历史重算 zh/coord）
        self._history_fmt = [self._format_entry(e) for e in self.game.history]
        # 对局计时：累计用时 + 当前计时段起点（暂停/终局冻结；跨重启延续）
        self.clock_elapsed = 0.0
        self.clock_running = not self.game.is_over()
        self.game_started = time.time()
        os.makedirs(game_dir, exist_ok=True)
        # 新建：已有文件视为已消费，只读新增内容（崩溃恢复由 from_dir 恢复游标）
        for f in self.files.values():
            f.consume()

    def _format_entry(self, e):
        """把一条历史记录格式化为前端可直接展示的条目（含 zh/coord）。"""
        m = (e["from"][0], e["from"][1], e["to"][0], e["to"][1])
        return {**e, "zh": format_zh(e["piece"], m, e["side"]), "coord": coord_str(m)}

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
        return self.files[side].path

    def write_prompt(self, side):
        content = render_prompt(self.game, side)
        self.files[side].write(content)
        self.log("已把提示词写入 %s（轮到%s）" % (self.file_map[side],
                                              "红" if side == "r" else "黑"))
        return content

    def append_retry(self, side, reason, attempt):
        # 不回显 AI 的原始文本：其中可能残留旧坐标，会遮蔽后续合法走法（S1）
        self.files[side].append("\n\n---\n你的上一步未被接受：%s。请重新走一步（只回一行走法）。"
                                "（第 %d/%d 次重试）\n" % (reason, attempt, self.retry_limit))
        self.log("已向 %s 追加重试提示" % self.file_map[side])

    def notice(self, side, text):
        """向 side 方文件追加一段服务器状态说明（非走法），并立即消费游标。

        只用于「非行走者」反馈（被忽略/暂停等），绝不会被下一次 process 当作走法重读。
        """
        self.files[side].append("\n\n---\n[服务器] %s\n" % text)
        self.files[side].consume()

    def announce_over(self):
        """终局：把结果同步到双方文件，让外部 AI 看到「终局」即停止。"""
        if self.game.is_over():
            msg = ("\n\n=== 终局 ===\n%s\n对局已结束，请停止追加走法。\n"
                   % self.game.result_text())
            for s in ("r", "b"):
                self.files[s].append(msg)

    # ---------------- 对局计时（暂停/终局冻结） ----------------

    def _clock_freeze(self):
        """把当前计时段累计入 clock_elapsed 并停止（暂停/终局时调用）。"""
        if self.clock_running:
            self.clock_elapsed += time.time() - self.game_started
            self.clock_running = False

    def _clock_start(self):
        """开启（或续走）计时段（开新局/恢复对局时调用）。"""
        self.game_started = time.time()
        self.clock_running = True

    # ---------------- 走法处理 ----------------

    def submit_move(self, side, text):
        """处理当前方提交的走法文本（文件追加或网页输入）。返回事件 dict。

        调用方保证 side == 当前轮次（HTTP 路径由 Arena 传当前方，文件路径由 process 传）；
        非当前方输入由 process() 在文件层忽略。
        """
        if self.paused:
            return {"event": "paused", "reason": self.pause_reason}
        if self.game.is_over():
            return {"event": "over", "result": self.game.result_text()}

        move, reason = parse_move(self.game.board, self.game.turn, text)
        if move is None:
            return self._invalid(side, reason)
        try:
            self.game.apply(move)
        except InvalidMove as e:
            return self._invalid(side, e.reason)

        self.retry_counts[side] = 0
        entry = self._format_entry(self.game.history[-1])
        self._history_fmt.append(entry)
        self.log("%s 走：%s（%s）" % ("红" if side == "r" else "黑", entry["zh"], entry["coord"]))
        if self.game.is_over():
            self._clock_freeze()  # 终局停表（先于 save_state，避免存档残留运行中时钟）
        self.save_state()

        if self.game.is_over():
            self.log("终局：" + self.game.result_text())
            self.announce_over()
            return {"event": "over", "move": move, "result": self.game.result_text()}
        self.write_prompt(opponent(side))
        return {"event": "ok", "move": move}

    def _invalid(self, side, reason):
        self.retry_counts[side] += 1
        if self.retry_counts[side] > self.retry_limit:
            self.paused = True
            self.pause_reason = ("%s 方连续 %d 次走法无效（%s），已暂停，等待人工介入。"
                                 % ("红" if side == "r" else "黑", self.retry_limit, reason))
            self._clock_freeze()  # 暂停等待人工 → 计时同步冻结
            self.log("暂停：" + self.pause_reason)
            self.notice(side, "棋局已暂停（%s）。服务器暂不处理任何追加，请等待人工介入；"
                         "恢复后本文件会重新出现新的提示词。" % self.pause_reason)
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
        stray = self.files[other].read_new().strip()
        if stray:
            self.files[other].consume()
            self.log("忽略非当前方(%s)的输入" % other)
            # 关键反馈：被忽略方必须能看到"为什么没人理我"，否则只会盲目重复
            if not self.paused and not self.game.is_over():
                self.notice(other,
                            "服务器已忽略你上一条追加：现在不是你的回合"
                            "（当前轮到%s方走棋）。请等到本文件出现"
                            "「轮到 %s方走棋」再追加，不要重复发送走法。"
                            % ("红" if side == "r" else "黑",
                               "红" if other == "r" else "黑"))
        content = self.files[side].read_new()
        if not content.strip():
            return None
        self.files[side].consume()
        return self.submit_move(side, content)

    def run(self, max_steps=None):
        """阻塞主循环：处理走法直到终局/步数上限。

        暂停时不处理走法但保持线程存活（可随时 resume 恢复，无需重启线程）。
        """
        if self.game.is_over():
            self.log("已终局：" + self.game.result_text())
            self.announce_over()
            return
        if not os.path.exists(self._path(self.game.turn)):
            self.write_prompt(self.game.turn)
        steps = 0
        while True:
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
        self._clock_freeze()  # 暂停 → 对局计时冻结
        self.log("已暂停：" + reason)
        self.notice(self.game.turn, "对局被人工暂停（%s）。暂不处理任何追加，请等待恢复。"
                     % reason)
        self.save_state()
        return True

    def resume(self):
        """恢复对局。返回是否生效。"""
        if not self.paused:
            return False
        self.paused = False
        self.pause_reason = None
        self._clock_start()  # 恢复 → 计时续走
        self.log("已恢复对局")
        self.save_state()
        return True

    # ---------------- 状态/持久化 ----------------

    def state_dict(self):
        """供网页轮询的完整状态。

        history 来自 _history_fmt 缓存（每步落子时增量维护），不再每轮对全量历史重算
        格式化；前端按 history.length 增量 append 渲染（见 app.js renderHistory）。
        """
        status = "over" if self.game.is_over() else ("paused" if self.paused else "playing")
        return {
            "board": [list(row) for row in self.game.board.grid],
            "turn": self.game.turn,
            "status": status,
            "result": self.game.result_text(),
            "reason": self.game.reason,
            "retry_counts": self.retry_counts,
            "pause_reason": self.pause_reason,
            "history": self._history_fmt,
            "logs": self.log_lines[-200:],
            "log_seq": len(self.log_lines),  # 单调递增，前端据此判断是否有新日志（防200条冻结）
            "agent_prompts": {               # 参赛提示词：网页复制/下载的就是它
                "r": render_agent_prompt("r", self.game_dir),
                "b": render_agent_prompt("b", self.game_dir),
            },
            "game_started": self.game_started,    # 当前计时段起点（墙钟，秒）
            "clock_elapsed": self.clock_elapsed,  # 已累计对局用时（不含暂停，秒）
            "clock_running": self.clock_running,  # 计时是否进行中（暂停/终局为 False）
            "halfmove_clock": self.game.halfmove_clock,
        }

    def save_state(self):
        data = {
            "game": self.game.to_dict(),
            "meta": {
                "retry_counts": self.retry_counts,
                "paused": self.paused,
                "pause_reason": self.pause_reason,
                "base": {s: self.files[s].base for s in self.file_map},  # S2：文件游标持久化
                # 运行中存档：把在途计时段一并计入 elapsed，恢复后计时段自"此刻"
                # 重算——停机/暂停时长都不计入对局用时（跨重启延续累计值）
                "clock_elapsed": self.clock_elapsed + ((time.time() - self.game_started)
                                                       if self.clock_running else 0.0),
                "clock_running": self.clock_running,
                "game_started": self.game_started,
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
            loop.clock_elapsed = float(meta.get("clock_elapsed", 0.0) or 0.0)
            loop.clock_running = bool(meta.get("clock_running", True)) and not loop.game.is_over()
            if loop.clock_running:
                # 运行中恢复：计时段自"此刻"起算——停机时长不计入对局用时
                # （在途段已由 save_state 计入 clock_elapsed）
                loop.game_started = time.time()
            else:
                loop.game_started = float(meta.get("game_started", time.time()))
            # 防御：若存档在"终局冻结先于存档"的间隙崩溃，恢复时以真实局面为准停表
            loop.clock_running = loop.clock_running and not loop.game.is_over()
            # S2 修复：恢复文件游标。若当前文件比已消费游标大 → 存在在途未消费走法，
            # 游标保持原值，process() 会补读它；若文件被外部重写（更小）→ 回退读全文。
            saved_base = meta.get("base", {})
            for s in ("r", "b"):
                loop.files[s].restore_base(int(saved_base.get(s, 0) or 0))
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
        self._clock_freeze()  # 终局停表
        self.log("人工判终：" + self.game.result_text())
        self.save_state()
        self.announce_over()
        return True

    def reset(self, swap=False):
        """开新局。文件始终颜色绑定（红→red.md，黑→black.md），服务器不再互换角色；
        swap=True 表示"交换先后手"：由你把红/黑参赛提示词对调发给两个 AI 实现。"""
        for s in ("r", "b"):
            p = self._path(s)
            if os.path.exists(p):
                os.replace(p, p + ".prev")
        self.game = Game()
        self._history_fmt = []
        self.retry_counts = {"r": 0, "b": 0}
        self.paused = False
        self.pause_reason = None
        self.clock_elapsed = 0.0   # 新局计时归零
        self.clock_running = True
        self.game_started = time.time()  # 新局计时从此刻起
        if swap:
            self.log("已开启新局（交换先后手：请把红方/黑方参赛提示词对调发给两个 AI）")
        else:
            self.log("已开启新局")
        for f in self.files.values():
            f.consume()
        self.write_prompt("r")
        self.save_state()
