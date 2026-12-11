"""设置页「扬声器」（volume.py）：音量读写、静音时记住之前的音量、不支持的老配套驱动不写配置。

只用标准库：python3 -I tests/test_volume.py（在 software/studio 下）。
"""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "deps")]

from studio import play, rpc  # noqa: E402
from studio.volume import DEFAULT, SETTINGS_FILE, Speaker, VolumeError, load_last, saved_volume, save_last  # noqa: E402


class FakeRd:
    addr = "/tmp/no-robotd.sock"


class FakeHelper:
    """小助手的替身：记下调用；没出错时照小助手的做法把跟默认不一样的项写进 [audio]（一行标记、一行值）。"""

    def __init__(self, answer=(True, "ok", {"changed": True})):
        self.answer, self.calls, self.path = answer, [], None

    def play_set(self, by, section, values):
        self.calls.append((by, section, values))
        if not self.answer[0]:
            return self.answer
        text = self.path.read_text(encoding="utf-8")
        head, rest = text.split("\n", 1)
        lines = rest.splitlines(keepends=True)
        rest = "".join(l for l in lines if not l.startswith("greet =") and not l.startswith("volume ="))
        written = "".join(f"{'greet' if k == 'greet' else k} = {str(v).lower() if isinstance(v, bool) else v}\n"
                          for k, v in values.items()
                          if v != (True if k == "greet" else DEFAULT))
        self.path.write_text(head + "\n" + written + rest, encoding="utf-8")
        return self.answer


class PureTests(unittest.TestCase):
    def test_saved_volume_only_accepts_0_to_100(self):
        self.assertEqual(saved_volume({"audio": {"volume": 50}}), 50)
        self.assertEqual(saved_volume({"audio": {"volume": 0}}), 0)
        for bad in (101, -1, True, "50", 50.0, None):
            with self.subTest(bad=bad):
                self.assertIsNone(saved_volume({"audio": {"volume": bad}}))
        self.assertIsNone(saved_volume({"audio": {"greet": False}}))
        self.assertIsNone(saved_volume({}))
        self.assertIsNone(saved_volume(None))
        self.assertIsNone(saved_volume({"audio": "写坏了"}))

    def test_last_volume_remembers_the_last_audible_level(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(load_last(d))
            save_last(d, 60)
            self.assertEqual(load_last(d), 60)
            save_last(d, 0)  # 静音不覆盖记住的音量
            self.assertEqual(load_last(d), 60)
            save_last(d, 45)
            self.assertEqual(load_last(d), 45)
            with open(os.path.join(d, SETTINGS_FILE), "w", encoding="utf-8") as f:
                f.write("{坏掉的")
            self.assertIsNone(load_last(d))


class SpeakerTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.state = tempfile.TemporaryDirectory()
        self.path = Path(self.root.name) / play.ROBOTD_TOML.lstrip("/")
        self.path.parent.mkdir(parents=True)
        self.write('["audio"]\n"enabled" = true\n\n[["policy".skill]]\nname = "roulade"\n')
        self.helper = FakeHelper()
        self.helper.path = self.path
        self.speaker = Speaker(FakeRd(), None, helper=self.helper, root=self.root.name, state_dir=self.state.name)
        self.answer = {"applies": True, "volume": 100}

    def tearDown(self):
        self.root.cleanup()
        self.state.cleanup()

    def write(self, text):
        self.path.write_text(text, encoding="utf-8")

    def text(self):
        return self.path.read_text(encoding="utf-8")

    async def call(self, addr, method, params=None, **_):
        if method == "robot.volume":
            return dict(self.answer)
        self.answer = {"applies": True, "volume": params["volume"]}
        return dict(self.answer)

    def run_async(self, coro):
        return asyncio.run(coro)

    def test_snapshot_without_a_saved_volume_is_the_default(self):
        with patch.object(rpc, "call_once", AsyncMock(side_effect=self.call)):
            view = self.run_async(self.speaker.snapshot())
        self.assertTrue(view["supported"])
        self.assertEqual((view["volume"], view["saved"], view["muted"], view["last"]), (100, None, False, None))
        self.assertEqual(view["driver_volume"], 100)

    def test_set_changes_the_driver_then_saves_and_keeps_greet(self):
        self.write(self.text().replace('["audio"]\n', '["audio"]\n# 手写的标记\ngreet = false\n'))
        with patch.object(rpc, "call_once", AsyncMock(side_effect=self.call)) as once:
            view = self.run_async(self.speaker.set(40, "测试"))
        # 先调音量，改完再问一次现状
        self.assertEqual([c.args[1] for c in once.await_args_list], ["robot.setVolume", "robot.volume"])
        self.assertEqual(once.await_args_list[0].args[2], {"volume": 40})
        self.assertEqual(self.helper.calls, [("测试", "audio", {"greet": False, "volume": 40})])
        self.assertEqual((view["volume"], view["saved"], view["muted"]), (40, 40, False))
        self.assertEqual(load_last(self.state.name), 40)

    def test_mute_is_zero_and_unmute_remembers(self):
        with patch.object(rpc, "call_once", AsyncMock(side_effect=self.call)):
            self.run_async(self.speaker.set(65, "测试"))
            view = self.run_async(self.speaker.set(0, "测试"))
            self.assertEqual((view["volume"], view["muted"], view["last"]), (0, True, 65))

    def test_default_volume_removes_the_saved_line(self):
        with patch.object(rpc, "call_once", AsyncMock(side_effect=self.call)):
            self.run_async(self.speaker.set(30, "测试"))
            view = self.run_async(self.speaker.set(DEFAULT, "测试"))
        self.assertEqual(self.helper.calls[-1][2], {"greet": True, "volume": DEFAULT})
        self.assertEqual((view["volume"], view["saved"]), (DEFAULT, None))

    def test_bad_volume_is_refused_before_touching_anything(self):
        for bad in (101, -1, True, "50", 50.5, None):
            with self.subTest(bad=bad), patch.object(rpc, "call_once", AsyncMock()) as once:
                with self.assertRaises(VolumeError) as caught:
                    self.run_async(self.speaker.set(bad, "测试"))
                self.assertEqual(caught.exception.status, 400)
                once.assert_not_awaited()
        self.assertEqual(self.helper.calls, [])

    def test_old_driver_never_gets_the_config_line(self):
        with patch.object(rpc, "call_once", AsyncMock(return_value={"applies": False, "volume": None})):
            view = self.run_async(self.speaker.snapshot())
            with self.assertRaises(VolumeError) as caught:
                self.run_async(self.speaker.set(40, "测试"))
        self.assertFalse(view["supported"])
        self.assertIn("control.66", view["why"])
        self.assertEqual(str(caught.exception), view["why"])
        self.assertEqual(self.helper.calls, [])

    def test_driver_that_does_not_answer_counts_as_unsupported(self):
        with patch.object(rpc, "call_once", AsyncMock(side_effect=OSError("连不上"))):
            view = self.run_async(self.speaker.snapshot())
            with self.assertRaises(VolumeError):
                self.run_async(self.speaker.set(40, "测试"))
        self.assertFalse(view["supported"])
        self.assertEqual(self.helper.calls, [])

    def test_save_failure_says_the_level_already_changed(self):
        self.speaker.helper = FakeHelper(answer=(False, "busy", {"reason": "小助手正忙"}))
        with patch.object(rpc, "call_once", AsyncMock(side_effect=self.call)):
            with self.assertRaises(VolumeError) as caught:
                self.run_async(self.speaker.set(40, "测试"))
        self.assertIn("已经调到 40", str(caught.exception))
        self.assertIn("小助手正忙", str(caught.exception))
        self.assertIsNone(load_last(self.state.name))

    def test_preview_asks_the_driver_to_coo(self):
        with patch.object(rpc, "call_once", AsyncMock(return_value={"accepted": True})) as once:
            self.run_async(self.speaker.preview("测试"))
        self.assertEqual(once.await_args.args[1:3], ("robot.sound", {"tag": "coo"}))
        with patch.object(rpc, "call_once", AsyncMock(return_value={"accepted": False})):
            with self.assertRaises(VolumeError):
                self.run_async(self.speaker.preview("测试"))

    def test_play_page_and_helper_know_the_same_key(self):
        self.assertEqual(play.SECTIONS["audio"]["keys"]["volume"], ("int", 100, 0, 100))
        helper = (HERE.parent / "deploy" / "microduck-helper").read_text(encoding="utf-8")
        self.assertIn('"volume": ("int", 100, 0, 100)', helper)
        self.assertIn('"greet": ("bool", True), "volume"', helper)
        self.assertEqual(play.section_view({"audio": {}}, "audio")["values"], {"greet": True, "volume": 100})
        self.assertEqual(play.section_view({"audio": {"volume": 0}}, "audio")["values"]["volume"], 0)


class HelperTests(unittest.TestCase):
    """小助手（deploy/microduck-helper）的 play-set 对 [audio] volume 的写法：和板上的配置同一种写法（键带引号、段里有别的键）。"""

    BOARD = ('["audio"]\n"enabled" = true\n"device" = "plughw:aic3104"\n\n[["policy".skill]]\nname = "roulade"\nduration = 1.0\n')

    def setUp(self):
        src = (HERE.parent / "deploy" / "microduck-helper").read_text(encoding="utf-8")
        self.h = {"__name__": "helper_under_test"}
        try:
            exec(compile(src, "microduck-helper", "exec"), self.h)  # noqa: S102  有 main 保护，只加载定义
        except ImportError as e:  # 只在电脑上缺板子才有的模块
            self.skipTest(f"这台电脑加载不了小助手：{e}")
        self.file = {}

    def verb(self, answer, values):
        """走一遍 verb_play_set：文件在 self.file 里，主程序的回答用 answer。"""
        h = self.h
        h["exists"] = lambda ctx, path: False
        h["native_update_conflict"] = lambda op: None
        h["imu_profile_safe_file"] = lambda op, path: self.file[path]
        h["write_atomic"] = lambda ctx, path, data, *a: self.file.__setitem__(path, data)

        class Os:  # 板上的文件在电脑上没有：lstat 回一个假的，其余照常
            def __getattr__(self, name):
                return getattr(os, name)

            @staticmethod
            def lstat(path):
                return os.stat_result((0o100644, 0, 0, 1, 0, 0, 0, 0, 0, 0))

        h["os"] = Os()

        class Ctx:
            def __init__(self, inner, reply):
                self.inner, self.reply = inner, reply

            def rpc(self, method, params=None, timeout=1.0):
                return self.reply

            def now(self):
                return 0

            def lock(self, path):
                return object()

            def unlock(self, handle):
                return None

            def p(self, path):
                return path

        class Op:
            ctx = Ctx(None, answer)

            def take_lock(self, *a):
                return None

            def emit(self, *a):
                return None

            def finish(self, *a):
                return a

        return h["verb_play_set"](Op(), {"by": "测试", "section": "audio", "values": values})

    def test_volume_and_greet_go_under_the_audio_header(self):
        text = self.BOARD
        wanted = self.h["play_values"]("audio", {"greet": False, "volume": 40})
        self.assertEqual(wanted, {"greet": False, "volume": 40})
        new = self.h["play_rewrite"](text, "audio", wanted)
        import tomllib
        self.assertEqual(tomllib.loads(new)["audio"]["volume"], 40)
        self.assertEqual(tomllib.loads(new)["audio"]["greet"], False)
        self.assertEqual(tomllib.loads(new)["audio"]["enabled"], True)
        # 两项各占两行（标记 + 值），紧跟在 ["audio"] 下面
        head = new.split("\n")[:5]
        self.assertEqual(head[0], '["audio"]')
        self.assertEqual([l for l in head if "=" in l and not l.startswith("#")], ["greet = false", "volume = 40"])
        # 改回默认：逐字节回到原样
        self.assertEqual(self.h["play_rewrite"](new, "audio", {}), text)
        # 只改 greet、带着已存的音量：音量留着
        again = self.h["play_rewrite"](new, "audio", {"greet": True, "volume": 40})
        self.assertIn("volume = 40", again)
        self.assertNotIn("greet = false", again)

    def test_verb_writes_only_when_the_driver_can_set_volume(self):
        self.file[self.h["IMU_CONFIG"]] = self.BOARD.encode("utf-8")
        self.verb({"applies": True, "volume": 100}, {"greet": True, "volume": 40})
        self.assertIn(b"volume = 40", self.file[self.h["IMU_CONFIG"]])
        self.file[self.h["IMU_CONFIG"]] = self.BOARD.encode("utf-8")
        before = dict(self.file)
        with self.assertRaises(self.h["Stop"]) as caught:
            self.verb({"applies": False, "volume": None}, {"greet": True, "volume": 40})
        self.assertEqual(caught.exception.result, "play_unsupported")
        self.assertEqual(self.file, before)

    def test_hand_written_volume_is_left_alone(self):
        hand = self.BOARD.replace('"enabled" = true\n', '"enabled" = true\nvolume = 30\n')
        with self.assertRaises(self.h["Stop"]) as caught:
            self.h["play_rewrite"](hand, "audio", {"greet": True, "volume": 40})
        self.assertEqual(caught.exception.result, "audio_customized")


if __name__ == "__main__":
    unittest.main()
