"""设置页「扬声器」（volume.py）：音量读写、静音时记住之前的音量、不支持的老配套驱动不碰任何东西。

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
    ORIGINAL = '["audio"]\n"enabled" = true\n'

    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.state = tempfile.TemporaryDirectory()
        self.path = Path(self.root.name) / play.ROBOTD_TOML.lstrip("/")
        self.path.parent.mkdir(parents=True)
        self.path.write_text(self.ORIGINAL, encoding="utf-8")
        self.answer = {"applies": True, "volume": 100}
        self.speaker = Speaker(FakeRd(), None, root=self.root.name, state_dir=self.state.name)

    def tearDown(self):
        self.root.cleanup()
        self.state.cleanup()

    def run_async(self, coro):
        return asyncio.run(coro)

    def driver(self, addr, method, params=None, **_):
        """主程序的替身：robot.volume 报当前值；robot.setVolume 照真机那样把值写进配置。"""
        if method == "robot.volume":
            return dict(self.answer)
        if method == "robot.setVolume":
            self.answer = {"applies": True, "volume": params["volume"]}
            self.path.write_text(self.path.read_text(encoding="utf-8") + f"volume = {params['volume']}\n", encoding="utf-8")
            return dict(self.answer)
        return {"accepted": True}

    def test_snapshot_reports_what_the_driver_says(self):
        self.path.write_text(self.ORIGINAL + "volume = 40\n", encoding="utf-8")
        with patch.object(rpc, "call_once", AsyncMock(return_value=self.answer)):
            view = self.run_async(self.speaker.snapshot())
        self.assertEqual((view["supported"], view["volume"], view["muted"]), (True, 100, False))
        self.assertEqual((view["saved"], view["last"], view["config_error"]), (40, None, None))

    def test_set_changes_the_driver_and_never_edits_the_config_itself(self):
        def forbidden(*a, **k):
            raise AssertionError("调音量不该经过小助手")
        self.speaker.helper = type("H", (), {"play_set": staticmethod(forbidden)})()
        with patch.object(rpc, "call_once", AsyncMock(side_effect=self.driver)) as once:
            view = self.run_async(self.speaker.set(40, "测试"))
        self.assertEqual(once.await_args_list[0].args[1:3], ("robot.setVolume", {"volume": 40}))
        self.assertEqual((view["volume"], view["muted"], view["saved"]), (40, False, 40))
        self.assertEqual(load_last(self.state.name), 40)

    def test_mute_is_zero_and_unmute_remembers(self):
        with patch.object(rpc, "call_once", AsyncMock(side_effect=self.driver)):
            self.run_async(self.speaker.set(65, "测试"))
            view = self.run_async(self.speaker.set(0, "测试"))
            self.assertEqual((view["volume"], view["muted"], view["last"]), (0, True, 65))

    def test_default_volume_is_just_another_value(self):
        with patch.object(rpc, "call_once", AsyncMock(side_effect=self.driver)):
            view = self.run_async(self.speaker.set(DEFAULT, "测试"))
        self.assertEqual((view["volume"], view["muted"]), (DEFAULT, False))

    def test_bad_volume_is_refused_before_touching_anything(self):
        for bad in (101, -1, True, "50", 50.5, None):
            with self.subTest(bad=bad), patch.object(rpc, "call_once", AsyncMock()) as once:
                with self.assertRaises(VolumeError) as caught:
                    self.run_async(self.speaker.set(bad, "测试"))
                self.assertEqual(caught.exception.status, 400)
                once.assert_not_awaited()
        self.assertEqual(self.path.read_text(encoding="utf-8"), self.ORIGINAL)

    def test_old_driver_is_unsupported_and_untouched(self):
        self.answer = {"applies": False, "volume": None}
        with patch.object(rpc, "call_once", AsyncMock(return_value=self.answer)):
            view = self.run_async(self.speaker.snapshot())
            with self.assertRaises(VolumeError) as caught:
                self.run_async(self.speaker.set(40, "测试"))
        self.assertFalse(view["supported"])
        self.assertIn("control.66", view["why"])
        self.assertEqual(str(caught.exception), view["why"])
        self.assertIsNone(view["volume"])
        self.assertIsNone(load_last(self.state.name))
        self.assertEqual(self.path.read_text(encoding="utf-8"), self.ORIGINAL)

    def test_driver_that_does_not_answer_counts_as_unsupported(self):
        with patch.object(rpc, "call_once", AsyncMock(side_effect=OSError("连不上"))):
            view = self.run_async(self.speaker.snapshot())
            with self.assertRaises(VolumeError):
                self.run_async(self.speaker.set(40, "测试"))
        self.assertFalse(view["supported"])
        self.assertIsNone(view["volume"])

    def test_unreadable_config_does_not_hide_the_current_volume(self):
        self.path.write_text('["audio"\n', encoding="utf-8")
        with patch.object(rpc, "call_once", AsyncMock(side_effect=self.driver)):
            view = self.run_async(self.speaker.set(40, "测试"))
        self.assertEqual((view["volume"], view["saved"]), (40, None))
        self.assertIn("读不了主程序配置", view["config_error"])

    def test_preview_asks_the_driver_to_coo(self):
        with patch.object(rpc, "call_once", AsyncMock(return_value={"accepted": True})) as once:
            self.run_async(self.speaker.preview("测试"))
        self.assertEqual(once.await_args.args[1:3], ("robot.sound", {"tag": "coo"}))
        with patch.object(rpc, "call_once", AsyncMock(return_value={"accepted": False})):
            with self.assertRaises(VolumeError):
                self.run_async(self.speaker.preview("测试"))


class HelperTests(unittest.TestCase):
    """主程序自己往 [audio] 写的 volume 没有「玩法」页的标记：玩法页改「开机打招呼」时要原样留着。"""

    def test_greet_toggle_leaves_the_driver_written_volume_alone(self):
        self.assertEqual(play.SECTIONS["audio"]["keys"], {"greet": ("bool", True)})
        h = {"__name__": "helper_under_test"}
        try:
            src = (HERE.parent / "deploy" / "microduck-helper").read_text(encoding="utf-8")
            exec(compile(src, "microduck-helper", "exec"), h)  # noqa: S102  有 main 保护，只加载定义
        except ImportError as e:  # 只在电脑上缺板子才有的模块
            self.skipTest(f"这台电脑加载不了小助手：{e}")
        mark = h["PLAY_LINE_MARK"]
        off = '["audio"]\n' + mark + '\ngreet = false\n"enabled" = true\nvolume = 40\n\n[["policy".skill]]\nname = "roulade"\n'
        on = h["play_rewrite"](off, "audio", {})
        import tomllib
        table = tomllib.loads(on)["audio"]
        self.assertEqual((table.get("greet", True), table["volume"], table["enabled"]), (True, 40, True))
        self.assertIn("volume = 40", on)
        self.assertNotIn("greet = false", on)
        # 再关一次：逐字节回到改之前的样子
        self.assertEqual(h["play_rewrite"](on, "audio", {"greet": False}), off)


if __name__ == "__main__":
    unittest.main()
