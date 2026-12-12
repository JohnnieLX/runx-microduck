"""「软件更新」读状态时的合并：同一次小助手查询大家共用、结果短暂复用、页面超时断开不取消正在跑的那次。

只用标准库：python3 -I tests/test_updates_native.py（在 software/studio 下）。
"""
import asyncio
import contextlib
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "deps")]

from studio.updates import NATIVE_STATUS_TTL, Updates  # noqa: E402

DETAIL = {'active': False, 'phase': 'completed', 'running_verified': True, 'available': True,
          'installed_sha256': 'a' * 64, 'target_sha256': 'a' * 64,
          'bundle_schema': 'microduck-controller-payload/1', 'bundle_current': True}


class ProbeTests(unittest.TestCase):
    def build(self, delay=0.05):
        calls = []

        def native_call(by, action, **kwargs):
            calls.append((by, action))
            time.sleep(delay)
            return True, 'controller_status', dict(DETAIL)

        return Updates(native_call=native_call, native_state=lambda: {}), calls

    def test_concurrent_reads_share_one_helper_call(self):
        async def run():
            updates, calls = self.build()
            values = await asyncio.gather(*[updates.native_status() for _ in range(5)])
            return calls, values

        calls, values = asyncio.run(run())
        self.assertEqual(calls, [('Studio', 'status')])
        self.assertTrue(all(value['service_available'] and value['current'] for value in values))

    def test_second_read_within_ttl_reuses_the_result(self):
        async def run():
            updates, calls = self.build()
            await updates.native_status()
            await updates.native_status()
            return calls

        self.assertEqual(len(asyncio.run(run())), 1)

    def test_fresh_read_always_asks_the_helper_again(self):
        async def run():
            updates, calls = self.build()
            await updates.native_status()
            await updates.native_status(fresh=True)
            return calls

        self.assertEqual(len(asyncio.run(run())), 2)

    def test_expired_result_is_asked_again(self):
        async def run():
            updates, calls = self.build()
            await updates.native_status()
            updates.native_probe_at -= NATIVE_STATUS_TTL + 0.1
            await updates.native_status()
            return calls

        self.assertEqual(len(asyncio.run(run())), 2)

    def test_client_timeout_does_not_start_a_second_helper_call(self):
        async def run():
            updates, calls = self.build(delay=0.2)
            first = asyncio.create_task(updates.native_status())
            await asyncio.sleep(0.05)
            first.cancel()                        # 页面超时断开
            with contextlib.suppress(asyncio.CancelledError):
                await first
            value = await updates.native_status()  # 下一次轮询：共用还在跑的那次
            return calls, value

        calls, value = asyncio.run(run())
        self.assertEqual(len(calls), 1)
        self.assertTrue(value['service_available'])

    def test_helper_failure_is_reported_and_not_retried_on_every_poll(self):
        async def run():
            calls = []

            def native_call(by, action, **kwargs):
                calls.append(action)
                raise OSError('连不上')

            updates = Updates(native_call=native_call, native_state=lambda: {})
            return calls, await updates.native_status(), await updates.native_status()

        calls, first, second = asyncio.run(run())
        self.assertEqual(calls, ['status'])
        self.assertFalse(first['service_available'])
        self.assertFalse(second['service_available'])
        self.assertIn('小助手', first['reason'])


if __name__ == "__main__":
    unittest.main()
