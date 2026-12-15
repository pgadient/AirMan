"""Precise clocks for the audio stream and the watch on server stalls."""

from __future__ import annotations

import asyncio
import sys
import time
import unittest
from unittest import mock

from pyatv.protocols.raop import stream_client, timing

from airman import realtime


class ClockTests(unittest.TestCase):
    def test_pyatv_paces_with_the_precise_counter(self) -> None:
        realtime.tune_process()
        realtime.tune_process()  # twice is fine
        self.assertIs(stream_client.monotonic, time.perf_counter)
        self.assertIs(stream_client.monotonic_ns, time.perf_counter_ns)

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_precise_time_of_day(self) -> None:
        realtime.tune_process()
        self.assertIs(timing.time_ns, realtime._windows_precise_time_ns)
        self.assertLess(abs(timing.time_ns() - time.time_ns()), 50_000_000)  # 50 ms
        a = timing.ntp_now()
        time.sleep(0.002)
        self.assertGreater(timing.ntp_now(), a)  # not stuck on 15.6 ms steps
        self.assertGreater(realtime._memory_mb() or 0, 1)


class StreamStatsTests(unittest.TestCase):
    def test_counts_pyatv_stream_trouble_without_logging_it(self) -> None:
        realtime.tune_process()
        stats = realtime.STREAM_STATS
        stats.reset()
        logger = stream_client._LOGGER
        request = mock.Mock(lost_seqno=10, lost_packets=3)
        with self.assertNoLogs(logger, "DEBUG"):
            logger.debug("%s from %s", request, ("10.0.0.5", 6001))
            logger.debug("%s from %s", request, ("10.0.0.5", 6001))
            logger.debug("Packet %d not in backlog", 11)
            logger.debug("Too slow to keep up for seqno %d (%f vs %f => %f)", 5, 1.0, 1.1, -0.1)
            logger.debug("Compensating with %d packets (%d frames behind)", 2, 800)
            logger.debug("Sent %d frames in %fs (current frames: %d, expected: %d)",
                         44100, 1.25, 1, 1)
        line = stats.report()
        self.assertIn("10.0.0.5 2 (6 packet(s))", line)
        self.assertIn("1 already gone, 1 sent late, 1 catch-up(s), slowest second 1.250 s", line)
        stats.reset()
        logger.debug("Sent %d frames in %fs (current frames: %d, expected: %d)", 44100, 1.0, 1, 1)
        self.assertIsNone(stats.report())  # a smooth stream is not worth a line


class WatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_line_and_cleanup(self) -> None:
        with mock.patch.object(realtime, "REPORT_EVERY", 0.0), \
                self.assertLogs("airman.realtime", "INFO") as logs:
            task = asyncio.create_task(realtime.watch())
            await asyncio.sleep(0.2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(any("Health: up" in line for line in logs.output))
        self.assertFalse(any(isinstance(c, realtime._GcTimer) for c in __import__("gc").callbacks))


if __name__ == "__main__":
    unittest.main()
