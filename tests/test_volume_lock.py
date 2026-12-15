"""The volume lock: no accidental volume or mute changes."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from airman.player import Speaker, SpeakerManager


class VolumeLockTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.manager = SpeakerManager(sources=None, data_dir=Path(self._tmp.name))  # type: ignore[arg-type]
        self.speaker = Speaker(self.manager, "kids", {"name": "Kids", "volume": 30})
        self.manager.speakers["kids"] = self.speaker

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    async def test_locked_volume_and_mute_do_not_change(self) -> None:
        self.speaker.set_volume_locked(True)
        with self.assertRaises(ValueError):
            await self.speaker.set_volume(90)
        with self.assertRaises(ValueError):
            await self.speaker.set_muted(True)
        self.assertEqual((self.speaker.volume, self.speaker.muted), (30, False))
        self.assertTrue(self.speaker.to_dict()["volume_locked"])

    async def test_unlocked_again_works(self) -> None:
        self.speaker.set_volume_locked(True)
        self.speaker.set_volume_locked(False)
        await self.speaker.set_volume(50)
        self.assertEqual(self.speaker.volume, 50)

    async def test_lock_is_remembered(self) -> None:
        self.speaker.set_volume_locked(True)
        again = SpeakerManager(sources=None, data_dir=Path(self._tmp.name))  # type: ignore[arg-type]
        self.assertTrue(again.speakers["kids"].volume_locked)


if __name__ == "__main__":
    unittest.main()
