#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键校准 ID 的单元测试：用协议级模拟舵机跑，不接硬件。

覆盖：开始/驱动/确认、未驱动不许确认、重复标注、编号冲突、撤销、落盘。
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "deps")]

from studio.log import Log  # noqa: E402
from studio.servo import ServoSession  # noqa: E402
from studio.servo_ident import JOINT_NAMES, MOVE_THRESHOLD  # noqa: E402
from studio.servo_ops import Refused  # noqa: E402


class IdentWizardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = ServoSession(Log(Path(self.tmp.name) / "logs", echo=False, background=False),
                              sim=True, state_dir=self.tmp.name)
        ok, why = self.s.open("测试")
        self.assertTrue(ok, why)
        end = time.monotonic() + 2
        while len(self.s.rows) < 15 and time.monotonic() < end:
            time.sleep(0.02)
        self.w = self.s.ident

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def _call(self, args):
        return self.s.ops.handle(args)

    def test_start_lists_all_found(self):
        snap = self.w.start()
        self.assertTrue(snap["active"])
        self.assertEqual(snap["total"], 15)
        self.assertEqual(snap["current_id"], 10)          # 排序后最小的是 10
        self.assertEqual(snap["done"], 0)

    def test_nudge_reports_delta(self):
        self.w.start(ids=[20])
        snap = self.w.nudge()
        self.assertEqual(snap["phase"], "moved")
        self.assertGreaterEqual(snap["last"]["delta"], MOVE_THRESHOLD)
        self.assertEqual(snap["last"]["id"], 20)

    def test_confirm_saves_mapping(self):
        self.w.start(ids=[23])
        self.w.nudge()
        snap = self.w.confirm("left_knee", 23)
        self.assertEqual(snap["map"]["left_knee"]["id"], 23)
        self.assertEqual(snap["done"], 1)
        on_disk = json.loads((Path(self.tmp.name) / "servo-id-map.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["items"]["left_knee"]["id"], 23)

    def test_confirm_without_nudge_is_refused(self):
        self.w.start(ids=[23])
        with self.assertRaises(Refused) as e:
            self.w.confirm("left_knee", 23)
        self.assertIn("还没驱动", str(e.exception))

    def test_confirm_wrong_id_is_refused(self):
        self.w.start(ids=[23])
        self.w.nudge()
        with self.assertRaises(Refused) as e:
            self.w.confirm("left_knee", 24)
        self.assertIn("编号对不上", str(e.exception))

    def test_duplicate_joint_needs_replace(self):
        self.w.start(ids=[23])
        self.w.nudge()
        self.w.confirm("left_knee", 23)
        self.w.start(ids=[24])
        self.w.nudge()
        with self.assertRaises(Refused) as e:
            self.w.confirm("left_knee", 24)
        self.assertIn("已经标注过", str(e.exception))
        snap = self.w.confirm("left_knee", 24, replace=True)
        self.assertEqual(snap["map"]["left_knee"]["id"], 24)

    def test_id_conflict_refused(self):
        # 先在磁盘上造一条：右膝 ← 24，再用 24 去标左膝
        (Path(self.tmp.name) / "servo-id-map.json").write_text(json.dumps(
            {"v": 1, "items": {"right_knee": {"id": 24, "at": "2026-11-26 10:00:00"}}}),
            encoding="utf-8")
        self.w.open_map()
        self.w.start(ids=[24])
        self.w.nudge()
        with self.assertRaises(Refused) as e:
            self.w.confirm("left_knee", 24)
        self.assertIn("编号冲突", str(e.exception))

    def test_skip_advances_without_mapping(self):
        self.w.start(ids=[20, 21])
        before = self.w.snapshot()
        after = self.w.skip()
        self.assertEqual(after["index"], before["index"] + 1)
        self.assertEqual(after["done"], 0)

    def test_undo_removes_last(self):
        self.w.start(ids=[23])
        self.w.nudge()
        self.w.confirm("left_knee", 23)
        snap = self.w.undo()
        self.assertEqual(snap["map"], {})
        self.assertEqual(snap["done"], 0)

    def test_mapping_persists_across_sessions(self):
        self.w.start(ids=[23])
        self.w.nudge()
        self.w.confirm("left_knee", 23)
        self.s.close()
        s2 = ServoSession(Log(Path(self.tmp.name) / "logs2", echo=False, background=False),
                          sim=True, state_dir=self.tmp.name)
        self.assertEqual(s2.ident.map["left_knee"]["id"], 23)
        s2.close()

    def test_start_excludes_already_mapped(self):
        self.w.start(ids=[23])
        self.w.nudge()
        self.w.confirm("left_knee", 23)
        snap = self.w.start()
        self.assertNotIn(23, self.w.candidates)

    def test_joint_table_matches_ids(self):
        self.assertEqual(len(JOINT_NAMES), 15)
        self.assertIn("left_knee", JOINT_NAMES)
        self.assertEqual(JOINT_NAMES[3], "left_knee")     # 顺序 = IDS 顺序


if __name__ == "__main__":
    unittest.main(verbosity=2)
