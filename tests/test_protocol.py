"""T03 对局循环测试：HTTP API 协议 + 全自动轮转。"""

import json
import os
import random
import tempfile
import unittest

from xiangqi.protocol import GameLoop, render_agent_prompt
from xiangqi.notation import coord_str
from xiangqi.rules import Board
from xiangqi.game import Game


def B(*rows):
    return Board(list(reversed([list(r) for r in rows])))


def _fake_time(fn):
    """确定性假时钟：把 xiangqi.protocol.time.time 固定到 state["t"]。"""
    import xiangqi.protocol as proto
    real = proto.time.time
    state = {"t": 1000.0}
    proto.time.time = lambda: state["t"]
    try:
        return fn(state)
    finally:
        proto.time.time = real


def sq(move):
    """走法元组 → (from, to) 坐标字符串（如 "c2"、"c6"）。"""
    r1, c1, r2, c2 = move
    return ("abcdefghi"[c1] + str(r1 + 1), "abcdefghi"[c2] + str(r2 + 1))


def submit_legal(loop, rng):
    """脚本 AI：随机选一步合法走法并提交（text 格式）。"""
    return loop.submit_move(loop.game.turn, text=coord_str(rng.choice(loop.game.legal_moves())))


class TestSubmit(unittest.TestCase):
    def _loop(self, **kw):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return GameLoop(td.name, **kw)

    def test_ok_rotates_to_other_side(self):
        loop = self._loop()
        first = coord_str(loop.game.legal_moves()[0])
        ev = loop.submit_move("r", text=first)
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(loop.game.turn, "b")
        self.assertTrue(os.path.exists(os.path.join(loop.game_dir, "state.json")))

    def test_side_mismatch_returns_wrong_turn(self):
        loop = self._loop()
        ev = loop.submit_move("b", text="h10-g8")  # 当前轮到红
        self.assertEqual(ev["event"], "wrong_turn")
        self.assertEqual(ev["turn"], "r")
        self.assertEqual(loop.game.turn, "r")
        self.assertEqual(len(loop.game.history), 0)

    def test_side_omitted_uses_current_turn(self):
        # 网页手动输入不带 side → 按当前轮次处理（向后兼容）
        loop = self._loop()
        first = coord_str(loop.game.legal_moves()[0])
        ev = loop.submit_move(None, text=first)
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(loop.game.turn, "b")

    def test_structured_from_to_ok(self):
        loop = self._loop()
        f, t = sq(loop.game.legal_moves()[0])
        ev = loop.submit_move("r", from_=f, to_=t)
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(loop.game.turn, "b")

    def test_structured_illegal_move_retries(self):
        loop = self._loop()
        ev = loop.submit_move("r", from_="e1", to_="e4")  # 帅不能出宫
        self.assertEqual(ev["event"], "retry")
        self.assertEqual(loop.retry_counts["r"], 1)
        self.assertEqual(loop.game.turn, "r")

    def test_structured_malformed_square_retries(self):
        loop = self._loop()
        ev = loop.submit_move("r", from_="z9", to_="c6")  # 列越界
        self.assertEqual(ev["event"], "retry")
        self.assertIn("坐标", ev["reason"])
        ev2 = loop.submit_move("r", from_="c", to_="c6")  # 长度不对
        self.assertEqual(ev2["event"], "retry")
        ev3 = loop.submit_move("r", from_="c11", to_="c6")  # 行越界
        self.assertEqual(ev3["event"], "retry")
        self.assertEqual(loop.retry_counts["r"], 3)

    def test_structured_row_ten_square_ok(self):
        # 第 10 行（黑方底线）坐标为 3 字符（如 h10），必须可解析
        loop = self._loop()
        ev = loop.submit_move("r", text="h3-e3")  # 红炮平中，轮到黑
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(loop.game.turn, "b")
        f, t = sq(loop.game.legal_moves()[0])     # 黑方合法走法（含行 10）
        ev = loop.submit_move("b", from_=f, to_=t)
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(loop.game.turn, "r")

    def test_illegal_move_retries(self):
        loop = self._loop()
        ev = loop.submit_move("r", text="e1-e4")  # 帅不能出宫
        self.assertEqual(ev["event"], "retry")
        self.assertEqual(loop.retry_counts["r"], 1)
        self.assertEqual(loop.game.turn, "r")

    def test_retry_limit_pauses(self):
        loop = self._loop(retry_limit=2)
        for _ in range(3):
            ev = loop.submit_move("r", text="完全无法解析")
            self.assertIsNotNone(ev)
        self.assertTrue(loop.paused)
        self.assertEqual(loop.state_dict()["status"], "paused")

    def test_move_after_over_rejected(self):
        loop = self._loop()
        rng = random.Random(1)
        guard = 0
        while not loop.game.is_over() and not loop.paused and guard < 600:
            submit_legal(loop, rng)
            guard += 1
        self.assertTrue(loop.game.is_over() or loop.paused)
        ev = loop.submit_move(loop.game.turn, text="e1-e4")
        self.assertIn(ev["event"], ("over", "paused"))

    def test_stale_duplicate_ignored_without_burning_retry(self):
        # 事故回放：AI 把已经落子的走法（h3-e3 后 h3 已无炮）再次提交，
        # 服务器应识别为残留重复 → 不消耗重试次数。
        loop = self._loop()
        ev = loop.submit_move("r", text="h3-e3")
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(loop.game.turn, "b")
        # 黑方走一步合法棋，回合回到红方
        ev = loop.submit_move("b", text=coord_str(loop.game.legal_moves()[0]))
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(loop.game.turn, "r")
        ev = loop.submit_move("r", text="h3-e3")  # 炮已不在 h3 → 解析失败分支
        self.assertEqual(ev["event"], "retry")
        self.assertEqual(loop.retry_counts["r"], 0)  # 关键：不消耗重试
        self.assertFalse(loop.paused)

    def test_structured_stale_duplicate_ignored_without_burning_retry(self):
        loop = self._loop()
        f, t = sq(loop.game.legal_moves()[0])
        ev = loop.submit_move("r", from_=f, to_=t)
        self.assertEqual(ev["event"], "ok")
        bf, bt = sq(loop.game.legal_moves()[0])
        ev = loop.submit_move("b", from_=bf, to_=bt)
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(loop.game.turn, "r")
        # 重复提交已落子的结构化走法（现在不再合法）→ 不消耗重试
        ev = loop.submit_move("r", from_=f, to_=t)
        self.assertEqual(ev["event"], "retry")
        self.assertEqual(loop.retry_counts["r"], 0)

    def test_resume_resets_retry_counts(self):
        # 回归回放：暂停恢复后不应延续重试计数，否则 AI 一恢复就立刻再超限暂停
        loop = self._loop(retry_limit=2)
        loop.submit_move("r", text="完全无法解析")
        self.assertEqual(loop.retry_counts["r"], 1)
        loop.pause()
        loop.retry_counts["r"] = 2  # 模拟暂停前已到极限
        self.assertTrue(loop.resume())
        self.assertEqual(loop.retry_counts, {"r": 0, "b": 0})
        ev = loop.submit_move("r", text="完全无法解析")
        self.assertEqual(ev["event"], "retry")  # 重新获得完整重试额度
        self.assertEqual(loop.retry_counts["r"], 1)


class TestPersistence(unittest.TestCase):
    def test_save_load_resume(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.submit_move("r", text=coord_str(loop.game.legal_moves()[0]))
            loop.submit_move("b", text=coord_str(loop.game.legal_moves()[0]))

            loop2 = GameLoop.from_dir(td)
            self.assertEqual(loop2.game.turn, loop.game.turn)
            self.assertEqual(loop2.game.board, loop.game.board)
            self.assertEqual(loop2.game.history, loop.game.history)

            nxt = coord_str(loop2.game.legal_moves()[0])
            ev = loop2.submit_move(loop2.game.turn, text=nxt)
            self.assertEqual(ev["event"], "ok")

    def test_from_dir_no_state_new_game(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop.from_dir(td)
            self.assertEqual(loop.game.turn, "r")
            self.assertEqual(len(loop.game.history), 0)


class TestReset(unittest.TestCase):
    def test_reset_swap_starts_new_game(self):
        # 新语义：颜色绑定在 side 参数；"交换先后手" = 把红/黑参赛提示词对调发给两个 AI
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.submit_move("r", text=coord_str(loop.game.legal_moves()[0]))
            loop.reset(swap=True)
            self.assertEqual(loop.game.turn, "r")
            self.assertEqual(len(loop.game.history), 0)
            self.assertTrue(any("交换先后手" in l for l in loop.log_lines))

    def test_reset_same_sides(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.submit_move("r", text=coord_str(loop.game.legal_moves()[0]))
            loop.reset(swap=False)
            self.assertEqual(len(loop.game.history), 0)
            self.assertEqual(loop.game.turn, "r")


class TestS1RetryShadow(unittest.TestCase):
    def test_illegal_then_legal_recovers(self):
        # S1 回归：先提交非法走法 → retry 事件不回显旧坐标 → 后续合法走法可被接受
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        ev = loop.submit_move("r", text="e1-e4")
        self.assertEqual(ev["event"], "retry")
        self.assertNotIn("e1-e4", ev["reason"])  # 不回显坏坐标
        ev2 = loop.submit_move("r", text="h3-e3")
        self.assertEqual(ev2["event"], "ok")
        self.assertEqual(len(loop.game.history), 1)


class TestAgentPrompt(unittest.TestCase):
    def test_red_agent_prompt_fields(self):
        p = render_agent_prompt("r", "http://127.0.0.1:9999")
        self.assertIn("红方", p)
        self.assertIn("http://127.0.0.1:9999", p)
        self.assertIn("/api/state", p)
        self.assertIn("/api/move", p)
        self.assertIn('"side": "r"', p)
        self.assertIn('"from"', p)
        self.assertIn('"to"', p)
        self.assertIn("h3-e3", p)
        # 不再教 AI 读写文件
        for kw in ("red.md", "black.md", ">>", "AppendAllText", "追加"):
            self.assertNotIn(kw, p)
        # 不让 AI 自己找地址
        for kw in ("自行", "查找", "搜索", "定位"):
            self.assertNotIn(kw, p)

    def test_black_agent_prompt_fields(self):
        p = render_agent_prompt("b", "http://127.0.0.1:8000")
        self.assertIn("黑方", p)
        self.assertIn('"side": "b"', p)
        self.assertIn("h10-g8", p)
        self.assertIn("小写字母", p)

    def test_prompt_mentions_events_and_retry(self):
        p = render_agent_prompt("r", "http://127.0.0.1:8000")
        for kw in ("wrong_turn", "retry", "paused", "over", "ok",
                   "连续 5 次无效", "超时"):
            self.assertIn(kw, p)

    def test_prompt_forbids_scripting(self):
        # 正式棋力比赛：必须用自身实力，禁止写脚本/外部引擎
        for side in ("r", "b"):
            p = render_agent_prompt(side, "http://127.0.0.1:8000")
            self.assertIn("自身", p)
            self.assertIn("严禁", p)
            self.assertIn("脚本", p)
            self.assertIn("外部引擎", p)

    def test_prompt_covers_feedback_fixes(self):
        # 真实对局反馈的改进点：长轮询通知/Windows调用/黑方列号/不可达/具体原因/幂等
        p = render_agent_prompt("r", "http://127.0.0.1:8000")
        for kw in ("/api/notify", "changed", "timeout=120", "120 秒超时",
                   "timed_out", "seq", "连续 3 次超时", "从不斜吃",
                   "直接用响应里的 seq", "trim=1", "ascii=1", "flip=1",
                   "curl.exe", "Invoke-RestMethod", "服务器不可达", "己方右侧",
                   "board_ascii", "board", "fen", "piece_legend", "in_check",
                   "recent_history", "already_accepted", "remaining",
                   "captured_piece", "将帅对脸", "FLYING_GENERAL", "ROOK_BLOCKED",
                   "h/i"):
            self.assertIn(kw, p)

    def test_base_url_is_dynamic(self):
        # 换端口 → URL 跟着变（项目换端口重启后不炸）
        p1 = render_agent_prompt("r", "http://127.0.0.1:8000")
        p2 = render_agent_prompt("r", "http://127.0.0.1:8321")
        self.assertIn("http://127.0.0.1:8000", p1)
        self.assertIn("http://127.0.0.1:8321", p2)
        self.assertNotIn("http://127.0.0.1:8000", p2)


class TestStateExtras(unittest.TestCase):
    def test_state_dict_has_agent_prompts_game_started_log_seq(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        st = loop.state_dict()
        self.assertIn("红方", st["agent_prompts"]["r"])
        self.assertIn("黑方", st["agent_prompts"]["b"])
        self.assertIn("game_started", st)  # 单纯整体计时起点
        self.assertIn("log_seq", st)
        loop.submit_move("r", text="h3-e3")
        self.assertEqual(len(loop.game.history), 1)


class TestTrimView(unittest.TestCase):
    """?trim=1 精简视图：agent 每轮只拿最小状态，载荷恒定不随对局增长。"""

    def _loop(self, **kw):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        return GameLoop(td.name, **kw)

    def test_trim_view_is_minimal(self):
        loop = self._loop()
        for _ in range(3):
            loop.submit_move(loop.game.turn, text=coord_str(loop.game.legal_moves()[0]))
        st = loop.state_dict(trim=True)
        # 精简视图不含网页字段（board 数组属 agent 结构化读盘字段，保留）
        for k in ("history", "logs", "log_seq", "agent_prompts",
                  "game_started", "clock_elapsed", "clock_running", "halfmove_clock",
                  "win_rate", "captured"):
            self.assertNotIn(k, st)
        # 含决策所需字段
        for k in ("status", "turn", "board", "board_ascii", "fen", "in_check",
                  "recent_history", "retry_counts", "pause_reason", "result", "seq"):
            self.assertIn(k, st)
        # 结构化数组 / 文本棋盘 / FEN 均为同一局面
        self.assertEqual(Board(st["board"]), Board.from_ascii(st["board_ascii"]))
        self.assertEqual(Board.from_fen(st["fen"]), loop.game.board)

    def test_recent_history_trimmed_and_compact(self):
        loop = self._loop()
        rng = random.Random(3)
        for _ in range(12):
            loop.submit_move(loop.game.turn, text=coord_str(
                rng.choice(loop.game.legal_moves())))
        st = loop.state_dict(trim=True)
        # 只截最近 10 手，且字段精简（仅 side/zh/coord）
        self.assertEqual(len(st["recent_history"]), 10)
        for e in st["recent_history"]:
            self.assertEqual(set(e.keys()), {"side", "zh", "coord"})
        # 与全量视图的最近 10 手一致
        full = loop.state_dict()
        self.assertEqual(st["recent_history"],
                         [{"side": e["side"], "zh": e["zh"], "coord": e["coord"]}
                          for e in full["history"][-10:]])

    def test_trim_in_check_detects_check(self):
        # 黑车在 e 列正对红帅（中间无子）→ 红方被将军
        g = Game(board=B(
            "....k....",   # 9 黑王(9,4)
            ".........",
            ".........",
            ".........",
            "....r....",   # 5 黑车(5,4) 直对红帅
            ".........",
            ".........",
            ".........",
            ".........",
            "....K....",   # 0 红帅(0,4)
        ), turn="r")
        loop = self._loop(game=g)
        st = loop.state_dict(trim=True)
        self.assertTrue(st["in_check"])

    def test_web_view_unchanged(self):
        loop = self._loop()
        loop.submit_move("r", text=coord_str(loop.game.legal_moves()[0]))
        st = loop.state_dict()
        for k in ("board", "history", "logs", "log_seq", "agent_prompts",
                  "game_started", "clock_elapsed", "clock_running", "halfmove_clock"):
            self.assertIn(k, st)
        self.assertIsInstance(st["board"], list)


class TestIllegalReasons(unittest.TestCase):
    """#2：非法走法返回具体原因（蹩马腿/塞象眼/炮架/未过河/出九宫/未应将）。"""

    def _submit(self, board, turn, text):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name, game=Game(board=board, turn=turn))
        return loop.submit_move(turn, text=text)

    def test_horse_leg_blocked(self):
        # 初始局面：红马 h1→f2，腿位 (0,6) 是相 → 蹩马腿
        ev = self._submit(Board(), "r", "h1-f2")
        self.assertEqual(ev["event"], "retry")
        self.assertIn("蹩马腿", ev["reason"])

    def test_elephant_eye_blocked(self):
        # 红相 e3→g5，象眼 (3,5) 被黑卒塞住 → 塞象眼
        board = B(
            "....k....",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".....p...",   # (3,5) 象眼被塞
            "....E....",   # (2,4) 红相
            ".........",
            "....K....",
        )
        ev = self._submit(board, "r", "e3-g5")
        self.assertIn("塞象眼", ev["reason"])

    def test_cannon_capture_needs_screen(self):
        # 初始局面：红炮 b3→b8 吃黑炮，中间无炮架 → 炮吃子必须隔一个炮架
        ev = self._submit(Board(), "r", "b3-b8")
        self.assertIn("炮架", ev["reason"])

    def test_pawn_sideways_before_river(self):
        # 初始局面：红兵 a4 未过河横走 a4-b4 → 未过河不能横走
        ev = self._submit(Board(), "r", "a4-b4")
        self.assertIn("未过河", ev["reason"])

    def test_king_leaves_palace(self):
        # 红帅 e1→c1 出九宫（c1 无子挡路）→ 帅/将不能出九宫
        board = B(
            "....k....",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            "....K....",
        )
        ev = self._submit(board, "r", "e1-c1")
        self.assertIn("出九宫", ev["reason"])

    def test_not_responding_to_check(self):
        # 黑车 e6 直将红帅 e1，红走兵 a4-a5 不应将 → 未应将
        board = B(
            "....k....",
            ".........",
            ".........",
            ".........",
            "....r....",   # (5,4) 黑车
            ".........",
            "P........",   # (3,0) 红兵
            ".........",
            ".........",
            "....K....",   # (0,4) 红帅
        )
        ev = self._submit(board, "r", "a4-a5")
        self.assertIn("未应将", ev["reason"])

    def test_structured_gets_specific_reason(self):
        # 结构化提交同样返回具体原因
        board = B(
            "....k....",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            "....K....",
        )
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name, game=Game(board=board, turn="r"))
        ev = loop.submit_move("r", from_="e1", to_="c1")
        self.assertEqual(ev["event"], "retry")
        self.assertIn("出九宫", ev["reason"])

    def test_retry_event_has_code_structured(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        ev = loop.submit_move("r", from_="e1", to_="c2")  # 帅出九宫（c2 空且不在宫内）
        self.assertEqual(ev["event"], "retry")
        self.assertIn("出九宫", ev["reason"])
        self.assertEqual(ev["code"], "KING_PALACE")

    def test_retry_event_has_code_text(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        ev = loop.submit_move("r", text="h1-f2")  # 蹩马腿
        self.assertEqual(ev["event"], "retry")
        self.assertIn("蹩马腿", ev["reason"])
        self.assertEqual(ev["code"], "HORSE_LEG")

    def test_flying_general_retry_reason(self):
        # 黑炮 e8 挡在 e 列；黑把炮平出 e 列 → 将帅对脸（专属原因，非"被将军"）
        board = B(
            "....k....",   # 9 黑将 (9,4)
            ".........",   # 8
            "....c....",   # 7 黑炮 (7,4)
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            "....K....",   # 0 红帅 (0,4)
        )
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name, game=Game(board=board, turn="b"))
        ev = loop.submit_move("b", text="e8-f8")
        self.assertEqual(ev["event"], "retry")
        self.assertIn("对脸", ev["reason"])
        self.assertEqual(ev["code"], "FLYING_GENERAL")


class TestFen(unittest.TestCase):
    """#3：/api/state 增加 FEN 结构化棋盘（与 board_ascii 并存）。"""

    def test_initial_fen(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        st = loop.state_dict(trim=True)
        self.assertEqual(
            st["fen"].split()[0],
            "rheakaehr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RHEAKAEHR")
        self.assertEqual(st["fen"].split()[1], "w")  # 红先行

    def test_fen_roundtrip(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        loop.submit_move("r", text="h3-e3")
        st = loop.state_dict(trim=True)
        self.assertEqual(Board.from_fen(st["fen"]).to_fen(), st["fen"].split()[0])


class TestAsciiMode(unittest.TestCase):
    """#4：?ascii=1 全 ASCII 输出（recent_history 去中文，防 GBK 截断）。"""

    def test_ascii_mode_drops_chinese(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        loop.submit_move("r", text="h3-e3")
        st = loop.state_dict(trim=True, ascii_only=True)
        body = json.dumps(st, ensure_ascii=False)
        for ch in body:
            self.assertLess(ord(ch), 128)
        self.assertIn("coord", st["recent_history"][0])
        self.assertNotIn("zh", st["recent_history"][0])


class TestPieceLegend(unittest.TestCase):
    """T04：/api/state 附 piece_legend（字母→名称，纯 ASCII，读盘对照用）。"""

    def test_trim_and_full_view_have_legend(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        for st in (loop.state_dict(), loop.state_dict(trim=True)):
            legend = st["piece_legend"]
            self.assertEqual(legend["R"], "red rook")
            self.assertEqual(legend["H"], "red horse")
            self.assertEqual(legend["c"], "black cannon")
            self.assertEqual(legend["p"], "black pawn")

    def test_legend_is_pure_ascii(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        st = loop.state_dict(trim=True, ascii_only=True)
        self.assertEqual(st["piece_legend"]["K"], "red king")
        body = json.dumps(st, ensure_ascii=False)
        self.assertTrue(all(ord(ch) < 128 for ch in body))


class TestSideClock(unittest.TestCase):
    """#7：双时钟——双方各自累计用时，暂停冻结、恢复续走。"""

    def test_side_clock_accumulates_per_side(self):
        def run(state):
            with tempfile.TemporaryDirectory() as td:
                loop = GameLoop(td)
                state["t"] = 1010.0          # 红方思考 10s
                loop.submit_move("r", text=coord_str(loop.game.legal_moves()[0]))
                c = loop.state_dict(trim=True)["clock"]
                self.assertAlmostEqual(c["r"], 10.0)
                self.assertAlmostEqual(c["b"], 0.0)
                state["t"] = 1025.0          # 黑方思考 15s
                loop.submit_move("b", text=coord_str(loop.game.legal_moves()[0]))
                c = loop.state_dict(trim=True)["clock"]
                self.assertAlmostEqual(c["r"], 10.0)
                self.assertAlmostEqual(c["b"], 15.0)
        _fake_time(run)

    def test_side_clock_freeze_on_pause(self):
        def run(state):
            with tempfile.TemporaryDirectory() as td:
                loop = GameLoop(td)
                state["t"] = 1005.0
                loop.pause()
                c = loop.state_dict(trim=True)["clock"]
                self.assertAlmostEqual(c["r"], 5.0)
                state["t"] = 1020.0          # 暂停期间不再增长
                c = loop.state_dict(trim=True)["clock"]
                self.assertAlmostEqual(c["r"], 5.0)
        _fake_time(run)

    def test_side_clock_persists_across_restart(self):
        def run(state):
            with tempfile.TemporaryDirectory() as td:
                loop = GameLoop(td)
                state["t"] = 1010.0
                loop.submit_move("r", text=coord_str(loop.game.legal_moves()[0]))
                loop.save_state()
                loop2 = GameLoop.from_dir(td)
                c = loop2.state_dict(trim=True)["clock"]
                self.assertAlmostEqual(c["r"], 10.0)
                self.assertAlmostEqual(c["b"], 0.0)
        _fake_time(run)


class TestMoveResponse(unittest.TestCase):
    """#6 remaining / #8 from-to / #10 already_accepted。"""

    def test_ok_event_has_from_to_and_seq(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        ev = loop.submit_move("r", text="h3-e3")
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(ev["from"], "h3")
        self.assertEqual(ev["to"], "e3")
        # 响应带最新 seq：走子后可直接发 notify，不必再拉 state
        self.assertEqual(ev["seq"], loop.state_dict(trim=True)["seq"])

    def test_ok_event_has_coord_and_capture_info(self):
        # 红车 a5 吃黑卒 a4 → ok 事件直接带 coord/吃子信息（AI 无需再拉 state 确认）
        board = B(
            "...k.....",   # (9,3) 黑王
            ".........",
            ".........",
            ".........",
            ".........",
            "R........",   # (4,0) 红车
            "p........",   # (3,0) 黑卒
            ".........",
            ".........",
            "....K....",
        )
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name, game=Game(board=board, turn="r"))
        ev = loop.submit_move("r", text="a5-a4")
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(ev["coord"], "a5-a4")
        self.assertEqual(ev["from"], "a5")
        self.assertEqual(ev["to"], "a4")
        self.assertTrue(ev["captured"])
        self.assertEqual(ev["captured_piece"], "p")
        self.assertIn("check", ev)

    def test_ok_event_coord_equals_history(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        ev = loop.submit_move("r", text="h3-e3")
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(ev["coord"], ev["from"] + "-" + ev["to"])
        self.assertFalse(ev["captured"])
        self.assertIsNone(ev["captured_piece"])

    def test_retry_event_has_remaining(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name, retry_limit=5)
        ev = loop.submit_move("r", text="e1-e4")
        self.assertEqual(ev["event"], "retry")
        self.assertEqual(ev["attempt"], 1)
        self.assertEqual(ev["remaining"], 4)

    def test_resend_same_move_already_accepted(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        ev = loop.submit_move("r", text="h3-e3")
        self.assertEqual(ev["event"], "ok")
        # 已轮转到黑；红重发同一走法（文本/结构化）→ 幂等提示
        ev = loop.submit_move("r", text="h3-e3")
        self.assertEqual(ev["event"], "already_accepted")
        ev = loop.submit_move("r", from_="h3", to_="e3")
        self.assertEqual(ev["event"], "already_accepted")


class TestChangeSeq(unittest.TestCase):
    """长轮询：状态变更序号在走子/暂停等变化时递增。"""

    def test_seq_increments_on_changes(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        s0 = loop.state_dict(trim=True)["seq"]
        loop.submit_move("r", text="h3-e3")
        s1 = loop.state_dict(trim=True)["seq"]
        self.assertGreater(s1, s0)
        loop.pause()
        self.assertGreater(loop.state_dict(trim=True)["seq"], s1)


class TestFlip(unittest.TestCase):
    """#9：?flip=1 黑方视角（行列镜像）。"""

    def test_flip_mirrors_board_and_fen(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        loop.submit_move("r", text="h3-e3")
        st = loop.state_dict(trim=True)
        stf = loop.state_dict(trim=True, flip=True)
        b = Board.from_ascii(st["board_ascii"])
        self.assertEqual(stf["fen"].split()[0], b.mirror().to_fen())
        self.assertEqual(Board(stf["board"]), b.mirror())  # 结构化数组一并镜像
        self.assertNotEqual(stf["board_ascii"], st["board_ascii"])


class TestEval(unittest.TestCase):
    """观战胜率 + 吃子统计（web 视图字段）。"""

    def test_initial_win_rate_near_50(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        st = loop.state_dict()
        wr = st["win_rate"]
        self.assertAlmostEqual(wr["r"], 50.0, delta=3)  # 材料相等，仅 tempo 偏移
        self.assertAlmostEqual(wr["r"] + wr["b"], 100.0, delta=0.2)

    def test_material_advantage_raises_win_rate(self):
        # 红方多两马（+800cp）→ 红胜率显著高于黑
        board = B(
            "r...k...r",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".........",
            ".H.....H.",
            "R...K...R",
        )
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name, game=Game(board=board, turn="r"))
        st = loop.state_dict()
        self.assertGreater(st["win_rate"]["r"], 60)
        self.assertLess(st["win_rate"]["b"], 40)

    def test_captured_stats(self):
        # 红车 a5 吃黑卒 a4 → captured["r"] 记录该黑子
        board = B(
            "...k.....",   # (9,3) 黑王（避开与红王对脸）
            ".........",
            ".........",
            ".........",
            ".........",
            "R........",   # (4,0) 红车
            "p........",   # (3,0) 黑卒
            ".........",
            ".........",
            "....K....",
        )
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name, game=Game(board=board, turn="r"))
        ev = loop.submit_move("r", text="a5-a4")
        self.assertEqual(ev["event"], "ok")
        st = loop.state_dict()
        self.assertEqual(st["captured"]["r"], ["p"])
        self.assertEqual(st["captured"]["b"], [])
        # 落子产生日志 → log_seq 递增（前端据此判断新日志）
        self.assertGreaterEqual(loop.state_dict()["log_seq"], 1)


class TestManualPause(unittest.TestCase):
    def test_pause_and_resume(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            self.assertTrue(loop.pause())
            self.assertFalse(loop.pause())  # 已暂停，重复暂停无效
            self.assertTrue(loop.paused)
            self.assertEqual(loop.state_dict()["status"], "paused")
            # 暂停期间提交走法不应被处理
            ev = loop.submit_move("r", text="h3-e3")
            self.assertEqual(ev["event"], "paused")
            self.assertEqual(len(loop.game.history), 0)
            # 恢复后继续处理
            self.assertTrue(loop.resume())
            self.assertFalse(loop.paused)
            ev = loop.submit_move("r", text="h3-e3")
            self.assertEqual(ev["event"], "ok")
            self.assertEqual(len(loop.game.history), 1)

    def test_pause_persists_in_state(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.pause()
            loop2 = GameLoop.from_dir(td)
            self.assertTrue(loop2.paused)
            self.assertTrue(loop2.resume())

    def test_retry_limit_pauses_with_reason(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td, retry_limit=2)
            for _ in range(3):
                ev = loop.submit_move("r", text="完全无法解析")
                self.assertIsNotNone(ev)
            self.assertTrue(loop.paused)
            self.assertIn("等待人工介入", loop.pause_reason)
            self.assertEqual(loop.state_dict()["status"], "paused")


class TestClockPause(unittest.TestCase):
    """对局计时：暂停/终局冻结、恢复续走、跨重启延续（用假时钟做确定性断言）。"""

    def _fake_time(self, fn):
        import xiangqi.protocol as proto
        real = proto.time.time
        state = {"t": 1000.0}
        proto.time.time = lambda: state["t"]
        try:
            return fn(state)
        finally:
            proto.time.time = real

    def test_pause_freezes_and_resume_continues(self):
        def run(state):
            with tempfile.TemporaryDirectory() as td:
                loop = GameLoop(td)
                self.assertTrue(loop.clock_running)
                state["t"] = 1010.0          # 对局进行 10s
                self.assertTrue(loop.pause())
                st = loop.state_dict()
                self.assertFalse(st["clock_running"])
                self.assertAlmostEqual(st["clock_elapsed"], 10.0)
                state["t"] = 1020.0          # 暂停期间时间流逝不计入
                st = loop.state_dict()
                self.assertAlmostEqual(st["clock_elapsed"], 10.0)
                self.assertTrue(loop.resume())
                state["t"] = 1035.0
                st = loop.state_dict()
                self.assertTrue(st["clock_running"])
                self.assertAlmostEqual(st["game_started"], 1020.0)  # 计时段自恢复起算
                total = st["clock_elapsed"] + (state["t"] - st["game_started"])
                self.assertAlmostEqual(total, 25.0)  # 10（暂停前）+ 15（恢复后）
        self._fake_time(run)

    def test_clock_persists_across_restart(self):
        def run(state):
            with tempfile.TemporaryDirectory() as td:
                loop = GameLoop(td)
                state["t"] = 1010.0
                loop.pause()               # 冻结在 10s
                loop.save_state()
                loop2 = GameLoop.from_dir(td)
                self.assertFalse(loop2.clock_running)
                self.assertAlmostEqual(loop2.clock_elapsed, 10.0)
                state["t"] = 1020.0        # 暂停态跨重启后仍冻结，累计不变
                st = loop2.state_dict()
                self.assertAlmostEqual(st["clock_elapsed"], 10.0)
        self._fake_time(run)

    def test_running_clock_persists_elapsed_and_excludes_downtime(self):
        # 运行中存档：在途段计入 elapsed；恢复后段起点自"此刻"重算（停机时长不计入）
        def run(state):
            with tempfile.TemporaryDirectory() as td:
                loop = GameLoop(td)
                state["t"] = 1010.0      # 运行 10s
                loop.save_state()        # 在途 10s 一并计入存档
                state["t"] = 2020.0      # 停机 1010s（不计入对局用时）
                loop2 = GameLoop.from_dir(td)
                self.assertTrue(loop2.clock_running)
                self.assertAlmostEqual(loop2.clock_elapsed, 10.0)   # 运行时间保留
                self.assertAlmostEqual(loop2.game_started, 2020.0)  # 段起点=恢复时刻
                state["t"] = 2030.0      # 恢复后再运行 10s
                st = loop2.state_dict()
                total = st["clock_elapsed"] + (state["t"] - st["game_started"])
                self.assertAlmostEqual(total, 20.0)  # 10 + 10（停机 1010s 不计入）
        self._fake_time(run)


if __name__ == "__main__":
    unittest.main()
