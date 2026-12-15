"""Spotify Soloist: download checks, renewal before expiry, API key and log safety."""

from __future__ import annotations

import io
import platform
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from airman.sources import soloist as soloist_module
from airman.sources.base import SourceError
from airman.sources.soloist import Soloist, _extract, _verify

KEY = "a" * 32


class SoloistTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.soloist = Soloist(self.dir, True, "ffmpeg", "airman-capture")
        # Spotify builds Soloist only for some systems (not for Intel Macs, say);
        # these tests are about AirMan's handling, so pretend this one is one of them.
        builds = mock.patch.dict(soloist_module.BUILDS, {
            (sys.platform, platform.machine().lower()): "soloist_release_x86_64.tar.gz"})
        builds.start()
        self.addCleanup(builds.stop)

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    def _fake_exe(self) -> None:
        name = "soloist.exe" if sys.platform == "win32" else "soloist"
        (self.dir / "soloist" / "bin").mkdir(parents=True)
        (self.dir / "soloist" / "bin" / name).write_bytes(b"x")

    def test_api_key_is_checked_and_kept_private(self) -> None:
        for bad in ("", "short", "with space " * 4, "a" * 600):
            with self.assertRaises(SourceError):
                self.soloist.set_api_key(bad)
        self.soloist.set_api_key("spak_" + "Ab1-x_" * 5)  # Spotify's format
        self.assertTrue(self.soloist.has_key)
        self.soloist._save(paired=True)
        self.soloist.set_api_key(KEY)
        self.assertTrue(self.soloist.has_key)
        self.assertFalse(self.soloist.paired)  # a new key needs a new pairing
        self.assertNotIn(KEY, str(self.soloist.info()))
        self.soloist.remove()
        self.assertFalse(self.soloist.has_key)

    async def test_fresh_build_is_used_without_download(self) -> None:
        self._fake_exe()
        self.soloist._save(built=time.time() - 86400, checked=time.time())
        with mock.patch.object(self.soloist, "_download") as download:
            await self.soloist.ensure()
        download.assert_not_called()

    async def test_old_build_is_renewed_before_it_expires(self) -> None:
        self._fake_exe()
        self.soloist._save(built=time.time() - 70 * 86400, checked=time.time())
        with mock.patch.object(self.soloist, "_download", mock.AsyncMock()) as download:
            await self.soloist.ensure()
        download.assert_awaited_once()

    async def test_newer_build_at_spotify_is_fetched(self) -> None:
        self._fake_exe()
        self.soloist._save(built=time.time() - 5 * 86400, checked=0)
        with mock.patch.object(self.soloist, "_remote_built", mock.AsyncMock(return_value=time.time())), \
                mock.patch.object(self.soloist, "_download", mock.AsyncMock()) as download:
            await self.soloist.ensure()
        download.assert_awaited_once()

    async def test_failed_update_keeps_a_still_valid_build(self) -> None:
        self._fake_exe()
        self.soloist._save(built=time.time() - 70 * 86400, checked=time.time())
        with mock.patch.object(self.soloist, "_download",
                               mock.AsyncMock(side_effect=OSError("offline"))):
            await self.soloist.ensure()
        self.soloist._save(built=time.time() - 91 * 86400)
        with mock.patch.object(self.soloist, "_download",
                               mock.AsyncMock(side_effect=OSError("offline"))):
            with self.assertRaises(SourceError):
                await self.soloist.ensure()

    def test_unsupported_or_disabled(self) -> None:
        self.assertFalse(Soloist(self.dir, False, None, None).supported)
        with mock.patch.object(soloist_module.platform, "machine", return_value="mips"):
            self.assertFalse(self.soloist.supported)

    @unittest.skipUnless(sys.platform == "win32", "Windows sessions")
    async def test_disconnected_remote_desktop_session_is_reported(self) -> None:
        with mock.patch.object(soloist_module, "_disconnected_session", return_value=3):
            problem = self.soloist.capture_problem()
            self.assertIn("tscon 3 /dest:console", problem or "")
            with self.assertRaises(SourceError):
                await (self.soloist.play("spotify:track:" + "a" * 22, 0))
        with mock.patch.object(soloist_module, "_disconnected_session", return_value=None):
            self.assertIsNone(self.soloist.capture_problem())


class ExtractTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_zip_with_path_outside_is_refused(self) -> None:
        archive = self.dir / "s.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("soloist.exe", b"ok")
            z.writestr("../evil.txt", b"bad")
        with self.assertRaises(SourceError):
            _extract(archive, self.dir / "out")
        self.assertFalse((self.dir / "evil.txt").exists())

    def test_tar_skips_links_and_keeps_files(self) -> None:
        archive = self.dir / "s.tar.gz"
        with tarfile.open(archive, "w:gz") as t:
            data = b"ok"
            info = tarfile.TarInfo("soloist")
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
            link = tarfile.TarInfo("link")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            t.addfile(link)
        _extract(archive, self.dir / "out")
        self.assertEqual((self.dir / "out" / "soloist").read_bytes(), b"ok")
        self.assertFalse((self.dir / "out" / "link").exists())

    @unittest.skipUnless(sys.platform == "win32", "Authenticode")
    def test_unsigned_program_is_refused(self) -> None:
        exe = self.dir / "soloist.exe"
        exe.write_bytes(b"MZ not really a program")
        with self.assertRaises(SourceError):
            _verify(exe)


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_downloaded_zip_is_unpacked_checked_and_installed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("soloist.exe", b"MZ")
                z.writestr("CHANGELOG.md", b"x")
            body = buf.getvalue()

            class Resp:
                headers = {"Last-Modified": "Thu, 29 Oct 2026 12:26:09 GMT"}
                content = mock.Mock()

                def raise_for_status(self) -> None:
                    pass

                async def __aenter__(self):
                    async def chunks(_size):
                        yield body
                    self.content.iter_chunked = chunks
                    return self

                async def __aexit__(self, *exc) -> None:
                    pass

            session = mock.MagicMock()
            session.__aenter__.return_value = session
            session.get.return_value = Resp()
            s = Soloist(Path(tmp), True, None, None)
            with mock.patch.object(soloist_module, "BUILDS", {(sys.platform, "x"): "soloist_release_windows_x86_64.zip"}),                     mock.patch.object(soloist_module.platform, "machine", return_value="x"),                     mock.patch.object(soloist_module.aiohttp, "ClientSession", return_value=session),                     mock.patch.object(soloist_module, "_verify") as verify:
                await s._download()
            verify.assert_called_once()
            self.assertTrue((Path(tmp) / "soloist" / "bin" / "soloist.exe").is_file())
            self.assertEqual(list((Path(tmp) / "soloist").glob(".part-*")), [])


class _FakeSoloistWs:
    """Answers like Soloist: the first seek while loading is ignored."""

    def __init__(self) -> None:
        self.inbox = [{"type": "position_sync", "position": {"position_ms": 0, "speed": 0.0}},
                      {"type": "position_sync", "position": {"position_ms": 400, "speed": 1.0}}]
        self.seeks = 0

    async def send_json(self, msg: dict) -> None:
        if msg.get("command") == "seek":
            self.seeks += 1
            pos = msg["position_ms"] if self.seeks > 1 else 900
            self.inbox.append({"type": "position_sync", "position": {"position_ms": pos, "speed": 1.0}})

    async def receive_json(self, timeout: float | None = None) -> dict:
        if not self.inbox:
            raise TimeoutError
        return self.inbox.pop(0)


class SeekTests(unittest.IsolatedAsyncioTestCase):
    async def test_seek_is_repeated_until_soloist_jumped(self) -> None:
        ws = _FakeSoloistWs()
        player = mock.Mock()
        player.poll.return_value = None
        await soloist_module._seek(ws, player, 92000)
        self.assertEqual(ws.seeks, 2)

    async def test_stopped_soloist_is_reported(self) -> None:
        player = mock.Mock()
        player.poll.return_value = 1
        with self.assertRaises(SourceError):
            await soloist_module._seek(_FakeSoloistWs(), player, 92000)


class LogTests(unittest.TestCase):
    def test_api_key_never_reaches_the_log(self) -> None:
        proc = mock.Mock(pid=1, stderr=[f"starting with key {KEY}\n".encode()])
        with self.assertLogs("airman.sources.soloist", "INFO") as logs:
            soloist_module._log_lines("soloist", proc, KEY)
        self.assertNotIn(KEY, "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
