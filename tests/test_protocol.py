"""T03 对局循环测试：文件协议 + 全自动轮转。"""

import os
import random
import tempfile
import io
import unittest

from xiangqi.protocol import GameLoop, render_prompt, render_agent_prompt
from xiangqi.notation import coord_str


def append_move(loop, move):
    with open(loop._path(loop.game.turn), "a", encoding="utf-8") as f:
        f.write("\n" + move + "\n")


def dumb_move(loop, rng):
    legal = loop.game.legal_moves()
    return coord_str(rng.choice(legal))


class TestPrompt(unittest.TestCase):
    def test_prompt_contains_board_and_rules(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            content = loop.write_prompt("r")
            self.assertIn("执红方", content)
            self.assertIn("a b c d e f g h i", content)
            self.assertIn("c2-c6", content)
            self.assertIn("炮二平五", content)
            self.assertTrue(os.path.exists(loop._path("r")))


class TestSubmit(unittest.TestCase):
    def _loop(self, **kw):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name, **kw)
        loop.write_prompt("r")
        return loop

    def test_ok_rotates_to_other_side(self):
        loop = self._loop()
        first = coord_str(loop.game.legal_moves()[0])
        ev = loop.submit_move("r", first)
        self.assertEqual(ev["event"], "ok")
        self.assertEqual(loop.game.turn, "b")
        self.assertTrue(os.path.exists(loop._path("b")))
        self.assertIn("执黑方", io.open(loop._path("b"), encoding="utf-8").read())
        self.assertTrue(os.path.exists(os.path.join(loop.game_dir, "state.json")))

    def test_illegal_move_retry_appends(self):
        loop = self._loop()
        ev = loop.submit_move("r", "e1-e4")  # 王不能出宫
        self.assertEqual(ev["event"], "retry")
        self.assertEqual(loop.retry_counts["r"], 1)
        self.assertEqual(loop.game.turn, "r")  # 局面未变
        content = io.open(loop._path("r"), encoding="utf-8").read()
        self.assertIn("不合法", content)
        self.assertIn("重试", content)

    def test_retry_limit_pauses(self):
        loop = self._loop(retry_limit=2)
        for _ in range(3):
            ev = loop.submit_move("r", "完全无法解析")
            self.assertIsNotNone(ev)
        self.assertTrue(loop.paused)
        self.assertEqual(loop.state_dict()["status"], "paused")

    def test_move_after_over_rejected(self):
        loop = self._loop()
        # 直接用终局判定：构造无子可走的棋局
        from xiangqi.game import Game
        from xiangqi.rules import Board
        from xiangqi.protocol import GameLoop as GL
        # 简化：让对局先走到终局再提交
        loop2 = self._loop()
        rng = random.Random(1)
        guard = 0
        while not loop2.game.is_over() and guard < 600:
            append_move(loop2, dumb_move(loop2, rng))
            loop2.process(loop2.game.turn)
            guard += 1
        self.assertTrue(loop2.game.is_over() or loop2.paused)
        ev = loop2.submit_move(loop2.game.turn, "e1-e4")
        self.assertIn(ev["event"], ("over", "paused"))


class TestProcess(unittest.TestCase):
    def _loop(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        loop.write_prompt("r")
        return loop

    def test_process_ignores_other_file_content(self):
        loop = self._loop()
        with open(loop._path("b"), "a", encoding="utf-8") as f:
            f.write("\n垃圾输入\n")
        ev = loop.process("r")
        self.assertIsNone(ev)  # 只记录忽略，不消费当前方
        self.assertEqual(loop.game.turn, "r")

    def test_stray_input_gets_visible_notice(self):
        # 非当前方（黑方文件）追加 → 黑方文件里必须出现可见的"被忽略"说明，
        # 且该说明会被立即消费，不会在下一次 process("b") 里被当作黑方走法重读。
        loop = self._loop()
        with open(loop._path("b"), "a", encoding="utf-8") as f:
            f.write("\nb10-g8\n")
        loop.process("r")
        content = io.open(loop._path("b"), encoding="utf-8").read()
        self.assertIn("已忽略你上一条追加", content)
        self.assertIn("轮到红方走棋", content)
        self.assertEqual(loop.game.turn, "r")
        # 模拟黑方回合再来一次 process("b")——文件里那段说明不得被当成走法
        ev = loop.process("b")
        self.assertIsNone(ev)

    def test_full_game_via_files(self):
        loop = self._loop()
        rng = random.Random(42)
        guard = 0
        while not loop.game.is_over() and not loop.paused and guard < 800:
            append_move(loop, dumb_move(loop, rng))
            ev = loop.process(loop.game.turn)
            guard += 1
        self.assertTrue(loop.game.is_over() or loop.paused)
        self.assertTrue(len(loop.game.history) > 0)
        # 终局时状态与日志完备
        st = loop.state_dict()
        self.assertIn(st["status"], ("over", "paused"))
        if loop.game.is_over():
            self.assertIsNotNone(st["result"])
        self.assertTrue(st["logs"])


class TestPersistence(unittest.TestCase):
    def test_save_load_resume(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            first = coord_str(loop.game.legal_moves()[0])
            loop.submit_move("r", first)
            loop.submit_move("b", coord_str(loop.game.legal_moves()[0]))

            loop2 = GameLoop.from_dir(td)
            self.assertEqual(loop2.game.turn, loop.game.turn)
            self.assertEqual(loop2.game.board, loop.game.board)
            self.assertEqual(loop2.game.history, loop.game.history)

            nxt = coord_str(loop2.game.legal_moves()[0])
            ev = loop2.submit_move(loop2.game.turn, nxt)
            self.assertEqual(ev["event"], "ok")

    def test_from_dir_no_state_new_game(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop.from_dir(td)
            self.assertEqual(loop.game.turn, "r")
            self.assertEqual(len(loop.game.history), 0)


class TestReset(unittest.TestCase):
    def test_reset_swap_keeps_color_binding(self):
        # 新语义：文件始终颜色绑定（红→red.md，黑→black.md），服务器不再互换角色；
        # "交换先后手" = 用户把红/黑参赛提示词对调发给两个 AI
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            loop.reset(swap=True)
            self.assertEqual(loop.file_map["r"], "red.md")
            self.assertEqual(loop.file_map["b"], "black.md")
            # 红方提示词仍在 red.md
            self.assertIn("执红方", io.open(loop._path("r"), encoding="utf-8").read())
            self.assertEqual(loop.game.turn, "r")
            self.assertEqual(len(loop.game.history), 0)
            # 日志提示交换参赛提示词
            self.assertTrue(any("交换先后手" in l for l in loop.log_lines))

    def test_reset_same_sides(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            loop.reset(swap=False)
            self.assertEqual(loop.file_map["r"], "red.md")
            self.assertEqual(len(loop.game.history), 0)


class TestS1RetryShadow(unittest.TestCase):
    def test_illegal_then_legal_recovers_through_file(self):
        # S1 回归：AI 先追加非法坐标 → 重试消息不再回显旧坐标 → 后续合法走法可被接受
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        loop.write_prompt("r")
        with open(loop._path("r"), "a", encoding="utf-8") as f:
            f.write("\ne1-e4\n")
        ev = loop.process("r")
        self.assertEqual(ev["event"], "retry")
        content = io.open(loop._path("r"), encoding="utf-8").read()
        # 不回显坏坐标：重试消息段落不得包含 e1-e4（AI 原始追加仍在文件里，属正常）
        retry_section = content.split("你的上一步未被接受", 1)[-1]
        self.assertNotIn("e1-e4", retry_section)
        with open(loop._path("r"), "a", encoding="utf-8") as f:
            f.write("\nh3-e3\n")
        ev2 = loop.process("r")
        self.assertEqual(ev2["event"], "ok")
        self.assertEqual(len(loop.game.history), 1)


class TestS2InflightRecovery(unittest.TestCase):
    def test_crash_in_flight_move_is_read_after_restart(self):
        # S2：AI 已追加、服务器未消费时"崩溃"→ 重启后应补读该走法
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            loop.save_state()  # 正常流程每步落子后都会保存（含文件基线）
            with open(loop._path("r"), "a", encoding="utf-8") as f:
                f.write("\nh3-e3\n")
            # 此刻不调用 process()，模拟崩溃
            loop2 = GameLoop.from_dir(td)
            self.assertEqual(loop2.files["r"].base, loop.files["r"].base)
            ev = loop2.process(loop2.game.turn)
            self.assertEqual(ev["event"], "ok")
            self.assertEqual(len(loop2.game.history), 1)


class TestAgentPrompt(unittest.TestCase):
    def test_red_agent_prompt_fields(self):
        with tempfile.TemporaryDirectory() as td:
            p = render_agent_prompt("r", td)
            self.assertIn("红方", p)
            self.assertIn(os.path.join(os.path.abspath(td), "red.md"), p)
            self.assertIn("h3-e3", p)
            self.assertIn(">> 追加", p)
            # 不让 AI 自己找目录
            for kw in ("自行", "查找", "搜索", "定位"):
                self.assertNotIn(kw, p)

    def test_prompt_warns_utf16_and_encoding_safe_append(self):
        # Windows 编码坑必须有提示词级防护：UTF-16 会破坏 UTF-8 解析
        for side in ("r", "b"):
            with tempfile.TemporaryDirectory() as td:
                p = render_agent_prompt(side, td)
                self.assertIn("AppendAllText", p)
                self.assertIn("ASCII", p)
                self.assertIn("忽略", p)
                self.assertIn("暂停", p)          # 重试超限、暂停等说明
                self.assertIn("终局", p)

    def test_black_agent_prompt_fields(self):
        with tempfile.TemporaryDirectory() as td:
            p = render_agent_prompt("b", td)
            self.assertIn("黑方", p)
            self.assertIn(os.path.join(os.path.abspath(td), "black.md"), p)
            self.assertIn("h10-g8", p)
            self.assertIn("小写字母", p)

    def test_adjudicate_announces_over_to_both_files(self):
        # 人工判终/终局 → 红黑双方文件都要出现「终局」说明，AI 据此停止
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            self.assertTrue(loop.adjudicate_manual("r"))  # 判红方胜
            for side in ("r", "b"):
                content = io.open(loop._path(side), encoding="utf-8").read()
                self.assertIn("终局", content)
                self.assertIn("红方胜", content)

    def test_path_is_dynamic(self):
        # 换临时目录 → 路径跟着变（项目挪位置重启后不炸）
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            p1 = render_agent_prompt("r", td1)
            p2 = render_agent_prompt("r", td2)
            self.assertIn(os.path.abspath(td1), p1)
            self.assertIn(os.path.abspath(td2), p2)
            self.assertNotIn(os.path.abspath(td1), p2)


class TestStateExtras(unittest.TestCase):
    def test_state_dict_has_agent_prompts_game_started_log_seq(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        loop = GameLoop(td.name)
        loop.write_prompt("r")
        st = loop.state_dict()
        self.assertIn("红方", st["agent_prompts"]["r"])
        self.assertIn("黑方", st["agent_prompts"]["b"])
        self.assertIn("game_started", st)  # 单纯整体计时起点
        self.assertIn("log_seq", st)
        self.assertGreaterEqual(st["log_seq"], 1)
        loop.submit_move("r", "h3-e3")
        self.assertEqual(len(loop.game.history), 1)


class TestManualPause(unittest.TestCase):
    def test_pause_and_resume(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td, poll_interval=0.01)
            loop.write_prompt("r")
            self.assertTrue(loop.pause())
            self.assertFalse(loop.pause())  # 已暂停，重复暂停无效
            self.assertTrue(loop.paused)
            self.assertEqual(loop.state_dict()["status"], "paused")
            # 暂停期间追加走法不应被处理
            with open(loop._path("r"), "a", encoding="utf-8") as f:
                f.write("\nh3-e3\n")
            loop.run(max_steps=5)
            self.assertEqual(len(loop.game.history), 0)
            # 恢复后继续处理
            self.assertTrue(loop.resume())
            self.assertFalse(loop.paused)
            loop.run(max_steps=5)
            self.assertEqual(len(loop.game.history), 1)

    def test_pause_persists_in_state(self):
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            loop.pause()
            loop2 = GameLoop.from_dir(td)
            self.assertTrue(loop2.paused)
            self.assertTrue(loop2.resume())

    def test_pause_notifies_current_side_in_file(self):
        # 暂停要把明确的"已暂停"信息写进当前方文件，AI 才能区分"等待中/暂停中"
        with tempfile.TemporaryDirectory() as td:
            loop = GameLoop(td)
            loop.write_prompt("r")
            loop.pause(reason="测试暂停")
            content = io.open(loop._path("r"), encoding="utf-8").read()
            self.assertIn("对局被人工暂停", content)
            self.assertIn("测试暂停", content)

    def test_retry_limit_notifies_paused_side(self):
        with tempfile.TemporaryDirectory() as td:
            from xiangqi.protocol import GameLoop as GL
            loop = GL(td, retry_limit=2)
            loop.write_prompt("r")
            for _ in range(3):
                loop.submit_move("r", "完全无法解析")
            self.assertTrue(loop.paused)
            content = io.open(loop._path("r"), encoding="utf-8").read()
            self.assertIn("棋局已暂停", content)
            self.assertIn("等待人工介入", content)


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
                loop.write_prompt("r")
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
                loop.write_prompt("r")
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
                loop.write_prompt("r")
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
