"""对局循环（T03）：HTTP API 协议 + 全自动轮转。

外部 agent（AI）通过 HTTP 与服务器通信，不再涉及任何文件读写：
- GET  /api/state   获取当前局面（JSON：棋盘数组、轮次、状态、棋谱、暂停原因）
- POST /api/move    提交走法（text 坐标/中文记谱，或结构化 from/to，附 side）

应急机制（本模块内置）：
- 非法/无法解析走法 → 返回 retry 事件（附原因），计数超限 → 暂停等待人工；
- 非当前方提交（side 与当前轮次不符）→ 返回 wrong_turn 事件（该方不会盲等）；
- 暂停/恢复/终局 → 均反映在 /api/state 的 status 与响应事件中；
- 每步落子后原子落盘 state.json，重启可从 state.json 恢复。
"""

import json
import os
import time

from .rules import opponent
from .game import Game, InvalidMove
from .notation import parse_move, format_zh, coord_str
from .eval import win_rate, captured_stats

DEFAULT_BASE_URL = "http://127.0.0.1:8000"

# 棋子字母 → 名称映射（纯 ASCII：?ascii=1 时载荷仍全 ASCII，且对 AI 读盘无编码负担）
PIECE_LEGEND = {
    "K": "red king", "A": "red advisor", "E": "red elephant",
    "H": "red horse", "R": "red rook", "C": "red cannon", "P": "red pawn",
    "k": "black king", "a": "black advisor", "e": "black elephant",
    "h": "black horse", "r": "black rook", "c": "black cannon", "p": "black pawn",
}


# ---------------------------------------------------------------- 参赛提示词（API 协议）

def render_agent_prompt(side, base_url):
    """生成发给外部 AI 的「参赛提示词」（红/黑各一段，一次性发给 AI 即可）。

    设计（一次性提示词 + 事件驱动等待）：完整协议说明只在第一次发给 AI；
    之后 AI 用 GET /api/state?trim=1 拿最小状态（棋盘 + FEN + 轮次 + 最近几手 +
    seq），并用 GET /api/notify 长连接等待"对手走子/暂停/恢复/终局"的通知，
    不再固定轮询。载荷恒定、不随对局增长。base_url 由启动参数动态拼入。

    覆盖真实对局反馈的坑：长轮询替代轮询、Windows/PowerShell 调用注意
    （curl 别名 / JSON 转义 / GBK 编码，?ascii=1 兜底）、黑方记谱列号方向、
    服务器不可达时的标准行为、非法走法返回具体原因、幂等 already_accepted。
    """
    color = "红" if side == "r" else "黑"
    half = "下半场" if side == "r" else "上半场"
    case_hint = ("大写字母 R H E A K C P（车马相仕帅炮兵）"
                 if side == "r" else "小写字母 r h e a k c p（车马象士将炮卒）")
    example = "h3-e3" if side == "r" else "h10-g8"
    zh_example = "炮二平五" if side == "r" else "马8进7"

    return f"""你是「{color}方」AI 选手，正在通过 HTTP API 与对手进行正式对局。你的任务：一直参赛，直到对局结束。

【比赛规则】本局是正式棋力比赛，必须依靠你自身的思考与判断走棋。
严禁编写、调用或执行任何脚本、程序、外部引擎或工具来自动走棋、自动提交走法、批量试探或模拟对局。
每一步都必须由你自己推理得出，否则视为违规。

【服务器地址】{base_url}
（服务器已在运行；你只需调用下面的 HTTP 接口，不涉及任何文件读写）

【对局循环】不用轮询，改用"等待通知"（长连接，服务器有变化立即唤醒你）：
1. 先 GET {base_url}/api/state?trim=1 拿初始状态（里面含 "seq"）。
2. 然后 GET {base_url}/api/notify?side={side}&seq=<你上次拿到的seq>&timeout=120 —— 请求会一直挂起（服务器支持 timeout 上限 120 秒，用它减少重发）：
   - 返回 {{"changed": true, "seq": N}}：局面有变化（对手走子/暂停/恢复/终局），立刻再 GET /api/state?trim=1 看新状态；
   - 120 秒超时返回 {{"changed": false, "seq": N, "timed_out": true}}：立即重新发起 notify 继续等（不要反复请求 /api/state）；连续 3 次超时后，主动 GET 一次 /api/state 复核（防漏变化）。
   - 若 notify 返回空响应或连接异常：重发一次即可，不要当作状态变化处理。
3. 只有 "status" == "playing" 且 "turn" == 你的方（"{side}"）时才走棋；其余情况回到第 2 步等待。

状态字段（/api/state?trim=1 返回）：
- "status"： "playing"（进行中）/ "paused"（已暂停）/ "over"（已终局）
- "turn"： "r"（红方）/ "b"（黑方）—— 当前轮到谁
- "seq"： 状态序号（每次变化 +1，notify 据此判断是否有更新）
- "board_ascii"： 带行列坐标的文本棋盘。左侧列标 a~i（a 在最左），右侧行号 1~10（第 1 行是红方底线）。{case_hint}。"." 表示空位。
- "board"： 10×9 二维数组（第 0 行=第 1 路=红方底线，红大写黑小写；?flip=1 时按黑方视角镜像），与 board_ascii 同一局面，供精确读盘。
- "fen"： FEN 格式棋盘（行 10→1，红大写黑小写，轮到方 w=红/b=黑，后接半回合数与回合数）
- "piece_legend"： 棋子字母→名称映射（如 "R": "red rook"、"c": "black cannon"，纯 ASCII），读盘对照用
- "in_check"： 当前轮到方是否被将军（true 时必须应将）
- "recent_history"： 最近 10 手（每手含 "side"/"zh" 中文记谱/"coord" 坐标）
- "clock"： 红黑双方累计用时（秒）
- "retry_counts" / "pause_reason"： 各侧重试次数 / 暂停原因

Windows 编码注意：若 recent_history 的中文出现乱码（GBK 解码问题），给 /api/state 加 ?ascii=1（中文记谱去掉、只回坐标，全 ASCII）；若你是黑方、想用黑方视角看棋盘，可加 ?flip=1（board_ascii/fen 行列镜像）。

【走一步棋】根据 board_ascii 的局面想一步合法走法，二选一提交：
1) 结构化（推荐）：POST {base_url}/api/move，请求体 JSON：
   {{"side": "{side}", "from": "c2", "to": "c6"}}
   from/to 是起点/终点坐标：列 a~i + 行 1~10（第 1 行是红方底线）。
2) 文本：POST {base_url}/api/move，请求体 JSON：
   {{"side": "{side}", "text": "{example}"}}
   text 可以是坐标（如 {example}）或中文记谱（如 {zh_example}）。只给一步，行内不要有空格、括号或多余文字。

【Windows / PowerShell 调用注意】（若你的运行环境是 Windows PowerShell）
- 用 curl.exe，不要用 curl：PowerShell 里 "curl" 是 Invoke-WebRequest 的别名，直接 curl 会报参数错误。
- JSON 请求体转义：PowerShell 命令行里写 \\" 会被吃掉导致 JSON 损坏（服务器会回"未收到走法"）。最稳的写法是用 Invoke-RestMethod：
   Invoke-RestMethod -Uri {base_url}/api/move -Method Post -ContentType 'application/json' -Body '{{"side":"{side}","from":"c2","to":"c6"}}'
  若用 curl.exe，请把 JSON 写进临时文件再发送（PowerShell 的 > 会写成 UTF-16，需用 UTF-8）：
   '{{"side":"{side}","from":"c2","to":"c6"}}' | Set-Content -Encoding utf8 body.json
   curl.exe -d "@body.json" {base_url}/api/move
- 编码：PowerShell 默认按本地代码页（GBK）解码输出，可能截断中文导致 JSON 解析失败；用 Invoke-RestMethod（原生解析 JSON）可避开。

【处理响应】POST /api/move 返回事件（每个事件都带最新 "seq"；走子成功后直接用响应里的 seq 发起 notify，不必再拉一次 /api/state）：
- {{"event": "ok", "from", "to", "coord", "captured", "captured_piece", "check"}}： 走子成功。from/to/coord 是坐标字符串；captured/captured_piece 标明是否吃子、吃了什么子（无吃子为 false/null），check 标明是否将军。响应里的 "move" 数组是内部 0 基 [row,col,row,col]，请直接用 from/to/coord 字符串，不要按数组解读。回到对局循环等待下一轮（notify）。
- {{"event": "retry", "reason", "code", "attempt", "remaining"}}： 走子无效。reason 是具体原因（如蹩马腿/塞象眼/炮架/未应将/将帅对脸等），code 是机器可读错误码（如 FLYING_GENERAL/ROOK_BLOCKED/CANNON_SCREEN/KING_IN_CHECK），可用它分支处理。想一步新的合法走法再提交；不要重复刚才的走法。remaining 是剩余重试次数，连续 5 次无效后仍无效（第 6 次）服务器会暂停对局等待人工。
- {{"event": "already_accepted", "zh", "coord"}}： 你刚才提交的走法此前已被接受（网络重发）。直接回到对局循环等待下一轮，不要重发。
- {{"event": "wrong_turn", "turn"}}： 还没轮到你。回到对局循环继续等待，不要提交。
- {{"event": "paused", "reason"}}： 对局已暂停（等待人工介入）。继续 notify 等待，直到 status 变为 "playing" 再继续。
- {{"event": "over", "result"}}： 对局已结束。停止。

【若请求失败/服务器不可达】notify 或 state 请求失败时，重试 3 次（每次间隔 5 秒）；仍失败则停止参赛并报告"服务器不可达"。绝不盲目重发走法。若服务器之后重启，重新发起 notify + /api/state 从 status 判断：playing 继续，paused 等待恢复，over 结束。

【规则提示】你是{color}方，棋子在{half}。
铁律：兵/卒【直走直吃，过河后可横走横吃，从不斜吃，不能后退】；车走直线、炮隔子吃（须炮架）、马走日字（蹩马腿不能跳）、相/象走田字（塞象眼不能飞）、仕/帅不出九宫；被将军必须应将（in_check 为 true 时尤其注意）。
中文记谱时，红方/黑方的列号都从【己方右侧】数起：红方用汉字数字（一~九），黑方用阿拉伯数字（1~9）。
读盘核对：提交走法前对照 board_ascii/board 逐格核对坐标（列 a~i、行 1~10），h/i 相邻列与第 10 行最易看混；炮隔子吃子前确认目标格是对方棋子（隔 1 子且落点有对方子 = 合法吃子）。

【何时停止】status 变为 "over" 后立即停止并简短总结。终局之前绝不退出、绝不停止循环。"""


# ---------------------------------------------------------------- 对局循环

class GameLoop:
    def __init__(self, game_dir, game=None, retry_limit=5, base_url=DEFAULT_BASE_URL):
        self.game_dir = game_dir
        self.game = game if game is not None else Game()
        self.retry_limit = retry_limit
        self.base_url = base_url
        self.retry_counts = {"r": 0, "b": 0}
        self.paused = False
        self.pause_reason = None
        self.log_lines = []
        # 已格式化的棋谱缓存（增量维护，避免每轮对全量历史重算 zh/coord）
        self._history_fmt = [self._format_entry(e) for e in self.game.history]
        # 对局计时：累计用时 + 当前计时段起点（暂停/终局冻结；跨重启延续）
        self.clock_elapsed = 0.0
        self.clock_running = not self.game.is_over()
        self.game_started = time.time()
        # 双方各自累计用时（#7 双时钟）与当前计时段归属方
        self.side_elapsed = {"r": 0.0, "b": 0.0}
        self.clock_side = self.game.turn
        # 状态变更序号（长轮询通知用：每次走子/重试/暂停/恢复/重开/判终 +1）
        self.change_seq = 0
        os.makedirs(game_dir, exist_ok=True)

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

    # ---------------- 对局计时（暂停/终局冻结） ----------------

    def _clock_freeze(self):
        """把当前计时段累计入双方各自用时与总用时并停止（暂停/终局时调用）。"""
        if self.clock_running:
            now = time.time()
            dt = now - self.game_started
            self.side_elapsed[self.clock_side] += dt
            self.clock_elapsed += dt
            self.clock_running = False

    def _clock_start(self):
        """开启（或续走）计时段（开新局/恢复对局时调用）。"""
        self.game_started = time.time()
        self.clock_running = True
        self.clock_side = self.game.turn

    def _side_clock(self):
        """双方当前累计用时（含在途计时段）：{"r": 秒, "b": 秒}。"""
        live = dict(self.side_elapsed)
        if self.clock_running:
            live[self.clock_side] += time.time() - self.game_started
        return live

    def _clock_switch_to(self, new_side):
        """走子完成后：把当前在途计时段计入原行棋方，归属切到 new_side。"""
        now = time.time()
        dt = now - self.game_started
        self.side_elapsed[self.clock_side] += dt
        self.clock_elapsed += dt
        self.clock_side = new_side
        self.game_started = now

    # ---------------- 走法处理 ----------------

    def submit_move(self, side, text=None, from_=None, to_=None):
        """处理某方提交的走法。返回事件 dict。

        所有事件都带最新 "seq"（走子成功后可直接用它发起 /api/notify，
        不必再拉一次 /api/state）。
        """
        ev = self._submit_move_impl(side, text, from_, to_)
        ev["seq"] = self.change_seq
        return ev

    def _submit_move_impl(self, side, text=None, from_=None, to_=None):
        """（实现）提交走法的核心逻辑，见 submit_move。

        两种提交格式（二选一）：
        - text：坐标（c2-c6）或中文记谱（炮二平五），由 parse_move 解析；
        - from_/to_：结构化坐标（"c2"/"c6"），直接拼装走法并校验。
        side 为 None 时按当前轮次处理（网页手动输入兼容）；给出且不是当前轮次时：
        若提交内容与本人最近一手完全一致（网络重发）→ already_accepted，否则 wrong_turn。
        """
        if side is not None and side != self.game.turn:
            if self._is_last_move_resend(side, text, from_, to_):
                return self._already_accepted()
            return {"event": "wrong_turn", "turn": self.game.turn, "side": side}
        side = side if side is not None else self.game.turn
        if self.paused:
            return {"event": "paused", "reason": self.pause_reason}
        if self.game.is_over():
            return {"event": "over", "result": self.game.result_text()}

        move, reason, code = self._parse_move_input(text, from_, to_)
        if move is None:
            # 防呆（S1 补丁）：提交的是近期已落子着法的重复（例如 AI 反复提交
            # 同一步）→ 不消耗重试次数，也不回显文本，直接忽略并在响应里提示。
            move_hint = self._structured_hint(from_, to_)
            if self._is_stale_duplicate(side, text, move_hint):
                self.log("%s 忽略重复提交（与近期着法相同）"
                         % ("红" if side == "r" else "黑"))
                return {"event": "retry", "reason": reason, "code": code,
                        "attempt": self.retry_counts[side]}
            return self._invalid(side, reason, code)
        try:
            self.game.apply(move)
        except InvalidMove as e:
            return self._invalid(side, e.reason, e.code)

        self.retry_counts[side] = 0
        entry = self._format_entry(self.game.history[-1])
        self._history_fmt.append(entry)
        self.log("%s 走：%s（%s）" % ("红" if side == "r" else "黑", entry["zh"], entry["coord"]))
        # #7 双时钟：把刚思考完的时段计入本行棋方，归属切到新行棋方
        self._clock_switch_to(self.game.turn)
        if self.game.is_over():
            self._clock_freeze()  # 终局停表（先于 save_state，避免存档残留运行中时钟）
        self.save_state()
        self.change_seq += 1  # 长轮询通知：局面已变化

        # 成功事件附带坐标串与吃子/将军信息（AI 据此直接确认落子，无需再拉 state）
        base = {"move": move, "from": self._sq_str(move[0], move[1]),
                "to": self._sq_str(move[2], move[3]),
                "coord": entry["coord"], "captured": entry["captured"],
                "captured_piece": entry["captured_piece"], "check": entry["check"]}
        if self.game.is_over():
            self.log("终局：" + self.game.result_text())
            return {"event": "over", "result": self.game.result_text(), **base}
        return {"event": "ok", **base}

    @staticmethod
    def _sq_str(r, c):
        """内部坐标 → 坐标串（"c2"）。"""
        return "abcdefghi"[c] + str(r + 1)

    def _is_last_move_resend(self, side, text, from_, to_):
        """判断提交是否与本人最近一手完全一致（网络重发同一走法）。"""
        if not self.game.history or not self._history_fmt:
            return False
        last = self.game.history[-1]
        if last["side"] != side:
            return False
        last_coord = coord_str((last["from"][0], last["from"][1],
                                last["to"][0], last["to"][1]))
        if from_ is not None and to_ is not None:
            return "%s-%s" % (from_, to_) == last_coord
        first = (text or "").strip().splitlines()[0].strip() if (text or "").strip() else ""
        return first in (last_coord, self._history_fmt[-1]["zh"])

    def _already_accepted(self):
        """幂等提示：该走法此前已被接受（网络重发）。"""
        last = self._history_fmt[-1]
        return {"event": "already_accepted",
                "move": (last["from"][0], last["from"][1], last["to"][0], last["to"][1]),
                "from": last["coord"].split("-")[0], "to": last["coord"].split("-")[1],
                "zh": last["zh"], "coord": last["coord"]}

    def _parse_move_input(self, text, from_, to_):
        """把提交内容解析为一步合法走法，返回 (move, None, None) 或 (None, reason, code)。"""
        if from_ is not None or to_ is not None:
            return self._parse_structured(from_, to_)
        text = (text or "").strip()
        if not text:
            return None, "未收到走法（text 与 from/to 至少提供其一）", "MISSING_MOVE"
        return parse_move(self.game.board, self.game.turn, text)

    def _parse_structured(self, from_, to_):
        """结构化坐标（"c2"/"c6"）→ 合法走法元组，失败返回 (None, 具体原因, 错误码)。"""
        try:
            r1, c1 = self._parse_square(from_)
            r2, c2 = self._parse_square(to_)
        except ValueError as e:
            # 坐标格式 vs 越界：分两种码，便于客户端区分
            msg = str(e)
            code = "OUT_OF_BOUNDS" if "越界" in msg else "BAD_FORMAT"
            return None, msg, code
        move = (r1, c1, r2, c2)
        if move not in self.game.board.legal_moves(self.game.turn):
            reason, code = self.game.board.illegal_info(self.game.turn, move)
            return None, reason, code
        return move, None, None

    @staticmethod
    def _parse_square(sq):
        """"c2" / "h10" → (row, col)（行 1~10 → 0~9，列 a~i → 0~8）。"""
        if not isinstance(sq, str) or len(sq) not in (2, 3):
            raise ValueError("坐标格式应为列字母 + 行数字（1~10），如 c2 或 h10")
        col_ch, row_part = sq[0], sq[1:]
        if col_ch.lower() not in "abcdefghi" or not row_part.isdigit():
            raise ValueError("坐标格式应为列字母 + 行数字（1~10），如 c2 或 h10")
        c = ord(col_ch.lower()) - ord("a")
        r = int(row_part) - 1
        if not (0 <= r < 10 and 0 <= c < 9):
            raise ValueError("坐标越界：列 a~i，行 1~10")
        return r, c

    def _structured_hint(self, from_, to_):
        """结构化输入（即便不合法）→ 用于重复判定的走法元组；无法解析返回 None。"""
        if not from_ or not to_:
            return None
        try:
            r1, c1 = self._parse_square(from_)
            r2, c2 = self._parse_square(to_)
        except ValueError:
            return None
        return (r1, c1, r2, c2)

    def _is_stale_duplicate(self, side, text, move_hint=None):
        """判断提交是否为近期已落子完全相同的走法 → 视为残留行，不算重试。

        只在「解析失败」分支前调用：返回 True 的唯一代价是不燃烧重试次数，
        绝不拦截任何合法走法。
        """
        first = None
        if text and text.strip():
            first = text.strip().splitlines()[0].strip()
        elif move_hint is not None:
            first = coord_str(move_hint)
        if not first:
            return False
        for e in self.game.history[-4:]:
            m = (e["from"][0], e["from"][1], e["to"][0], e["to"][1])
            if coord_str(m) == first:
                return True
        return False

    def _invalid(self, side, reason, code=None):
        self.retry_counts[side] += 1
        if self.retry_counts[side] > self.retry_limit:
            self.paused = True
            self.pause_reason = ("%s 方连续 %d 次走法无效（%s），已暂停，等待人工介入。"
                                 % ("红" if side == "r" else "黑", self.retry_limit, reason))
            self._clock_freeze()  # 暂停等待人工 → 计时同步冻结
            self.log("暂停：" + self.pause_reason)
            self.save_state()
            self.change_seq += 1
            return {"event": "paused", "reason": self.pause_reason}
        self.log("%s 走法无效：%s（第%d次重试）"
                 % ("红" if side == "r" else "黑", reason, self.retry_counts[side]))
        self.change_seq += 1
        return {"event": "retry", "reason": reason, "code": code,
                "attempt": self.retry_counts[side],
                "remaining": max(0, self.retry_limit - self.retry_counts[side])}

    def pause(self, reason="用户手动暂停"):
        """手动暂停对局（停止处理走法，等待恢复）。返回是否生效。"""
        if self.game.is_over() or self.paused:
            return False
        self.paused = True
        self.pause_reason = reason
        self._clock_freeze()  # 暂停 → 对局计时冻结
        self.log("已暂停：" + reason)
        self.save_state()
        self.change_seq += 1
        return True

    def resume(self):
        """恢复对局。返回是否生效。"""
        if not self.paused:
            return False
        self.paused = False
        self.pause_reason = None
        # 关键修复：恢复后清空双方重试计数，避免把暂停前的无效计数/残留提交
        # 继续累计，导致恢复后立刻再次暂停
        self.retry_counts = {"r": 0, "b": 0}
        self._clock_start()  # 恢复 → 计时续走
        self.log("已恢复对局")
        self.save_state()
        self.change_seq += 1
        return True

    # ---------------- 状态/持久化 ----------------

    def state_dict(self, trim=False, ascii_only=False, flip=False):
        """对局状态 JSON。

        trim=False（默认）：网页全量视图——board 数组、全量棋谱、日志、参赛提示词、
        计时字段、win_rate/captured（前端渲染依赖这些）。
        trim=True（?trim=1）：agent 精简视图——决策所需小字段（文本棋盘 + FEN、轮次、
        状态、最近 10 手、双方用时、seq），载荷恒定不随对局增长。
        ascii_only（?ascii=1）：recent_history 去掉中文只回坐标，全载荷纯 ASCII。
        flip（?flip=1）：board_ascii/fen 按黑方视角（行列镜像）输出。
        """
        status = "over" if self.game.is_over() else ("paused" if self.paused else "playing")
        common = {
            "status": status,
            "turn": self.game.turn,
            "result": self.game.result_text(),
            "reason": self.game.reason,
            "retry_counts": self.retry_counts,
            "pause_reason": self.pause_reason,
            "seq": self.change_seq,          # 长轮询通知用
            "clock": self._side_clock(),     # 双方累计用时（秒）
            "piece_legend": PIECE_LEGEND,    # 棋子字母→名称映射（纯 ASCII）
        }
        if trim:
            board = self.game.board.mirror() if flip else self.game.board
            side_ch = "w" if self.game.turn == "r" else "b"
            fen = "%s %s - - %d %d" % (board.to_fen(), side_ch,
                                       self.game.halfmove_clock,
                                       len(self.game.history) // 2 + 1)
            recent = self._history_fmt[-10:]
            if ascii_only:
                rh = [{"side": e["side"], "coord": e["coord"]} for e in recent]
            else:
                rh = [{"side": e["side"], "zh": e["zh"], "coord": e["coord"]}
                      for e in recent]
            common.update({
                "board": [list(row) for row in board.grid],  # 结构化棋盘数组（flip 时已镜像）
                "board_ascii": board.to_ascii(),
                "fen": fen,
                "in_check": self.game.in_check(),
                "recent_history": rh,
            })
            return common
        common.update({
            "board": [list(row) for row in self.game.board.grid],
            "history": self._history_fmt,
            "logs": self.log_lines[-200:],
            "log_seq": len(self.log_lines),  # 单调递增，前端据此判断是否有新日志（防200条冻结）
            "agent_prompts": {               # 参赛提示词：网页复制/下载的就是它
                "r": render_agent_prompt("r", self.base_url),
                "b": render_agent_prompt("b", self.base_url),
            },
            "game_started": self.game_started,    # 当前计时段起点（墙钟，秒）
            "clock_elapsed": self.clock_elapsed,  # 已累计对局用时（不含暂停，秒）
            "clock_running": self.clock_running,  # 计时是否进行中（暂停/终局为 False）
            "halfmove_clock": self.game.halfmove_clock,
            "win_rate": win_rate(self.game),      # 观战胜率（期望分口径，和为100）
            "captured": captured_stats(self.game),  # 各侧吃到的对方棋子码
        })
        return common

    def _fen(self):
        """当前局面的完整 FEN（含轮到方 w/b、半回合数、回合数）。"""
        side_ch = "w" if self.game.turn == "r" else "b"
        return "%s %s - - %d %d" % (self.game.board.to_fen(), side_ch,
                                    self.game.halfmove_clock,
                                    len(self.game.history) // 2 + 1)

    def pgn(self):
        """全谱 PGN 文本（FEN 头 + 坐标着法 + 结果），供赛后复盘/导入。"""
        result = {"r": "1-0", "b": "0-1", "draw": "1/2-1/2"}.get(self.game.result, "*")
        lines = [
            '[Event "Xiangqi Arena"]',
            '[Site "Local"]',
            '[Date "%s"]' % time.strftime("%Y.%m.%d"),
            '[Variant "Xiangqi"]',
            '[Result "%s"]' % result,
            '[FEN "%s"]' % self._fen(),
            "",
        ]
        moves = [e["coord"] for e in self._history_fmt]
        if not moves:
            return "\n".join(lines) + "*\n"
        ply = []
        for i in range(0, len(moves), 2):
            s = "%d. %s" % (i // 2 + 1, moves[i])
            if i + 1 < len(moves):
                s += " " + moves[i + 1]
            ply.append(s)
        return "\n".join(lines) + " ".join(ply) + " " + result + "\n"

    def game_export(self):
        """完整对局 JSON（复盘用）：状态、全谱、当前 FEN、双方用时。"""
        return {
            "status": "over" if self.game.is_over()
            else ("paused" if self.paused else "playing"),
            "result": self.game.result,
            "result_text": self.game.result_text(),
            "reason": self.game.reason,
            "turn": self.game.turn,
            "fen": self._fen(),
            "history": self._history_fmt,
            "clock": self._side_clock(),
        }

    def save_state(self):
        in_flight = (time.time() - self.game_started) if self.clock_running else 0.0
        data = {
            "game": self.game.to_dict(),
            "meta": {
                "retry_counts": self.retry_counts,
                "paused": self.paused,
                "pause_reason": self.pause_reason,
                # 运行中存档：把在途计时段一并计入，恢复后计时段自"此刻"重算——
                # 停机/暂停时长都不计入对局用时（跨重启延续累计值）
                "clock_elapsed": self.clock_elapsed + in_flight,
                "clock_running": self.clock_running,
                "game_started": self.game_started,
                "side_elapsed": {s: self.side_elapsed[s]
                                 + (in_flight if self.clock_side == s else 0.0)
                                 for s in ("r", "b")},
                "clock_side": self.clock_side,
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
            # 双方各自累计用时（含存档时在途段）与计时段归属方
            saved_side = meta.get("side_elapsed", {})
            loop.side_elapsed = {"r": float(saved_side.get("r", 0.0) or 0.0),
                                 "b": float(saved_side.get("b", 0.0) or 0.0)}
            loop.clock_side = meta.get("clock_side", loop.game.turn)
            if loop.clock_side not in ("r", "b"):
                loop.clock_side = loop.game.turn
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
        self.change_seq += 1
        return True

    def reset(self, swap=False):
        """开新局。swap=True 表示"交换先后手"：由你把红/黑参赛提示词对调发给两个 AI。"""
        self.game = Game()
        self._history_fmt = []
        self.retry_counts = {"r": 0, "b": 0}
        self.paused = False
        self.pause_reason = None
        self.clock_elapsed = 0.0   # 新局计时归零
        self.clock_running = True
        self.game_started = time.time()  # 新局计时从此刻起
        self.side_elapsed = {"r": 0.0, "b": 0.0}  # 双方用时归零
        self.clock_side = self.game.turn
        if swap:
            self.log("已开启新局（交换先后手：请把红方/黑方参赛提示词对调发给两个 AI）")
        else:
            self.log("已开启新局")
        self.save_state()
        self.change_seq += 1
