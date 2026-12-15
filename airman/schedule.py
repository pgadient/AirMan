"""Weekly timer: play something on a speaker at set times, e.g. radio SRF 1 on
weekdays from 07:30 to 07:45. Times are the computer's local time."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .config import read_json, write_json_atomic

if TYPE_CHECKING:
    from .player import SpeakerManager
    from .sources import Sources

_LOGGER = logging.getLogger(__name__)

MAX_ENTRIES = 100
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
CHECK_SECONDS = 15
LATE_MINUTES = 2  # a start or stop is still done this late (e.g. after a busy moment)


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def clean(raw: Any, sources: "Sources") -> dict[str, Any]:
    """Check an entry from the web page; raises ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("Invalid timer")
    days = sorted({int(d) for d in raw.get("days") or [] if str(d).isdigit() and 0 <= int(d) <= 6})
    if not days:
        raise ValueError("Pick at least one day")
    start, stop = str(raw.get("start") or ""), str(raw.get("stop") or "")
    if not TIME.match(start) or (stop and not TIME.match(stop)) or stop == start:
        raise ValueError("Invalid time")
    speaker = str(raw.get("speaker") or "")[:200]
    if not speaker:
        raise ValueError("Pick a speaker")
    track = sources.track_from_dict(raw.get("track"))  # validates the source
    volume = raw.get("volume")
    if volume is not None:
        volume = max(0, min(100, int(volume)))
    ident = str(raw.get("id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,32}", ident):
        ident = secrets.token_urlsafe(9)
    return {"id": ident, "enabled": bool(raw.get("enabled", True)), "days": days,
            "start": start, "stop": stop, "speaker": speaker, "track": track.to_dict(),
            "volume": volume, "skip_busy": bool(raw.get("skip_busy", True))}


class Scheduler:
    def __init__(self, data_dir: Path, speakers: "SpeakerManager", sources: "Sources") -> None:
        self._path = data_dir / "schedule.json"
        self._speakers = speakers
        self._sources = sources
        raw = read_json(self._path, {})
        entries = raw.get("entries") if isinstance(raw, dict) else None
        self._entries: list[dict[str, Any]] = [e for e in entries or [] if isinstance(e, dict)]
        self._done: dict[str, str] = {}  # "id:start" / "id:stop" -> date already done
        self._task: asyncio.Task | None = None

    def entries(self) -> list[dict[str, Any]]:
        return list(self._entries)

    def save(self, raw: Any) -> list[dict[str, Any]]:
        entry = clean(raw, self._sources)
        for i, old in enumerate(self._entries):
            if old["id"] == entry["id"]:
                self._entries[i] = entry
                break
        else:
            if len(self._entries) >= MAX_ENTRIES:
                raise ValueError("Too many timers")
            self._entries.append(entry)
        self._entries.sort(key=lambda e: (e["start"], e["id"]))
        self._write()
        _LOGGER.info("Timer saved: %s %s-%s on %s", entry["track"].get("title"), entry["start"],
                     entry["stop"] or "…", entry["speaker"])
        return self.entries()

    def delete(self, ident: str) -> list[dict[str, Any]]:
        self._entries = [e for e in self._entries if e["id"] != ident]
        self._write()
        return self.entries()

    def _write(self) -> None:
        write_json_atomic(self._path, {"entries": self._entries})

    # ----- running ----------------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick(dt.datetime.now())
            except Exception:  # noqa: BLE001 - one bad timer must not stop the others
                _LOGGER.exception("Timer check failed")
            await asyncio.sleep(CHECK_SECONDS)

    async def tick(self, now: dt.datetime) -> None:
        minute = now.hour * 60 + now.minute
        today, weekday = now.date().isoformat(), now.weekday()
        for entry in list(self._entries):
            if not entry.get("enabled"):
                continue
            start = _minutes(entry["start"])
            if weekday in entry["days"] and 0 <= minute - start <= LATE_MINUTES \
                    and self._done.get(entry["id"] + ":start") != today:
                self._done[entry["id"] + ":start"] = today
                await self._start(entry)
            if entry.get("stop"):
                stop = _minutes(entry["stop"])
                # A stop before the start time belongs to the night after the start day.
                day = weekday if stop > start else (weekday - 1) % 7
                if day in entry["days"] and 0 <= minute - stop <= LATE_MINUTES \
                        and self._done.get(entry["id"] + ":stop") != today:
                    self._done[entry["id"] + ":stop"] = today
                    await self._stop(entry)

    async def _start(self, entry: dict[str, Any]) -> None:
        title = entry["track"].get("title")
        try:
            speaker = self._speakers.get(entry["speaker"])
        except KeyError:
            _LOGGER.info("Timer %s: speaker not found", title)
            return
        if entry.get("skip_busy") and self._speakers.playback_target(speaker).status in (
                "playing", "loading"):
            _LOGGER.info("Timer %s: %s already plays, not interrupted", title, speaker.name)
            return
        if not speaker.online:
            _LOGGER.info("Timer %s: %s is offline", title, speaker.name)
            return
        _LOGGER.info("Timer: %s on %s", title, speaker.name)
        if entry.get("volume") is not None:
            try:
                await speaker.set_volume(entry["volume"])
            except ValueError as ex:  # volume locked
                _LOGGER.info("Timer %s: volume not set (%s)", title, ex)
        track = await asyncio.to_thread(self._sources.track_from_dict, entry["track"])
        # On this speaker (or group) itself: a group playing there goes on without it.
        self._speakers.claim(speaker)
        await speaker.play([track])
        self._speakers.mark_used(speaker)

    async def _stop(self, entry: dict[str, Any]) -> None:
        try:
            speaker = self._speakers.get(entry["speaker"])
        except KeyError:
            return
        player = self._speakers.playback_target(speaker)
        current = player._current_track()
        # Only stop what the timer started, not something chosen since.
        if player.status in ("playing", "loading") and current is not None                 and current.ref == entry["track"].get("ref"):
            _LOGGER.info("Timer: stop %s on %s", entry["track"].get("title"), speaker.name)
            await player.stop_and_forget()
