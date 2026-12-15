"""Multiroom groups: one source on several speakers in sync."""

from __future__ import annotations

import asyncio
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pyatv.interface import MediaMetadata

from airman import airplay
from airman.config import write_json_atomic
from airman.player import GroupSpeaker, Speaker, SpeakerManager
from airman.sources import Track


def _frames(*pairs: tuple[int, int]) -> bytes:
    """Big-endian 16 bit stereo frames."""
    return b"".join(struct.pack(">hh", left, right) for left, right in pairs)


class SplitterTests(unittest.IsolatedAsyncioTestCase):
    async def test_stereo_left_and_right_outputs(self) -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(_frames((100, -200), (300, -400)))
        reader.feed_eof()
        source = airplay.PcmSource(reader, MediaMetadata(title="t"))
        splitter = airplay.ChannelSplitter(source, channels=[None, 0, 1])
        stereo, left, right = splitter.sides
        self.assertEqual(await stereo.readframes(2), _frames((100, -200), (300, -400)))
        self.assertEqual(await left.readframes(2), _frames((100, 100), (300, 300)))
        self.assertEqual(await right.readframes(2), _frames((-200, -200), (-400, -400)))
        await source.close()

    async def test_gain_per_output(self) -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(_frames((1000, 1000)))
        reader.feed_eof()
        source = airplay.PcmSource(reader, MediaMetadata(title="t"))
        splitter = airplay.ChannelSplitter(source, gains=lambda: [1.0, 0.5],
                                           channels=[None, None])
        full, half = splitter.sides
        self.assertEqual(await full.readframes(1), _frames((1000, 1000)))
        self.assertEqual(await half.readframes(1), _frames((500, 500)))
        await source.close()


class _FakeSession:
    """Stands in for a RAOP session; 'fail' ends with an error right away."""

    instances: list["_FakeSession"] = []

    def __init__(self, atv, name: str) -> None:
        self.name, self.fail, self.stopped = name, atv == "fail", False
        _FakeSession.instances.append(self)

    async def setup(self) -> None:
        pass

    async def play(self, source, volume, start_ts=None) -> None:
        self.start_ts = start_ts
        if self.fail:
            raise ConnectionError("gone")
        while await source.readframes(352):
            await asyncio.sleep(0)

    def stop(self) -> None:
        self.stopped = True

    async def close(self) -> None:
        pass


class StreamMultiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        _FakeSession.instances = []
        patcher = mock.patch.object(airplay, "RaopSession", _FakeSession)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _source(self) -> airplay.PcmSource:
        reader = asyncio.StreamReader()
        reader.feed_data(_frames(*[(1, 2)] * 2000))
        reader.feed_eof()
        return airplay.PcmSource(reader, MediaMetadata(title="t"))

    async def test_group_plays_on_when_one_speaker_drops_out(self) -> None:
        outputs = [airplay.Output("ok", "A", None, 30), airplay.Output("fail", "B", None, 30),
                   airplay.Output("ok", "C", None, 30)]
        await airplay.stream_multi(outputs, self._source())  # no exception: A and C played
        starts = {s.start_ts for s in _FakeSession.instances if not s.fail}
        self.assertEqual(len(starts), 1)  # one shared start time: in sync

    async def test_pair_stops_when_one_side_fails(self) -> None:
        outputs = [airplay.Output("ok", "L", 0, 30), airplay.Output("fail", "R", 1, 30)]
        with self.assertRaises(ConnectionError):
            await airplay.stream_multi(outputs, self._source(), stop_all_on_end=True)

    async def test_error_when_every_speaker_fails(self) -> None:
        outputs = [airplay.Output("fail", "A", None, 30), airplay.Output("fail", "B", None, 30)]
        with self.assertRaises(ConnectionError):
            await airplay.stream_multi(outputs, self._source())


class GroupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.manager = SpeakerManager(sources=None, data_dir=Path(self._tmp.name))  # type: ignore[arg-type]
        for ident in ("kids", "bath", "living"):
            speaker = Speaker(self.manager, ident, {"name": ident})
            speaker.online = True
            self.manager.speakers[ident] = speaker
        self.kids, self.bath, self.living = (self.manager.speakers[i]
                                             for i in ("kids", "bath", "living"))

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    def _playing(self, speaker: Speaker) -> None:
        speaker.status = "playing"
        speaker.queue = [Track("youtube", "https://youtu.be/abcdefghijk", "Lullaby")]
        speaker.index = 0

    async def _group(self, *members: str, name: str = "Upstairs"):
        return await self.manager.save_group("", name, list(members))

    async def test_group_plays_on_its_speakers(self) -> None:
        group = await self._group("kids", "bath")
        self.assertEqual(group.stream_members(), [self.kids, self.bath])
        self.assertTrue(group.online)
        self.assertIs(self.manager.playback_target(self.bath), self.bath)  # nothing plays yet
        self._playing(group)
        # The bath card controls what the group plays, and shows it.
        self.assertIs(self.manager.playback_target(self.bath), group)
        shown = self.bath.to_dict()
        self.assertEqual((shown["status"], shown["track"]["title"]), ("playing", "Lullaby"))
        self.assertEqual(shown["in_group"], {"id": group.id, "name": "Upstairs"})
        self.assertEqual(shown["volume"], self.bath.volume)  # its own volume
        self.assertIs(self.manager.playback_target(self.living), self.living)
        self.assertEqual([m["id"] for m in group.to_dict()["group"]["members"]], ["kids", "bath"])

    async def test_a_speaker_can_be_in_several_groups(self) -> None:
        upstairs = await self._group("kids", "bath")
        house = await self._group("kids", "bath", "living", name="House")
        self.assertEqual({g.id for g in self.manager.groups()}, {upstairs.id, house.id})

    async def test_playing_on_a_speaker_of_a_group_lets_the_group_go_on(self) -> None:
        group = await self._group("kids", "bath")
        self._playing(group)
        with mock.patch.object(Speaker, "play", autospec=True) as play:
            await self.manager.stop_conflicts(self.kids)
        self.assertEqual(group.borrowed, {"kids"})
        play.assert_awaited_once()
        self.assertIs(play.await_args.args[0], group)  # restarts on the bath only
        self.assertEqual(group.stream_members(), [self.bath])
        self.assertIs(self.manager.playback_target(self.kids), self.kids)

    async def test_group_stops_when_its_last_speaker_is_taken(self) -> None:
        group = await self._group("kids")
        self._playing(group)
        with mock.patch.object(Speaker, "stop", autospec=True) as stop:
            self.assertTrue(await self.manager.release(self.kids))
        self.assertIs(stop.await_args.args[0], group)

    async def test_one_speaker_unlinked_and_linked_again_while_the_group_plays(self) -> None:
        group = await self._group("kids", "bath")
        with self.assertRaises(ValueError):  # only while the group plays
            await self.manager.set_linked(group, "kids", False)
        self._playing(group)
        with mock.patch.object(Speaker, "play", autospec=True) as play:
            await self.manager.set_linked(group, "kids", False)
        self.assertEqual(group.borrowed, {"kids"})
        self.assertIs(play.await_args.args[0], group)  # plays on with the bath only
        self.assertEqual(group.members, ["kids", "bath"])  # the group itself stays
        self._playing(self.kids)  # now plays something else
        with mock.patch.object(Speaker, "stop", autospec=True) as stop:
            await self.manager.set_linked(group, "kids", True)
        self.assertEqual(group.borrowed, set())
        self.assertIn(self.kids, [c.args[0] for c in stop.await_args_list])
        with self.assertRaises(ValueError):
            await self.manager.set_linked(group, "living", False)

    async def test_speakers_taken_out_stay_out_after_a_restart(self) -> None:
        group = await self._group("kids", "bath")
        self._playing(group)
        with mock.patch.object(Speaker, "play", autospec=True):
            await self.manager.set_linked(group, "kids", False)
        again = SpeakerManager(sources=None, data_dir=Path(self._tmp.name))  # type: ignore[arg-type]
        self.assertEqual(again.speakers[group.id].borrowed, {"kids"})
        self.manager.claim(group)  # something new: all speakers again, also saved
        again = SpeakerManager(sources=None, data_dir=Path(self._tmp.name))  # type: ignore[arg-type]
        self.assertEqual(again.speakers[group.id].borrowed, set())

    async def test_starting_a_group_takes_its_speakers_back(self) -> None:
        group = await self._group("kids", "bath")
        group.borrowed = {"kids"}
        self._playing(self.kids)
        self.manager.claim(group)
        with mock.patch.object(Speaker, "stop", autospec=True) as stop:
            await self.manager.stop_conflicts(group)
        self.assertEqual(group.borrowed, set())
        self.assertIs(stop.await_args.args[0], self.kids)

    async def test_group_validation(self) -> None:
        with self.assertRaises(ValueError):
            await self._group("kids", name="  ")
        with self.assertRaises(ValueError):
            await self._group("nope")
        with self.assertRaises(ValueError):
            await self._group()
        group = await self._group("kids")
        with self.assertRaises(ValueError):
            await self._group(group.id)  # no groups in groups
        renamed = await self.manager.save_group(group.id, " Kids   room ", ["bath"])
        self.assertIs(renamed, group)
        self.assertEqual((group.name, group.members), ("Kids room", ["bath"]))
        await self.manager.delete_group(group.id)
        self.assertNotIn(group.id, self.manager.speakers)

    async def test_volume_goes_to_the_playing_group(self) -> None:
        group = await self._group("kids", "bath")
        self._playing(group)
        atv = mock.Mock()
        atv.audio.set_volume = mock.AsyncMock()
        group._outputs = [(atv, self.bath)]
        await self.bath.set_volume(20)
        atv.audio.set_volume.assert_awaited_with(20.0)
        await self.bath.set_muted(True)
        atv.audio.set_volume.assert_awaited_with(0.0)

    async def test_group_card_has_one_lock_for_its_sliders(self) -> None:
        group = await self._group("kids", "bath")
        self.bath.volume_locked = True  # locked on its own card only
        with mock.patch.object(self.manager, "apply_volume", mock.AsyncMock()):
            await group.set_member_volume("bath", 25)
            self.assertEqual(self.bath.volume, 25)
            with self.assertRaises(ValueError):
                await self.bath.set_volume(30)
            group.volume_locked = True
            with self.assertRaises(ValueError):
                await group.set_member_volume("kids", 10)
            with self.assertRaises(ValueError):
                group.volume_locked = False
                await group.set_member_volume("living", 10)  # not in the group

    async def test_pair_in_a_group_keeps_its_channels(self) -> None:
        pair = Speaker(self.manager, "pair-1", {"kind": "pair", "name": "Bed",
                                                "members": ["l", "r"], "left_id": "r"})
        self.assertEqual(pair.device_outputs(), [("r", 0), ("l", 1)])
        self.assertEqual(pair.devices(), {"l", "r"})
        self.assertEqual(self.kids.device_outputs(), [("kids", None)])

    async def test_stop_all_stops_only_playing_speakers(self) -> None:
        self._playing(self.kids)
        self._playing(self.living)
        with mock.patch.object(Speaker, "stop_and_forget", autospec=True) as stop:
            self.assertEqual(await self.manager.stop_all(), 2)
        self.assertEqual({c.args[0].id for c in stop.await_args_list}, {"kids", "living"})

    async def test_group_survives_a_restart(self) -> None:
        group = await self._group("kids", "living")
        again = SpeakerManager(sources=None, data_dir=Path(self._tmp.name))  # type: ignore[arg-type]
        self.assertIsInstance(again.speakers[group.id], GroupSpeaker)
        self.assertEqual(again.speakers[group.id].members, ["kids", "living"])

    async def test_numbered_groups_become_named_groups(self) -> None:
        write_json_atomic(Path(self._tmp.name) / "state.json", {"speakers": {
            "kids": {"name": "kids", "group": 2}, "bath": {"name": "bath", "group": 2},
            "living": {"name": "living", "group": 0}}})
        again = SpeakerManager(sources=None, data_dir=Path(self._tmp.name))  # type: ignore[arg-type]
        (group,) = again.groups()
        self.assertEqual((group.name, sorted(group.members)), ("Gruppe 2", ["bath", "kids"]))


if __name__ == "__main__":
    unittest.main()
