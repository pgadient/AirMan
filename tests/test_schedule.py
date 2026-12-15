"""Weekly timer: starting and stopping at the right minute, only on the chosen days."""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from airman.schedule import Scheduler, clean
from airman.sources.base import Track

RADIO = {"source": "radio", "ref": "https://radio.example/srf1", "title": "Radio SRF 1"}
MONDAY = dt.datetime(2026, 11, 2, 7, 30, 5)  # a Monday


class _Speaker:
    def __init__(self) -> None:
        self.name, self.online, self.status = "Küche", True, "idle"
        self.current: Track | None = None
        self.volume = 50.0
        self.play = mock.AsyncMock(side_effect=self._play)
        self.stop_and_forget = mock.AsyncMock(side_effect=self._stop)

    async def _play(self, tracks: list[Track]) -> None:
        self.status, self.current = "playing", tracks[0]

    async def _stop(self) -> None:
        self.status, self.current = "idle", None

    async def set_volume(self, volume: float) -> None:
        self.volume = volume

    def _current_track(self) -> Track | None:
        return self.current


class _Speakers:
    def __init__(self) -> None:
        self.speaker = _Speaker()

    def get(self, ident: str) -> _Speaker:
        if ident != "kitchen":
            raise KeyError(ident)
        return self.speaker

    def playback_target(self, speaker: _Speaker) -> _Speaker:
        return speaker

    def mark_used(self, speaker: _Speaker) -> None:
        pass

    def claim(self, speaker: _Speaker) -> None:
        pass


class _Sources:
    def track_from_dict(self, data: object) -> Track:
        return Track.from_dict(data)


class ScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.speakers = _Speakers()
        self.scheduler = Scheduler(Path(self._tmp.name), self.speakers, _Sources())

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    def _add(self, **changes) -> dict:
        entry = {"days": [0, 1, 2, 3, 4], "start": "07:30", "stop": "07:45",
                 "speaker": "kitchen", "track": RADIO, "volume": 20, **changes}
        return self.scheduler.save(entry)[-1]

    async def test_weekday_morning_radio(self) -> None:
        self._add()
        speaker = self.speakers.speaker
        await self.scheduler.tick(MONDAY)
        await self.scheduler.tick(MONDAY + dt.timedelta(seconds=15))  # only once
        speaker.play.assert_awaited_once()
        self.assertEqual(speaker.volume, 20)
        await self.scheduler.tick(MONDAY.replace(minute=45))
        speaker.stop_and_forget.assert_awaited_once()

    async def test_not_on_other_days_and_saved(self) -> None:
        self._add()
        await self.scheduler.tick(MONDAY + dt.timedelta(days=5))  # Saturday
        self.speakers.speaker.play.assert_not_awaited()
        again = Scheduler(Path(self._tmp.name), self.speakers, _Sources())
        self.assertEqual(len(again.entries()), 1)

    async def test_busy_speaker_is_not_interrupted(self) -> None:
        self._add()
        self.speakers.speaker.status = "playing"
        await self.scheduler.tick(MONDAY)
        self.speakers.speaker.play.assert_not_awaited()

    async def test_stop_leaves_other_music_alone(self) -> None:
        self._add()
        await self.scheduler.tick(MONDAY)
        self.speakers.speaker.current = Track(source="youtube", ref="other", title="x")
        await self.scheduler.tick(MONDAY.replace(minute=45))
        self.speakers.speaker.stop_and_forget.assert_not_awaited()

    async def test_stop_after_midnight_belongs_to_the_start_day(self) -> None:
        self._add(days=[4], start="23:30", stop="00:30")  # Friday night
        friday = MONDAY + dt.timedelta(days=4)
        await self.scheduler.tick(friday.replace(hour=23, minute=30))
        await self.scheduler.tick((friday + dt.timedelta(days=1)).replace(hour=0, minute=30))
        self.speakers.speaker.stop_and_forget.assert_awaited_once()

    async def test_disabled_timer_does_nothing(self) -> None:
        self._add(enabled=False)
        await self.scheduler.tick(MONDAY)
        self.speakers.speaker.play.assert_not_awaited()

    def test_invalid_entries(self) -> None:
        good = {"days": [0], "start": "07:30", "speaker": "kitchen", "track": RADIO}
        self.assertEqual(clean(good, _Sources())["stop"], "")
        for bad in ({"days": []}, {"start": "7:30"}, {"start": "25:00"}, {"stop": "07:30"},
                    {"speaker": ""}, {"track": {"source": "radio"}}):
            with self.assertRaises(ValueError):
                clean({**good, **bad}, _Sources())
        self.scheduler.save(good)
        self.assertEqual(self.scheduler.delete(self.scheduler.entries()[0]["id"]), [])


if __name__ == "__main__":
    unittest.main()
