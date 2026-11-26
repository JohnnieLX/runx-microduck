"""Offline shadow exploration tests; any robot RPC is a test failure."""
import asyncio
import importlib
import importlib.util
import json
import threading
import time
import unittest
from unittest import mock


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeSleep:
    def __init__(self, clock):
        self.clock = clock
        self.calls = []

    async def __call__(self, seconds):
        self.calls.append(seconds)
        self.clock.advance(seconds)


class FakeSensors:
    def __init__(self):
        self.snapshot = {"state": "ready", "age_ms": 20, "nearest_mm": 1200,
                         "valid_count": 8, "connected": True}
        self.error = None
        self.calls = 0

    async def tof(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return dict(self.snapshot)


class FakeFrames:
    def __init__(self):
        self.snapshot = {"width": 320, "height": 240, "rotate": 0, "sequence": 1,
                         "captured_at_ms": 1000, "age_ms": 30, "mime": "image/jpeg",
                         "data_base64": "/9j/2Q=="}
        self.error = None
        self.calls = 0

    async def frame(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return dict(self.snapshot)


class FakeVlm:
    def __init__(self, clock):
        self.clock = clock
        self.reply = '{"choice":"forward_short"}'
        self.calls = []
        self.delay = 0.0
        self.advance = 0.0
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()

    def complete(self, config, messages, *, max_tokens=512, cancel=None):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            self.calls.append({"config": config, "messages": messages,
                               "max_tokens": max_tokens, "started": self.clock()})
            if self.delay:
                time.sleep(self.delay)
            if self.advance:
                self.clock.advance(self.advance)
            if isinstance(self.reply, BaseException):
                raise self.reply
            return self.reply
        finally:
            with self.lock:
                self.active -= 1


class BlockingVlm:
    def __init__(self):
        self.started = threading.Event()
        self.finished = threading.Event()
        self.calls = 0

    def complete(self, config, messages, *, max_tokens=512, cancel=None):
        self.calls += 1
        self.started.set()
        if cancel is None:
            raise AssertionError("explorer must supply RequestControl")
        cancel.stopped.wait(2)
        self.finished.set()
        raise TimeoutError()


class ExplorationTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.sleeper = FakeSleep(self.clock)
        self.sensors = FakeSensors()
        self.frames = FakeFrames()
        self.vlm = FakeVlm(self.clock)
        self.config = {"base_url": "http://fake.invalid/v1", "model": "fake-vlm",
                       "api_key": "not-a-real-secret", "auth_mode": "bearer"}

    def shadow_class(self):
        self.assertIsNotNone(importlib.util.find_spec("studio.exploration"),
                             "studio.exploration must exist")
        module = importlib.import_module("studio.exploration")
        client = getattr(module, "ShadowExplorer", None)
        self.assertIsNotNone(client, "ShadowExplorer must exist")
        return client

    def explorer(self, **overrides):
        options = {"sensors": self.sensors, "frames": self.frames, "vlm": self.vlm,
                   "config": self.config, "clock": self.clock, "sleep": self.sleeper}
        options.update(overrides)
        return self.shadow_class()(**options)

    def test_fresh_inputs_emit_advice_without_any_rpc(self):
        explorer = self.explorer()
        with mock.patch("studio.rpc.Conn.call", side_effect=AssertionError("RPC forbidden")) as rpc:
            record = asyncio.run(explorer.decide())
        rpc.assert_not_called()
        self.assertEqual(record["raw_choice"], "forward_short")
        self.assertEqual(record["final_choice"], "forward_short")
        self.assertEqual(record["reasons"], [])
        self.assertFalse(record["executed"])
        self.assertEqual((record["tof_age_ms"], record["frame_age_ms"]), (20, 30))
        self.assertIn("vlm_latency_ms", record)
        self.assertEqual((self.sensors.calls, self.frames.calls), (1, 1))
        call = self.vlm.calls[0]
        self.assertIs(call["config"], self.config)
        self.assertEqual(call["max_tokens"], 32)
        content = call["messages"][0]["content"]
        self.assertEqual([part["type"] for part in content], ["text", "image_url"])
        self.assertIn("1200", content[0]["text"])
        self.assertEqual(content[1]["image_url"]["url"], "data:image/jpeg;base64,/9j/2Q==")

    def test_png_frame_uses_actual_mime_without_any_rpc(self):
        self.frames.snapshot.update(mime="image/png", data_base64="iVBORw0KGgo=")
        with mock.patch("studio.rpc.Conn.call", side_effect=AssertionError("RPC forbidden")) as rpc:
            record = asyncio.run(self.explorer().decide())
        rpc.assert_not_called()
        self.assertEqual(record["final_choice"], "forward_short")
        self.assertFalse(record["executed"])
        content = self.vlm.calls[0]["messages"][0]["content"]
        self.assertEqual(content[1]["image_url"]["url"], "data:image/png;base64,iVBORw0KGgo=")

    def test_near_obstacle_vetoes_motion_before_vlm(self):
        self.sensors.snapshot["nearest_mm"] = 499
        record = asyncio.run(self.explorer().decide())
        self.assertIsNone(record["raw_choice"])
        self.assertEqual(record["final_choice"], "stop")
        self.assertEqual(record["reasons"], ["near_obstacle"])
        self.assertFalse(record["executed"])
        self.assertEqual(self.vlm.calls, [])

    def test_stale_or_invalid_tof_stops_without_vlm(self):
        cases = [
            ({"age_ms": 500}, "stale_tof"),
            ({"state": "timeout"}, "invalid_tof"),
            ({"valid_count": 0}, "invalid_tof"),
            ({"nearest_mm": None}, "invalid_tof"),
            ({"connected": False}, "invalid_tof"),
        ]
        for changes, reason in cases:
            with self.subTest(reason=reason, changes=changes):
                self.setUp()
                self.sensors.snapshot.update(changes)
                record = asyncio.run(self.explorer().decide())
                self.assertEqual(record["final_choice"], "stop")
                self.assertEqual(record["reasons"], [reason])
                self.assertIsNone(record["raw_choice"])
                self.assertEqual(self.vlm.calls, [])

    def test_stale_frame_stops_without_vlm(self):
        self.frames.snapshot["age_ms"] = 5000
        record = asyncio.run(self.explorer().decide())
        self.assertEqual(record["final_choice"], "stop")
        self.assertEqual(record["reasons"], ["stale_frame"])
        self.assertIsNone(record["raw_choice"])
        self.assertEqual(self.vlm.calls, [])

    def test_real_capture_latency_is_not_stale(self):
        # 板端实测 media.frame 到客户端时年龄 1.2–2.6 秒，默认阈值必须容纳它。
        self.frames.snapshot["age_ms"] = 2500
        record = asyncio.run(self.explorer().decide())
        self.assertEqual(record["reasons"], [])
        self.assertEqual(record["raw_choice"], "forward_short")
        self.assertEqual(record["final_choice"], "forward_short")
        self.assertFalse(record["executed"])

    def test_sensor_failures_stop_without_vlm(self):
        for target, reason in ((self.sensors, "tof_error"), (self.frames, "frame_error")):
            with self.subTest(reason=reason):
                self.setUp()
                target = self.sensors if reason == "tof_error" else self.frames
                target.error = ValueError("fake failure")
                record = asyncio.run(self.explorer().decide())
                self.assertEqual(record["final_choice"], "stop")
                self.assertEqual(record["reasons"], [reason])
                self.assertEqual(self.vlm.calls, [])

    def test_vlm_timeout_cancels_io_and_stops(self):
        blocking = BlockingVlm()
        record = asyncio.run(self.explorer(vlm=blocking, vlm_timeout=0.02).decide())
        self.assertTrue(blocking.finished.is_set())
        self.assertEqual(record["final_choice"], "stop")
        self.assertEqual(record["reasons"], ["vlm_timeout"])
        self.assertIsNone(record["raw_choice"])
        self.assertFalse(record["executed"])

    def test_invalid_vlm_schema_or_choice_always_stops(self):
        cases = [
            ('not json', None, "invalid_vlm_response"),
            ('{"choice":true}', None, "invalid_vlm_response"),
            ('{"choice":"forward_short","speed":10}', None, "invalid_vlm_response"),
            ('{"choice":"stop","choice":"forward_short"}', None, "invalid_vlm_response"),
            ('{"choice":"forward"}', "forward", "invalid_choice"),
            ('{"choice":"robot.move"}', "robot.move", "invalid_choice"),
        ]
        for reply, raw, reason in cases:
            with self.subTest(reply=reply):
                self.setUp()
                self.vlm.reply = reply
                record = asyncio.run(self.explorer().decide())
                self.assertEqual(record["raw_choice"], raw)
                self.assertEqual(record["final_choice"], "stop")
                self.assertEqual(record["reasons"], [reason])
                self.assertFalse(record["executed"])

    def test_vlm_stop_is_never_upgraded(self):
        self.vlm.reply = json.dumps({"choice": "stop"})
        record = asyncio.run(self.explorer().decide())
        self.assertEqual((record["raw_choice"], record["final_choice"]), ("stop", "stop"))
        self.assertEqual(record["reasons"], [])

    def test_snapshot_aging_during_vlm_vetoes_stale_advice(self):
        self.vlm.advance = 5.0
        record = asyncio.run(self.explorer(tof_max_age_ms=6000).decide())
        self.assertEqual(record["raw_choice"], "forward_short")
        self.assertEqual(record["final_choice"], "stop")
        self.assertEqual(record["reasons"], ["stale_frame"])
        self.assertEqual(record["frame_age_ms"], 5030.0)
        self.assertEqual(record["vlm_latency_ms"], 5000.0)

    def test_continuous_calls_are_single_worker_and_at_most_point_two_hz(self):
        self.vlm.delay = 0.01
        explorer = self.explorer()
        async def scenario():
            return await asyncio.gather(explorer.decide(), explorer.decide())
        with mock.patch("studio.rpc.Conn.call", side_effect=AssertionError("RPC forbidden")) as rpc:
            records = asyncio.run(scenario())
        rpc.assert_not_called()
        self.assertEqual(len(records), 2)
        self.assertEqual(self.vlm.max_active, 1)
        self.assertEqual((self.sensors.calls, self.frames.calls), (2, 2))
        starts = [call["started"] for call in self.vlm.calls]
        self.assertGreaterEqual(starts[1] - starts[0], 5.0)
        self.assertEqual(self.sleeper.calls, [5.0])

    def test_cancelling_one_cycle_does_not_leak_a_result_or_block_the_next(self):
        blocking = BlockingVlm()
        explorer = self.explorer(vlm=blocking, vlm_timeout=30)
        async def scenario():
            task = asyncio.create_task(explorer.decide())
            self.assertTrue(await asyncio.to_thread(blocking.started.wait, 1))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(blocking.finished.is_set())
            explorer.vlm = self.vlm
            self.clock.advance(5)
            return await explorer.decide()
        record = asyncio.run(scenario())
        self.assertEqual(record["final_choice"], "forward_short")
        self.assertEqual(blocking.calls, 1)


if __name__ == "__main__":
    unittest.main()
