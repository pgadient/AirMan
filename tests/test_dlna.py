"""DLNA renderers: the stream AirMan serves for them, without a real renderer."""

from __future__ import annotations

import asyncio
import re
import unittest
from unittest import mock

from pyatv.interface import MediaMetadata

from airman import dlna
from airman.airplay import BYTES_PER_SECOND, PcmSource


def _source(seconds: float) -> tuple[PcmSource, bytes]:
    data = bytes(range(256)) * int(BYTES_PER_SECOND * seconds / 256)
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return PcmSource(reader, MediaMetadata(title="Lullaby <3")), data


async def _fetch(url: str, path: str | None = None) -> tuple[bytes, bytes]:
    host, port, real = re.match(r"http://([^:]+):(\d+)(/.*)", url).groups()
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(f"GET {path or real} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
    head = await reader.readuntil(b"\r\n\r\n")
    body = await reader.read()
    writer.close()
    return head, body


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        renderer = dlna.Renderer(udn="u", name="Radio", address="127.0.0.1",
                                 location="http://127.0.0.1/dd.xml",
                                 avtransport="http://127.0.0.1/AVTransport/control",
                                 rendering="http://127.0.0.1/RenderingControl/control")
        self.device = dlna.DlnaDevice(renderer)
        self.calls: list[tuple[str, dict]] = []
        self.fetched: list[tuple[bytes, bytes]] = []
        self.fetch_path: str | None = None

        async def call(service, action, args):
            self.calls.append((action, args))
            if action == "SetAVTransportURI":
                self.url = args["CurrentURI"]
            if action == "Play":
                async def fetch() -> None:
                    if self.fetch_path:
                        self.fetched.append(await _fetch(self.url, self.fetch_path))
                    self.fetched.append(await _fetch(self.url))
                asyncio.create_task(fetch())
            return ""

        self.device.call = call  # type: ignore[method-assign]

    async def asyncTearDown(self) -> None:
        await self.device._session.close()

    async def test_renderer_fetches_the_whole_song(self) -> None:
        source, data = _source(0.5)
        session = self.device.open_session("Radio")
        await asyncio.wait_for(session.play(source, 30), 10)
        await session.close()
        await asyncio.sleep(0.05)
        head, body = self.fetched[-1]
        self.assertIn(b"200 OK", head)
        self.assertIn(dlna.MIME.encode(), head)
        self.assertEqual(body, data)
        actions = [a for a, _ in self.calls]
        self.assertEqual(actions, ["SetVolume", "SetAVTransportURI", "Play", "Stop"])
        self.assertEqual(self.calls[0][1]["DesiredVolume"], 30)
        self.assertIn("Lullaby &lt;3", self.calls[1][1]["CurrentURIMetaData"])
        await source.close()

    async def test_wrong_address_is_refused(self) -> None:
        source, data = _source(0.2)
        self.fetch_path = "/guessed.pcm"
        session = self.device.open_session("Radio")
        await asyncio.wait_for(session.play(source, 30), 10)
        await session.close()
        await asyncio.sleep(0.05)
        self.assertIn(b"404", self.fetched[0][0])
        self.assertEqual(self.fetched[0][1], b"")
        self.assertEqual(self.fetched[1][1], data)
        await source.close()

    async def test_stop_ends_right_away(self) -> None:
        source, _ = _source(30)
        session = self.device.open_session("Radio")
        task = asyncio.create_task(session.play(source, 30))
        await asyncio.sleep(0.5)
        await self.device.stop()
        await asyncio.wait_for(task, 2)
        await session.close()
        await source.close()

    async def test_no_fetch_is_an_error(self) -> None:
        source, _ = _source(0.2)
        session = self.device.open_session("Radio")
        with mock.patch.object(dlna, "CONNECT_TIMEOUT", 0.3), \
                mock.patch.object(asyncio, "create_task", lambda coro: coro.close()):
            with self.assertRaises(ConnectionError):
                await session.play(source, 30)
        await session.close()
        await source.close()


class _FakeFsapi:
    def __init__(self, mode: int, power: int = 1) -> None:
        self.values = {"netRemote.sys.mode": mode, "netRemote.sys.power": power}
        self.sets: list[tuple[str, int]] = []

    def __call__(self, session, url):
        return self

    async def get(self, node):
        return self.values[node]

    async def set(self, node, value):
        self.sets.append((node, value))
        self.values[node] = value

    async def modes(self):
        return {"IR": 0, "DMR": 2, "DAB": 4}


class StandbyTests(unittest.IsolatedAsyncioTestCase):
    renderer = dlna.Renderer(udn="u", name="Radio", address="127.0.0.1", location="",
                             avtransport="", rendering=None, fsapi="http://127.0.0.1/fsapi")

    async def _standby(self, fake: _FakeFsapi) -> None:
        with mock.patch.object(dlna, "_Fsapi", fake),                 mock.patch.object(dlna.asyncio, "sleep", mock.AsyncMock()):
            await dlna.standby(self.renderer)

    async def test_back_to_dab_and_standby(self) -> None:
        fake = _FakeFsapi(mode=2)
        await self._standby(fake)
        self.assertEqual(fake.sets, [("netRemote.sys.mode", 4), ("netRemote.sys.power", 0)])

    async def test_left_alone_when_switched_to_another_source(self) -> None:
        fake = _FakeFsapi(mode=0)  # someone listens to internet radio now
        await self._standby(fake)
        self.assertEqual(fake.sets, [])

    async def test_switched_on_and_to_the_player_before_playing(self) -> None:
        fake = _FakeFsapi(mode=4, power=0)
        device = dlna.DlnaDevice(self.renderer)
        with mock.patch.object(dlna, "_Fsapi", fake),                 mock.patch.object(dlna.asyncio, "sleep", mock.AsyncMock()):
            await device.power_on()
        await device._session.close()
        self.assertEqual(fake.sets, [("netRemote.sys.power", 1), ("netRemote.sys.mode", 2)])


class NameTests(unittest.TestCase):
    def test_mac_is_dropped(self) -> None:
        self.assertEqual(dlna.clean_name("Teufel Radio 3sixty a1b2c3d4e5f6"), "Teufel Radio 3sixty")
        self.assertEqual(dlna.clean_name("Kitchen"), "Kitchen")


if __name__ == "__main__":
    unittest.main()
