from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from ournotes_bot.config import Settings
from ournotes_bot.platforms.qq.qq import PreparedReply, QueryGate


class QueryLimitTests(unittest.TestCase):
    def test_configured_limits_ignore_retired_parser_settings(self):
        with tempfile.TemporaryDirectory() as folder, patch("ournotes_bot.config.load_dotenv"), patch.dict(os.environ, {
            "OURNOTES_CACHE_FILE": str(Path(folder) / "cache.json"),
            "OURNOTES_AI_QUOTA_FILE": str(Path(folder) / "quota.json"),
            "OURNOTES_AI_METRICS_FILE": str(Path(folder) / "metrics.json"),
            "AI_DAILY_LIMIT": "ignored",
            "OURNOTES_QUERY_CONCURRENCY": "3",
            "OURNOTES_QUERY_QUEUE_LIMIT": "0",
        }):
            paths = [Path(folder) / name for name in ("quota.json", "metrics.json")]
            for path in paths:
                path.write_bytes(b"historical data")
            settings = Settings.from_env()
            for path in paths:
                self.assertEqual(path.read_bytes(), b"historical data")
        self.assertEqual((settings.query_concurrency, settings.query_queue_limit), (3, 0))
        for name in ("ai_quota_file", "ai_metrics_file", "ai_daily_limit"):
            self.assertFalse(hasattr(settings, name))


class ModelSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_immediate_only_and_absolute_deadline_keep_busy_work_out_of_execution(self):
        from time import monotonic
        from ournotes_bot.application.model_execution import ModelScheduler
        from ournotes_bot.application.backend_protocol import ProtocolError

        scheduler = ModelScheduler(running=1)
        busy, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def occupy(deadline):
            busy.set()
            await release.wait()

        async def candidate(deadline):
            calls.append(deadline)

        active = asyncio.create_task(scheduler.run('active', occupy))
        await busy.wait()
        try:
            with self.assertRaisesRegex(ProtocolError, 'model_queue_busy'):
                await scheduler.run('proactive', candidate, wait=False)
            self.assertFalse(scheduler.queue)
            with self.assertRaisesRegex(ProtocolError, 'execution_timeout'):
                await scheduler.run('continuation', candidate, deadline=monotonic()+.05)
            self.assertFalse(scheduler.queue)
            self.assertEqual(calls, [])
        finally:
            release.set()
            await active
            await scheduler.close()

    async def test_five_running_twenty_waiting_and_one_per_user(self):
        from ournotes_bot.application.model_execution import ModelScheduler
        from ournotes_bot.application.backend_protocol import ProtocolError
        scheduler = ModelScheduler()
        release = asyncio.Event()
        started = []
        async def operation(deadline):
            started.append(deadline)
            await release.wait()
            return 'done'
        tasks = [asyncio.create_task(scheduler.run(str(i), operation)) for i in range(25)]
        try:
            for _ in range(50):
                if len(started) == 5 and len(scheduler.queue) == 20: break
                await asyncio.sleep(.001)
            self.assertEqual((len(started), len(scheduler.queue), sum(scheduler.running.values())), (5,20,5))
            with self.assertRaisesRegex(ProtocolError, 'queue_full'):
                await scheduler.run('overflow', operation)
            self.assertTrue(all(count == 1 for count in scheduler.running.values()))
        finally:
            release.set()
            self.assertEqual(await asyncio.gather(*tasks), ['done']*25)
            await scheduler.close()
        self.assertFalse(scheduler.running)

    async def test_user_queue_limit_does_not_block_other_user(self):
        from ournotes_bot.application.model_execution import ModelScheduler
        from ournotes_bot.application.backend_protocol import ProtocolError
        scheduler = ModelScheduler()
        release = asyncio.Event()
        async def operation(deadline): await release.wait()
        tasks = [asyncio.create_task(scheduler.run('same-user', operation)) for _ in range(4)]
        try:
            for _ in range(50):
                if len(scheduler.queue) == 3: break
                await asyncio.sleep(.001)
            with self.assertRaisesRegex(ProtocolError, 'queue_full'):
                await scheduler.run('same-user', operation)
            async def fast(deadline): return 'independent'
            self.assertEqual(await scheduler.run('another-user', fast), 'independent')
            self.assertEqual(scheduler.running['same-user'], 1)
        finally:
            release.set()
            await asyncio.gather(*tasks)
            await scheduler.close()

    async def test_queued_candidate_uses_the_original_execution_deadline(self):
        import time
        from ournotes_bot.application.model_execution import ModelScheduler
        scheduler = ModelScheduler(running=1)
        entered = asyncio.Event()
        release = asyncio.Event()
        async def hold_slot(deadline):
            entered.set()
            await release.wait()
        async def capture_deadline(deadline):
            return deadline
        worker = asyncio.create_task(scheduler.run('worker', hold_slot))
        await entered.wait()
        expires_at = time.monotonic() + 2
        candidate = asyncio.create_task(scheduler.run('candidate', capture_deadline, expires_at=expires_at))
        await asyncio.sleep(0)
        try:
            self.assertEqual(len(scheduler.queue), 1)
            release.set()
            self.assertEqual(await candidate, expires_at)
        finally:
            release.set()
            await asyncio.gather(worker, candidate, return_exceptions=True)
            await scheduler.close()

    async def test_timeouts_do_not_release_running_worker_or_start_queued_work(self):
        from ournotes_bot.application.model_execution import ModelScheduler
        from ournotes_bot.application.backend_protocol import ProtocolError
        scheduler = ModelScheduler(running=1, wait_seconds=.015, execution_seconds=.025)
        release = asyncio.Event()
        async def blocked(deadline): await release.wait()
        worker = asyncio.create_task(scheduler.run('a', blocked))
        while not scheduler.tasks: await asyncio.sleep(.001)
        calls = []
        async def queued(deadline): calls.append('unexpected')
        with self.assertRaisesRegex(ProtocolError, 'queue_timeout'):
            await scheduler.run('b', queued)
        with self.assertRaises(asyncio.TimeoutError): await worker
        self.assertEqual(sum(scheduler.running.values()), 1)
        self.assertFalse(scheduler.queue)
        self.assertFalse(calls)
        release.set()
        await scheduler.close()
        self.assertFalse(scheduler.running)


class QueryGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_workers_queue_and_request_owned_images(self):
        gate = QueryGate(2, 1)
        release = threading.Event()
        lock = threading.Lock()
        state = {"active": 0, "peak": 0, "started": 0}

        def prepare(content, repository):
            with lock:
                state["active"] += 1
                state["started"] += 1
                state["peak"] = max(state["peak"], state["active"])
            release.wait(timeout=5)
            with lock:
                state["active"] -= 1
            return PreparedReply(content, content.encode())

        with patch("ournotes_bot.application.replies.prepare_reply", side_effect=prepare):
            tasks = [asyncio.create_task(gate.prepare(str(i), None)) for i in range(2)]
            try:
                for _ in range(100):
                    if state["started"] == 2:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(state["started"], 2)
                queued = asyncio.create_task(gate.prepare("2", None))
                for _ in range(100):
                    if gate._pending == 3:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(gate._pending, 3)
                busy = await gate.prepare("3", None)
                self.assertIn("查询较多", busy.text)
                self.assertEqual(state["started"], 2)
            finally:
                release.set()
            results = await asyncio.gather(*tasks, queued)
        self.assertEqual(state["peak"], 2)
        self.assertEqual([(item.text, item.image) for item in results],
                         [(str(i), str(i).encode()) for i in range(3)])

    async def test_cancelled_request_keeps_slot_until_worker_finishes(self):
        gate = QueryGate(1, 0)
        started = threading.Event()
        release = threading.Event()

        def prepare(content, repository):
            started.set()
            release.wait(timeout=5)
            return PreparedReply(content)

        with patch("ournotes_bot.application.replies.prepare_reply", side_effect=prepare):
            task = asyncio.create_task(gate.prepare("first", None))
            try:
                for _ in range(100):
                    if started.is_set():
                        break
                    await asyncio.sleep(0.01)
                self.assertTrue(started.is_set())
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                self.assertEqual(gate._pending, 1)
                self.assertEqual(gate._workers._value, 0)
                busy = await gate.prepare("second", None)
                self.assertIn("查询较多", busy.text)
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(gate._pending, 0)

    async def test_cancelled_queued_work_never_starts_and_late_failure_keeps_cancellation(self):
        gate = QueryGate(1, 1)
        started, release = threading.Event(), threading.Event()
        called = []
        def worker():
            started.set()
            release.wait(5)
            raise OSError('failed while draining')
        first = asyncio.create_task(gate.run(worker))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            queued = asyncio.create_task(gate.run(lambda: called.append(True)))
            await asyncio.sleep(0)
            self.assertEqual(gate._pending, 2)
            queued.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await queued
            first.cancel()
            await asyncio.sleep(0)
            first.cancel()
            await asyncio.sleep(0)
            self.assertFalse(first.done())
            self.assertEqual(gate._pending, 1)
            self.assertFalse(called)
        finally:
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await first
        self.assertEqual(gate._pending, 0)
        self.assertEqual(gate._workers._value, 1)
