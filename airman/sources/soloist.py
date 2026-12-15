"""Spotify Soloist: Spotify's own headless player, plays Spotify on the speakers.

Soloist is closed source and may not be passed on, so AirMan downloads it from
Spotify itself (soloist-builds.spotifycdn.com), checks Spotify's signature on
Windows and macOS, and fetches a new build before the old one expires (builds
stop working 90 days after they were made). It needs the user's own Soloist API
key from the Spotify developer dashboard and is paired once from the Spotify app.

Soloist plays to a sound device, not to a pipe, so AirMan records it:

* Windows: helpers/airman-capture records only Soloist (Windows 10 build 20348+
  and 11), or on older Windows (Server 2019) everything the output device plays.
* Linux: Soloist plays into a silent PipeWire sink "airman_soloist", recorded
  with parec from its monitor.
* macOS: Soloist plays to the default output, which must be a loopback device
  such as BlackHole (config soloist_capture_device), recorded with ffmpeg.

AirMan steers Soloist through its local WebSocket API (127.0.0.1 only).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import aiohttp

from ..config import read_json, restrict_to_user, windows_tool, write_json_atomic
from .base import PreparedAudio, SourceError, ffmpeg_from_pcm

_LOGGER = logging.getLogger(__name__)

BUILD_URL = "https://soloist-builds.spotifycdn.com/"
BUILDS = {  # (sys.platform, machine) -> archive
    ("win32", "amd64"): "soloist_release_windows_x86_64.zip",
    ("win32", "x86_64"): "soloist_release_windows_x86_64.zip",
    ("linux", "x86_64"): "soloist_release_x86_64.tar.gz",
    ("linux", "amd64"): "soloist_release_x86_64.tar.gz",
    ("linux", "aarch64"): "soloist_release_arm64.tar.gz",
    ("linux", "arm64"): "soloist_release_arm64.tar.gz",
    ("linux", "armv7l"): "soloist_release_arm32.tar.gz",
    ("darwin", "arm64"): "soloist_release_osx_arm64.tar.gz",
}
DEVICE_NAME = "AirMan"
EXPIRES_DAYS = 90
RENEW_DAYS = 60  # fetch a new build well before the old one stops
CHECK_HOURS = 12  # how often to ask Spotify whether a newer build exists
MAX_DOWNLOAD = 300 * 1024 * 1024
PAIR_SECONDS = 120
START_SECONDS = 20  # for Soloist to start, sign in and begin playing
IDLE_SECONDS = 15  # stopped, paused or moved to another device this long ends the song
EXIT_EXPIRED = 10
LINUX_SINK = "airman_soloist"
PROCESS_LOOPBACK_BUILD = 20348  # Windows build with Application Loopback
API_KEY = re.compile(r"^[A-Za-z0-9_.~+/=-]{16,512}$")  # e.g. spak_...


class Soloist:
    def __init__(self, data_dir: Path, enabled: bool, ffmpeg: str | None,
                 capture_tool: str | None, mac_device: str = "") -> None:
        self.dir = data_dir / "soloist"
        self.enabled = enabled
        self._ffmpeg = ffmpeg
        self._capture_tool = capture_tool
        self._mac_device = mac_device
        self._state_path = self.dir / "state.json"
        state = read_json(self._state_path, {})
        self._state: dict[str, Any] = state if isinstance(state, dict) else {}
        self._lock = asyncio.Lock()
        self._pairing: asyncio.Task | None = None

    # ----- status --------------------------------------------------------------

    @property
    def archive(self) -> str | None:
        return BUILDS.get((sys.platform, platform.machine().lower()))

    @property
    def supported(self) -> bool:
        return self.enabled and self.archive is not None

    @property
    def has_key(self) -> bool:
        return bool(self._api_key())

    @property
    def paired(self) -> bool:
        return bool(self._state.get("paired")) and self.has_key

    @property
    def pairing(self) -> bool:
        return self._pairing is not None and not self._pairing.done()

    def info(self) -> dict[str, Any]:
        built = float(self._state.get("built") or 0)
        return {
            "supported": self.supported,
            "key": self.has_key,
            "paired": self.paired,
            "pairing": self.pairing,
            "expires": int(built + EXPIRES_DAYS * 86400) if built else None,
            "capture": self.capture_problem(),
        }

    def capture_problem(self) -> str | None:
        """Why AirMan can not record Soloist here, or None."""
        if sys.platform == "win32":
            if not self._capture_tool:
                return "airman-capture is missing"
            session = _disconnected_session()
            if session is not None:
                return ("this Windows session is disconnected (Remote Desktop closed), so "
                        "Windows gives Soloist no sound device. Sign in at the computer "
                        f"again, or end Remote Desktop with: tscon {session} /dest:console")
            return None
        if sys.platform == "linux":
            missing = [t for t in ("pactl", "parec") if not shutil.which(t)]
            return f"{' and '.join(missing)} missing (pulseaudio-utils)" if missing else None
        if sys.platform == "darwin":
            if not self._mac_device:
                return "set soloist_capture_device (e.g. BlackHole 2ch) in config.json"
            return None if self._ffmpeg else "ffmpeg is missing"
        return "not supported on this system"

    # ----- API key -------------------------------------------------------------

    def _api_key(self) -> str:
        try:
            key = (self.dir / "api_key").read_text(encoding="utf-8").strip()
        except OSError:
            return ""
        return key if API_KEY.match(key) else ""

    def set_api_key(self, key: str) -> None:
        key = key.strip()
        if not API_KEY.match(key):
            raise SourceError("That does not look like a Soloist API key")
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / "api_key"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(key, encoding="utf-8")
        restrict_to_user(tmp)
        os.replace(tmp, path)
        self._save(paired=False)  # a new key needs a new pairing
        _LOGGER.info("Soloist API key saved")

    def remove(self) -> None:
        for name in ("api_key", "data"):
            target = self.dir / name
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            elif target.exists():
                target.unlink()
        self._save(paired=False)
        _LOGGER.info("Soloist key and pairing removed")

    def _save(self, **changes: Any) -> None:
        self._state.update(changes)
        write_json_atomic(self._state_path, self._state)

    # ----- the program from Spotify ---------------------------------------------

    def _exe(self) -> Path | None:
        name = "soloist.exe" if os.name == "nt" else "soloist"
        found = sorted((self.dir / "bin").rglob(name)) if (self.dir / "bin").is_dir() else []
        return found[0] if found else None

    async def ensure(self) -> Path:
        """A Soloist build that does not expire soon, downloaded from Spotify if needed."""
        if not self.supported:
            raise SourceError("Spotify Soloist is not available for this system")
        async with self._lock:
            exe = self._exe()
            built = float(self._state.get("built") or 0)
            age = time.time() - built
            stale = exe is None or age > RENEW_DAYS * 86400
            if not stale and time.time() - float(self._state.get("checked") or 0) > CHECK_HOURS * 3600:
                try:
                    stale = await self._remote_built() > built + 60
                    self._save(checked=time.time())
                except (aiohttp.ClientError, TimeoutError, ValueError) as ex:
                    _LOGGER.info("Could not check for a new Soloist build: %s", ex)
            if stale:
                try:
                    await self._download()
                except (aiohttp.ClientError, TimeoutError, OSError, SourceError,
                        zipfile.BadZipFile, tarfile.TarError) as ex:
                    if exe is None or age > EXPIRES_DAYS * 86400:
                        raise SourceError(f"Could not download Spotify Soloist ({ex})") from None
                    _LOGGER.warning("Soloist update failed, keeping the current build: %s", ex)
            exe = self._exe()
            if exe is None:
                raise SourceError("Spotify Soloist is missing")
            return exe

    async def _remote_built(self) -> float:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.head(BUILD_URL + str(self.archive)) as resp:
                resp.raise_for_status()
                return parsedate_to_datetime(resp.headers["Last-Modified"]).timestamp()

    async def _download(self) -> None:
        archive = str(self.archive)
        self.dir.mkdir(parents=True, exist_ok=True)
        part = self.dir / (".part-" + archive)  # keeps .zip / .tar.gz for unpacking
        _LOGGER.info("Downloading Spotify Soloist from %s", BUILD_URL + archive)
        timeout = aiohttp.ClientTimeout(total=600)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(BUILD_URL + archive) as resp:
                resp.raise_for_status()
                built = parsedate_to_datetime(resp.headers["Last-Modified"]).timestamp()
                size = 0
                with part.open("wb") as f:
                    async for chunk in resp.content.iter_chunked(1 << 16):
                        size += len(chunk)
                        if size > MAX_DOWNLOAD:
                            raise SourceError("Soloist download is too large")
                        f.write(chunk)
        new = self.dir / "bin.new"
        shutil.rmtree(new, ignore_errors=True)
        try:
            await asyncio.to_thread(_extract, part, new)
            exe = next((p for p in new.rglob("soloist*") if p.name in ("soloist", "soloist.exe")), None)
            if exe is None:
                raise SourceError("The Soloist download has no program in it")
            if os.name != "nt":
                exe.chmod(0o755)
            await asyncio.to_thread(_verify, exe)
            old = self.dir / "bin"
            if old.exists():
                shutil.rmtree(old)  # fails while a Soloist still runs: keep that one
            os.replace(new, old)
        finally:
            part.unlink(missing_ok=True)
            shutil.rmtree(new, ignore_errors=True)
        self._save(built=built, checked=time.time())
        _LOGGER.info("Spotify Soloist installed (built %s)", time.strftime("%Y-%m-%d", time.localtime(built)))

    def _args(self, exe: Path) -> list[str]:
        return [str(exe), "--device-name", DEVICE_NAME, "--api-key", self._api_key(),
                "--data-dir", str(self.dir / "data"), "--cache-dir", str(self.dir / "cache"),
                "--cache-size", "300"]

    # ----- pairing -------------------------------------------------------------

    async def start_pairing(self) -> None:
        if not self.has_key:
            raise SourceError("Enter the Soloist API key first")
        if self.pairing:
            return
        exe = await self.ensure()
        proc = _start("soloist", [*self._args(exe), "--pair"], subprocess.DEVNULL, self._api_key())
        _LOGGER.info("Soloist pairing open for %ss", PAIR_SECONDS)

        async def pair() -> None:
            try:
                code = await asyncio.wait_for(asyncio.to_thread(proc.wait), PAIR_SECONDS)
            except TimeoutError:
                _LOGGER.info("Soloist pairing: nobody picked AirMan in the Spotify app")
                code = None
            finally:
                _stop(proc)
            if code == 0:
                self._save(paired=True)
                _LOGGER.info("Soloist paired")
            elif code == EXIT_EXPIRED:
                self._save(built=0)

        self._pairing = asyncio.create_task(pair())

    # ----- playing -------------------------------------------------------------

    async def play(self, uri: str, start: float) -> PreparedAudio:
        problem = self.capture_problem()
        if problem:
            raise SourceError(f"Soloist sound can not be recorded: {problem}")
        if not self.paired:
            raise SourceError("Pair Spotify Soloist first (Spotify tab)")
        if not self._ffmpeg:
            raise SourceError("ffmpeg is missing")
        exe = await self.ensure()
        data = self.dir / "data"
        (data / "ws.port").unlink(missing_ok=True)
        args = [*self._args(exe), "--initial-volume", "100", "--ws", "127.0.0.1:0"]
        if sys.platform == "linux":
            await asyncio.to_thread(_linux_sink)
            args += ["--pipewire-device", LINUX_SINK]
        player = _start("soloist", args, subprocess.DEVNULL, self._api_key())
        seen: dict[str, Any] = {}  # last status and position Soloist reported
        capture: subprocess.Popen | None = None
        session: aiohttp.ClientSession | None = None
        watcher: asyncio.Task | None = None

        def close() -> None:
            if watcher:
                watcher.cancel()
            _stop(player)
            if capture:
                _stop(capture)

        try:
            capture = self._start_capture(player.pid)
            assert capture.stdout is not None
            prepared = await ffmpeg_from_pcm(self._ffmpeg, capture.stdout)
            capture.stdout.close()  # ffmpeg holds its own copy now
            prepared.on_close = close
        except BaseException:
            close()
            raise
        try:
            port = await self._ws_port(player)
            session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None))
            ws = await session.ws_connect(f"ws://127.0.0.1:{port}", heartbeat=30)
            await _wait_for(ws, player, lambda m: m.get("type") == "auth_state"
                            and m.get("logged_in"), "Soloist did not sign in (pair it again)",
                            seen=seen)
            seek_ms = int(start * 1000) if start > 1 and uri.startswith("spotify:track:") else 0
            for command in ({"command": "set_repeat_track", "enabled": False},
                            {"command": "set_repeat_context", "enabled": False},
                            {"command": "set_shuffle", "enabled": False},
                            # Silent until it jumped, so the song's start is not heard first.
                            {"command": "set_volume", "volume": 0 if seek_ms else 100},
                            {"command": "play", "uri": uri}):
                await ws.send_json({"type": "command", **command})
            await _wait_for(ws, player, lambda m: _status(m) == "playing",
                            "Spotify did not start playing", seen=seen)
            if seek_ms:
                await _seek(ws, player, seek_ms, seen)
                await ws.send_json({"type": "command", "command": "set_volume", "volume": 100})
        except BaseException as ex:
            if session:
                await session.close()
            await prepared.close()
            if isinstance(ex, (aiohttp.ClientError, OSError)):
                raise SourceError(f"Soloist not reachable ({ex})") from None
            raise
        _LOGGER.info("Soloist plays %s", uri)
        assert capture is not None
        watcher = asyncio.create_task(self._watch(session, ws, player, capture, seen))
        return prepared

    def _start_capture(self, pid: int) -> subprocess.Popen:
        if sys.platform == "win32":
            assert self._capture_tool
            if sys.getwindowsversion().build >= PROCESS_LOOPBACK_BUILD:
                args = [self._capture_tool, "--pid", str(pid)]
            else:
                _LOGGER.info("Older Windows: recording everything the output device plays")
                args = [self._capture_tool, "--device"]
        elif sys.platform == "linux":
            args = ["parec", "-d", LINUX_SINK + ".monitor", "--raw", "--format=s16le",
                    "--rate=44100", "--channels=2"]
        else:
            assert self._ffmpeg
            args = [self._ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "warning",
                    "-f", "avfoundation", "-i", ":" + self._mac_device,
                    "-f", "s16le", "-ar", "44100", "-ac", "2", "pipe:1"]
        return _start("capture", args, subprocess.PIPE)

    async def _ws_port(self, player: subprocess.Popen) -> int:
        file = self.dir / "data" / "ws.port"
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            code = player.poll()
            if code is not None:
                if code == EXIT_EXPIRED:
                    self._save(built=0)
                    raise SourceError("Soloist build expired, try again (AirMan fetches a new one)")
                raise SourceError("Soloist stopped (see log)")
            try:
                return int(file.read_text(encoding="ascii").strip())
            except (OSError, ValueError):
                await asyncio.sleep(0.2)
        raise SourceError("Soloist did not start in time")

    async def _watch(self, session: aiohttp.ClientSession, ws: aiohttp.ClientWebSocketResponse,
                     player: subprocess.Popen, capture: subprocess.Popen,
                     seen: dict[str, Any]) -> None:
        """End the song once Soloist stops playing (song or playlist over, paused, or
        moved to another device): Soloist quits, so the recording ends too."""
        # It may have paused already while AirMan was still starting it (e.g. during a seek).
        idle_since: float | None = (None if seen.get("status") in (None, "playing")
                                    else time.monotonic())
        try:
            while player.poll() is None:
                try:
                    msg = await ws.receive_json(timeout=5)
                except TimeoutError:
                    msg = {}
                if not isinstance(msg, dict):
                    continue
                status = _status(msg)
                if msg.get("type") in ("auth_state", "device_changed") and msg.get("is_active") is False:
                    status = "inactive"
                if status == "playing":
                    idle_since = None
                elif status in ("idle", "paused", "inactive") and idle_since is None:
                    idle_since = time.monotonic()
                if idle_since is not None and time.monotonic() - idle_since > IDLE_SECONDS:
                    _LOGGER.info("Soloist no longer plays")
                    problem = self.capture_problem()
                    if problem:
                        _LOGGER.warning("Soloist can not play: %s", problem)
                    break
        except (aiohttp.ClientError, TypeError, ValueError) as ex:
            _LOGGER.info("Soloist connection ended: %s", ex)
        finally:
            await session.close()
            if player.poll() is None:
                player.terminate()
            # The Windows helper ends with Soloist; the others are stopped here.
            await asyncio.to_thread(_stop_later, capture)


def _status(msg: dict[str, Any]) -> str | None:
    if msg.get("type") in ("playback_state", "playback_changed"):
        return str(msg.get("status") or "")
    return None


def _position(msg: dict[str, Any]) -> tuple[int, float] | None:
    """(position in ms, speed) from a playback_state or position_sync message."""
    if msg.get("type") not in ("playback_state", "position_sync"):
        return None
    pos = msg.get("position")
    if not isinstance(pos, dict) or not isinstance(pos.get("position_ms"), (int, float)):
        return None
    return int(pos["position_ms"]), float(pos.get("speed") or 0)


async def _seek(ws: aiohttp.ClientWebSocketResponse, player: subprocess.Popen, ms: int,
                seen: dict[str, Any] | None = None) -> None:
    """Jump to ms. Soloist ignores a seek while it still loads the song, so wait until
    the position runs, then seek and check that it took; try again if not."""
    try:
        await _wait_for(ws, player, lambda m: (_position(m) or (0, 0))[1] > 0,
                        "no position", seconds=8, seen=seen)
    except SourceError as ex:
        if player.poll() is not None:
            raise
        _LOGGER.debug("Soloist position not reported yet: %s", ex)
    for attempt in range(1, 4):
        await ws.send_json({"type": "command", "command": "seek", "position_ms": ms})
        try:
            await _wait_for(ws, player, lambda m: (_position(m) or (0, 0))[0] >= ms - 3000,
                            "seek ignored", seconds=3, seen=seen)
            _LOGGER.debug("Soloist jumped to %ss (attempt %s)", ms // 1000, attempt)
            return
        except SourceError:
            if player.poll() is not None:
                raise
    _LOGGER.warning("Soloist did not jump to %ss", ms // 1000)


async def _wait_for(ws: aiohttp.ClientWebSocketResponse, player: subprocess.Popen,
                    check: Any, error: str, seconds: float = START_SECONDS,
                    seen: dict[str, Any] | None = None) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if player.poll() is not None:
            raise SourceError("Soloist stopped (see log)")
        try:
            msg = await ws.receive_json(timeout=max(0.1, deadline - time.monotonic()))
        except TimeoutError:
            break
        except TypeError:  # the connection closed
            raise SourceError("Soloist closed the connection") from None
        if isinstance(msg, dict):
            if seen is not None and _status(msg):
                seen["status"] = _status(msg)
            if msg.get("type") == "error":
                _LOGGER.info("Soloist: %s", str(msg.get("message"))[:200])
            if check(msg):
                return
    raise SourceError(error)


def _disconnected_session() -> int | None:
    """Id of this Windows session if it is disconnected (a closed Remote Desktop
    window): it has no sound devices then, so Soloist stalls and pauses. None if it
    is connected, or for the services session 0 (autostart as a server)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    wts = ctypes.WinDLL("wtsapi32")
    buf = wintypes.LPWSTR()
    size = wintypes.DWORD()
    session = wintypes.DWORD()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))             or session.value == 0:
        return None
    # WTS_CURRENT_SERVER_HANDLE, WTS_CURRENT_SESSION, WTSConnectState
    if not wts.WTSQuerySessionInformationW(None, wintypes.DWORD(0xFFFFFFFF), 8,
                                           ctypes.byref(buf), ctypes.byref(size)):
        return None
    try:
        state = ctypes.cast(buf, ctypes.POINTER(ctypes.c_int)).contents.value
    finally:
        wts.WTSFreeMemory(buf)
    return session.value if state == 4 else None  # WTSDisconnected


def _extract(archive: Path, target: Path) -> None:
    """Unpack only plain files, never outside the target folder."""
    target.mkdir(parents=True)
    root = target.resolve()

    def place(name: str) -> Path:
        path = (target / name).resolve()
        if root not in path.parents:
            raise SourceError(f"Unsafe path in the Soloist download: {name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                if not info.is_dir():
                    with z.open(info) as src, place(info.filename).open("wb") as dst:
                        shutil.copyfileobj(src, dst)
    else:
        with tarfile.open(archive, "r:gz") as t:
            for member in t.getmembers():
                if member.isfile():
                    src = t.extractfile(member)
                    assert src is not None
                    with src, place(member.name).open("wb") as dst:
                        shutil.copyfileobj(src, dst)


def _verify(exe: Path) -> None:
    """Only start Soloist when Spotify's code signature checks out (Windows, macOS)."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    if sys.platform == "win32":
        script = ("$s = Get-AuthenticodeSignature -LiteralPath $env:AIRMAN_VERIFY; "
                  "\"$($s.Status)|$($s.SignerCertificate.Subject)\"")
        powershell = windows_tool(r"WindowsPowerShell\v1.0\powershell.exe")
        out = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, text=True, timeout=60, creationflags=flags,
                             env={**os.environ, "AIRMAN_VERIFY": str(exe)}).stdout.strip()
        status, _, subject = out.partition("|")
        if status != "Valid" or "O=Spotify AB" not in subject:
            raise SourceError(f"Soloist is not signed by Spotify ({out[:200]})")
    elif sys.platform == "darwin":
        check = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(exe)],
                               capture_output=True, text=True, timeout=60)
        about = subprocess.run(["/usr/bin/codesign", "-dv", "--verbose=2", str(exe)],
                               capture_output=True, text=True, timeout=60).stderr
        if check.returncode != 0 or "Authority=Developer ID Application: Spotify" not in about:
            raise SourceError("Soloist is not signed by Spotify")
    else:
        _LOGGER.info("Soloist on Linux has no signature to check; it came from %s", BUILD_URL)


def _linux_sink() -> None:
    """A silent PipeWire/PulseAudio output just for Soloist."""
    sinks = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True,
                           text=True, timeout=10).stdout
    if not any(line.split("\t")[1:2] == [LINUX_SINK] for line in sinks.splitlines()):
        subprocess.run(["pactl", "load-module", "module-null-sink", f"sink_name={LINUX_SINK}",
                        "sink_properties=device.description=AirMan-Soloist"],
                       capture_output=True, timeout=10, check=True)


def _stop_later(proc: subprocess.Popen) -> None:
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        _stop(proc)


def _start(label: str, args: list[str], stdout: int, secret: str = "") -> subprocess.Popen:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=stdout,
                            stderr=subprocess.PIPE, creationflags=flags)
    _LOGGER.debug("%s (pid %s) started", label, proc.pid)
    threading.Thread(target=_log_lines, args=(label, proc, secret), daemon=True).start()
    return proc


def _log_lines(label: str, proc: subprocess.Popen, secret: str) -> None:
    assert proc.stderr is not None
    for line in proc.stderr:
        text = line.decode("utf-8", "replace").rstrip()
        if secret:
            text = text.replace(secret, "***")  # never the API key in the log
        text = text[:500]
        if text:
            _LOGGER.info("%s (pid %s): %s", label, proc.pid, text)


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
