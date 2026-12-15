"""Steady audio timing over long runs, and a watch on hiccups of the server.

AirPlay speakers play what AirMan sends at the pace of AirMan's clock, and they
ask AirMan for the time now and then to stay in step. On Windows, Python's
clocks tick in 15.6 ms steps, the clock used for pacing drifts a little against
the time of day, and Windows may slow down a program without a window (like the
tray) to save power. Each of these can make speakers crackle or skip; the fixes
below take them away. watch() logs when the server stalls, and StreamStats
when speakers ask for lost packets again or packets go out late, so a crackling
speaker can be matched with what the server and the network did at that moment.
"""

from __future__ import annotations

import asyncio
import ctypes
import gc
import logging
import sys
import threading
import time

_LOGGER = logging.getLogger(__name__)

TICK = 0.05  # seconds between checks of the event loop
STALL = 0.1  # a late wake-up of this many seconds counts as a stall
REPORT_EVERY = 3600.0  # seconds between health lines
STREAM_REPORT_EVERY = 60.0  # seconds between lines about stream trouble (only if any)
_FILETIME_UNIX_EPOCH = 116444736000000000  # 1601 to 1970 in 100 ns steps
_THIS_PROCESS = ctypes.c_void_p(-1)  # what GetCurrentProcess() returns, as a proper handle

_tuned = False


def tune_process() -> None:
    """Precise clocks for the audio stream and, on Windows, full speed timers.
    Safe to call more than once."""
    global _tuned
    if _tuned:
        return
    _tuned = True
    _precise_clocks()
    _count_stream_trouble()
    if sys.platform == "win32":
        _windows_timer_resolution()
        _windows_no_power_throttling()


def _precise_clocks() -> None:
    """pyatv paces the audio with time.monotonic() and answers the speakers' time
    questions with time.time_ns(). Use the precise counter for the pace and the
    precise time of day for the answers; both run at the same rate."""
    from pyatv.protocols.raop import stream_client, timing

    stream_client.monotonic = time.perf_counter  # type: ignore[attr-defined]
    stream_client.monotonic_ns = time.perf_counter_ns  # type: ignore[attr-defined]
    if sys.platform == "win32":
        timing.time_ns = _windows_precise_time_ns  # type: ignore[attr-defined]


def _windows_precise_time_ns() -> int:
    filetime = ctypes.c_ulonglong()
    ctypes.windll.kernel32.GetSystemTimePreciseAsFileTime(ctypes.byref(filetime))  # type: ignore[attr-defined]
    return (filetime.value - _FILETIME_UNIX_EPOCH) * 100


def _windows_timer_resolution() -> None:
    """Wake up within 1 ms instead of 15.6 ms: audio goes out every 8 ms."""
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        _LOGGER.debug("Timer resolution unchanged", exc_info=True)


class _PowerThrottlingState(ctypes.Structure):
    _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong),
                ("StateMask", ctypes.c_ulong)]


def _windows_no_power_throttling() -> None:
    """Windows 11 slows down programs without a visible window (efficiency mode)
    and then ignores their timer requests. AirMan streams audio, so opt out."""
    process_power_throttling = 4
    execution_speed, ignore_timer_resolution = 0x1, 0x4
    state = _PowerThrottlingState(1, execution_speed | ignore_timer_resolution, 0)
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        ok = kernel32.SetProcessInformation(_THIS_PROCESS, process_power_throttling,
                                            ctypes.byref(state), ctypes.sizeof(state))
    except (AttributeError, OSError):
        ok = False
    if not ok:
        _LOGGER.debug("Could not turn off power throttling")


def _memory_mb() -> float | None:
    """Private memory of this process in MB (Windows only)."""
    if sys.platform != "win32":
        return None

    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong)] + [
            (name, ctypes.c_size_t) for name in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    try:
        if not ctypes.windll.psapi.GetProcessMemoryInfo(  # type: ignore[attr-defined]
                _THIS_PROCESS, ctypes.byref(counters), counters.cb):
            return None
    except (AttributeError, OSError):
        return None
    return counters.PrivateUsage / 2**20


class StreamStats(logging.Filter):
    """Counts what pyatv only mentions in its (muted) debug output: speakers asking
    for lost packets again (network trouble) and AirMan sending too late (server
    trouble). The records themselves are dropped, report() sums them up."""

    LOGGER = "pyatv.protocols.raop.stream_client"

    def __init__(self) -> None:
        super().__init__()
        self.reset()

    def reset(self) -> None:
        self.resend: dict[str, list[int]] = {}  # address: [requests, packets]
        self.missing = 0  # packets asked for that were already gone
        self.late = 0  # packets sent after their time
        self.catch_up = 0  # bursts sent to catch up
        self.slowest = 0.0  # longest second it took to send one second of audio

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno > logging.DEBUG:
            return True
        msg, args = record.msg, record.args or ()
        try:
            if msg == "%s from %s":
                request, addr = args  # type: ignore[misc]
                entry = self.resend.setdefault(str(addr[0]), [0, 0])
                entry[0] += 1
                entry[1] += int(request.lost_packets)
            elif msg.startswith("Packet %d not in backlog"):
                self.missing += 1
            elif msg.startswith("Too slow"):
                self.late += 1
            elif msg.startswith("Compensating"):
                self.catch_up += 1
            elif msg.startswith("Sent %d frames in"):
                self.slowest = max(self.slowest, float(args[1]))  # type: ignore[index]
        except (TypeError, ValueError, AttributeError, IndexError):
            pass
        return False

    def report(self) -> str | None:
        """One line about the last interval, None if the stream went smoothly."""
        if not (self.resend or self.missing or self.late or self.catch_up):
            return None
        resend = ", ".join(f"{addr} {n} ({p} packet(s))"
                           for addr, (n, p) in sorted(self.resend.items())) or "none"
        return (f"resend requests: {resend}; {self.missing} already gone, {self.late} sent late, "
                f"{self.catch_up} catch-up(s), slowest second {self.slowest:.3f} s")


STREAM_STATS = StreamStats()


def _count_stream_trouble() -> None:
    logger = logging.getLogger(StreamStats.LOGGER)
    if STREAM_STATS not in logger.filters:
        logger.addFilter(STREAM_STATS)
    logger.setLevel(logging.DEBUG)


class _GcTimer:
    """Measures full garbage collections, which pause everything while they run."""

    def __init__(self) -> None:
        self.count = 0
        self.longest = 0.0
        self._started = 0.0

    def __call__(self, phase: str, info: dict) -> None:
        if info.get("generation") != 2:
            return
        if phase == "start":
            self._started = time.perf_counter()
            return
        took = time.perf_counter() - self._started
        self.count += 1
        self.longest = max(self.longest, took)
        if took >= STALL:
            _LOGGER.info("Garbage collection paused the server for %.0f ms", took * 1000)


async def watch() -> None:
    """Log stalls of the event loop and, every hour, how the server is doing."""
    gc_timer = _GcTimer()
    gc.callbacks.append(gc_timer)
    started = time.monotonic()
    next_report = started + REPORT_EVERY
    next_stream_report = started + STREAM_REPORT_EVERY
    worst, stalls = 0.0, 0
    try:
        while True:
            before = time.perf_counter()
            await asyncio.sleep(TICK)
            late = time.perf_counter() - before - TICK
            worst = max(worst, late)
            if late >= STALL:
                stalls += 1
                if late >= 5 * STALL:
                    _LOGGER.info("Server stalled for %.0f ms", late * 1000)
            now = time.monotonic()
            if now >= next_stream_report:
                line = STREAM_STATS.report()
                if line:
                    _LOGGER.info("Stream trouble in the last %.0f s: %s",
                                 STREAM_REPORT_EVERY, line)
                STREAM_STATS.reset()
                next_stream_report = now + STREAM_REPORT_EVERY
            if now >= next_report:
                memory = _memory_mb()
                _LOGGER.info(
                    "Health: up %.1f h, longest stall %.0f ms, %d stall(s) over %.0f ms, "
                    "%d full collection(s) (longest %.0f ms), %d task(s), %d thread(s)%s",
                    (now - started) / 3600, worst * 1000, stalls, STALL * 1000, gc_timer.count,
                    gc_timer.longest * 1000, len(asyncio.all_tasks()), threading.active_count(),
                    f", {memory:.0f} MB" if memory is not None else "")
                next_report = now + REPORT_EVERY
                worst, stalls = 0.0, 0
                gc_timer.count, gc_timer.longest = 0, 0.0
    finally:
        gc.callbacks.remove(gc_timer)
