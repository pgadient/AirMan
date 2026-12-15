"""Play on DLNA (UPnP AV) media renderers, e.g. internet radios.

A renderer fetches the audio itself: AirMan opens a small HTTP server for the
time of one song and tells the renderer (SetAVTransportURI + Play) to fetch it.
The address holds a random token and only the renderer's own IP address may
fetch it; the server only listens while that song plays.

The audio is the same raw PCM the AirPlay speakers get (big-endian 16 bit,
44.1 kHz, stereo = "audio/L16"), so no extra encoder is needed. AirMan sends a
few seconds ahead and then in real time, so a renderer in a group stays about
that far behind the AirPlay speakers.

Radios with a Frontier Silicon module (UNDOK app) also have their own control
interface (FSAPI). AirMan uses it to switch such a radio on and to its network
player before playing, and afterwards back to DAB (if it has DAB) and to standby,
unless someone switched it to another source in the meantime.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import socket
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse
from xml.sax.saxutils import escape

import aiohttp

from .airplay import BYTES_PER_SECOND, CHANNELS, SAMPLE_SIZE

_LOGGER = logging.getLogger(__name__)

SSDP_ADDRESS = ("239.255.255.250", 1900)
AVTRANSPORT = "urn:schemas-upnp-org:service:AVTransport:1"
RENDERING = "urn:schemas-upnp-org:service:RenderingControl:1"
CONNECTION = "urn:schemas-upnp-org:service:ConnectionManager:1"
MIME = "audio/L16;rate=44100;channels=2"
PROTOCOL_INFO = f"http-get:*:{MIME}:DLNA.ORG_PN=LPCM"
FSAPI_PIN = "1234"  # the factory PIN of Frontier Silicon radios
PLAYER_MODE = "DMR"  # their mode for playing what a DLNA controller sends
AHEAD_SECONDS = 3.0  # sent ahead of real time; about what the renderer buffers
CONNECT_TIMEOUT = 20.0  # for the renderer to fetch the stream after Play
RECONNECT_TIMEOUT = 6.0  # a renderer may drop the connection and fetch again
CHUNK = 4096 - 4096 % (CHANNELS * SAMPLE_SIZE)
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=5)
_UPNP = "{urn:schemas-upnp-org:device-1-0}"


@dataclass
class Renderer:
    udn: str
    name: str
    address: str
    location: str
    avtransport: str
    rendering: str | None
    fsapi: str | None = None


def clean_name(name: str) -> str:
    """'Teufel Radio 3sixty a1b2c3d4e5f6' -> 'Teufel Radio 3sixty' (drops a MAC)."""
    return re.sub(r"\s+[0-9a-fA-F]{12}$", "", name.strip()) or name.strip()


# ----- discovery ----------------------------------------------------------------

class _SsdpProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.locations: set[str] = set()

    def datagram_received(self, data: bytes, addr: Any) -> None:
        match = re.search(rb"(?im)^location:\s*(\S+)", data)
        if match:
            location = match.group(1).decode("ascii", "replace")
            if urlparse(location).scheme == "http":
                self.locations.add(location)


async def discover(timeout: float = 3.0) -> list[Renderer]:
    """Find renderers on the local network that can play AirMan's PCM."""
    loop = asyncio.get_running_loop()
    query = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
             f"MX: {max(1, int(timeout) - 1)}\r\nST: ssdp:all\r\n\r\n").encode()
    transport, protocol = await loop.create_datagram_endpoint(
        _SsdpProtocol, local_addr=("0.0.0.0", 0), family=socket.AF_INET)
    try:
        for _ in range(2):
            transport.sendto(query, SSDP_ADDRESS)
            await asyncio.sleep(0.2)
        await asyncio.sleep(timeout)
    finally:
        transport.close()
    async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
        found = await asyncio.gather(*(_describe(session, loc) for loc in protocol.locations),
                                     return_exceptions=True)
        fsapi = {host: url for kind, host, url in
                 (f for f in found if isinstance(f, tuple) and f[0] == "fsapi")}
        renderers = {r.udn: r for r in found if isinstance(r, Renderer)}
        result = []
        for renderer in renderers.values():
            renderer.fsapi = fsapi.get(renderer.address)
            if await _plays_pcm(session, renderer):
                result.append(renderer)
            else:
                _LOGGER.debug("DLNA: %s can not play %s, skipped", renderer.name, MIME)
    return result


async def _describe(session: aiohttp.ClientSession, location: str) -> Any:
    async with session.get(location) as response:
        body = await response.read()
    root = ET.fromstring(body)
    host = urlparse(location).hostname or ""
    if root.tag == "netRemote":  # a Frontier Silicon radio's FSAPI
        url = root.findtext("webfsapi") or ""
        return ("fsapi", host, url) if url.startswith("http://") else None
    device = root.find(f"{_UPNP}device")
    if device is None or "MediaRenderer" not in (device.findtext(f"{_UPNP}deviceType") or ""):
        return None
    services = {}
    for service in device.iter(f"{_UPNP}service"):
        kind = service.findtext(f"{_UPNP}serviceType") or ""
        control = service.findtext(f"{_UPNP}controlURL") or ""
        services[kind.rsplit(":", 1)[0] + ":1"] = urljoin(location, control)
    if AVTRANSPORT not in services:
        return None
    udn = (device.findtext(f"{_UPNP}UDN") or "").removeprefix("uuid:").strip()
    if not udn:
        return None
    return Renderer(udn=udn, name=clean_name(device.findtext(f"{_UPNP}friendlyName") or host),
                    address=host, location=location, avtransport=services[AVTRANSPORT],
                    rendering=services.get(RENDERING))


async def _plays_pcm(session: aiohttp.ClientSession, renderer: Renderer) -> bool:
    control = renderer.avtransport.replace("AVTransport", "ConnectionManager")
    try:
        reply = await _soap(session, control, CONNECTION, "GetProtocolInfo", {})
    except Exception:  # noqa: BLE001
        return False
    return "audio/L16" in reply


async def describe(location: str) -> Renderer | None:
    """Read one renderer again (after a restart of the renderer, ...)."""
    async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
        found = await _describe(session, location)
    return found if isinstance(found, Renderer) else None


# ----- control -------------------------------------------------------------------

async def _soap(session: aiohttp.ClientSession, url: str, service: str, action: str,
                args: dict[str, Any]) -> str:
    body = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args.items())
    envelope = ('<?xml version="1.0" encoding="utf-8"?>'
                '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                f'<u:{action} xmlns:u="{service}">{body}</u:{action}></s:Body></s:Envelope>')
    headers = {"Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{service}#{action}"'}
    async with session.post(url, data=envelope.encode(), headers=headers) as response:
        text = await response.text()
        if response.status != 200:
            raise ConnectionError(f"{action} failed ({response.status})")
        return text


class _Audio:
    def __init__(self, device: "DlnaDevice") -> None:
        self._device = device

    async def set_volume(self, volume: float) -> None:
        await self._device.call(RENDERING, "SetVolume", {
            "InstanceID": 0, "Channel": "Master", "DesiredVolume": round(volume)})


class DlnaDevice:
    """A connected renderer; looks like pyatv's AppleTV where AirMan needs it."""

    def __init__(self, renderer: Renderer) -> None:
        self.renderer = renderer
        self.audio = _Audio(self)
        self.remote_control = self
        self.playing: DlnaSession | None = None
        self._session = aiohttp.ClientSession(timeout=HTTP_TIMEOUT)

    async def stop(self) -> None:
        """Stop now, without playing out what the renderer buffered."""
        if self.playing is not None:
            self.playing.stop()
        await self.call(AVTRANSPORT, "Stop", {"InstanceID": 0})

    async def call(self, service: str, action: str, args: dict[str, Any]) -> str:
        url = self.renderer.avtransport if service == AVTRANSPORT else self.renderer.rendering
        if url is None:
            raise ConnectionError(f"{self.renderer.name}: no {action}")
        return await _soap(self._session, url, service, action, args)

    async def power_on(self) -> None:
        """Wake a Frontier Silicon radio from standby (it ignores DLNA there) and
        switch it to its network player."""
        fsapi = self.renderer.fsapi
        if not fsapi:
            return
        try:
            fs = _Fsapi(self._session, fsapi)
            if await fs.get("netRemote.sys.power") != 1:
                await fs.set("netRemote.sys.power", 1)
                _LOGGER.info("%s: switched on", self.renderer.name)
                await asyncio.sleep(3)  # it needs a moment before it accepts DLNA
            modes = await fs.modes()
            player = modes.get(PLAYER_MODE)
            if player is not None and await fs.get("netRemote.sys.mode") != player:
                await fs.set("netRemote.sys.mode", player)
                await asyncio.sleep(1)
        except Exception:  # noqa: BLE001 - DLNA may still work
            _LOGGER.debug("%s: switching on failed", self.renderer.name, exc_info=True)

    def open_session(self, name: str) -> "DlnaSession":
        return DlnaSession(self, name)

    def close(self) -> None:
        asyncio.ensure_future(self._session.close())


class _Fsapi:
    """The few FSAPI calls AirMan needs."""

    def __init__(self, session: aiohttp.ClientSession, url: str) -> None:
        self._session, self._url = session, url

    async def _call(self, path: str, **params: Any) -> str:
        async with self._session.get(f"{self._url}/{path}",
                                     params={"pin": FSAPI_PIN, **params}) as response:
            text = await response.text()
        if "<status>FS_OK</status>" not in text:
            raise ConnectionError(f"FSAPI {path.split('/')[0]} refused")
        return text

    async def get(self, node: str) -> int:
        text = await self._call(f"GET/{node}")
        match = re.search(r"<value><[a-z0-9]+>(\d+)<", text)
        if match is None:
            raise ConnectionError(f"FSAPI {node}: no number")
        return int(match.group(1))

    async def set(self, node: str, value: int) -> None:
        await self._call(f"SET/{node}", value=str(value))

    async def modes(self) -> dict[str, int]:
        """Mode ids ("DAB", "DMR", ...) and the numbers that select them."""
        text = await self._call("LIST_GET_NEXT/netRemote.sys.caps.validModes/-1", maxItems="40")
        return {m.group(2): int(m.group(1)) for m in re.finditer(
            r'<item key="(\d+)">\s*<field name="id"><c8_array>([^<]*)</c8_array>', text)}


async def standby(renderer: Renderer) -> None:
    """After playing: a Frontier Silicon radio back to DAB (if it has DAB) and
    to standby. Nothing happens if someone switched it to another source."""
    if not renderer.fsapi:
        return
    async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
        fs = _Fsapi(session, renderer.fsapi)
        if await fs.get("netRemote.sys.power") != 1:
            return
        modes = await fs.modes()
        if modes.get(PLAYER_MODE) != await fs.get("netRemote.sys.mode"):
            return
        if "DAB" in modes:
            await fs.set("netRemote.sys.mode", modes["DAB"])
            await asyncio.sleep(2)
        await fs.set("netRemote.sys.power", 0)
    _LOGGER.info("%s: back to %sstandby", renderer.name, "DAB and " if "DAB" in modes else "")


def _local_address(remote: str) -> str:
    """Our address in the network the renderer is in."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((remote, 9))  # no packet is sent
        return probe.getsockname()[0]


class DlnaSession:
    """One song on a renderer; same interface as airplay.RaopSession."""

    def __init__(self, device: DlnaDevice, name: str) -> None:
        self.name = name
        self._device = device
        self._stopped = asyncio.Event()
        self._server: asyncio.Server | None = None
        self._writer: asyncio.Task | None = None
        self._ended = asyncio.Event()  # the source ran out (or we stopped)
        self._connected = asyncio.Event()
        self._sent = 0
        self._started = 0.0

    async def setup(self) -> None:
        await self._device.power_on()

    async def play(self, source: Any, volume: float, start_ts: int | None = None) -> None:
        renderer = self._device.renderer
        self._device.playing = self
        token = secrets.token_urlsafe(18)
        host = _local_address(renderer.address)
        self._server = await asyncio.start_server(
            lambda r, w: self._serve(r, w, token, source), host=host, port=0)
        port = self._server.sockets[0].getsockname()[1]
        url = f"http://{host}:{port}/{token}.pcm"
        title = escape((await source.get_metadata()).title or "AirMan")
        didl = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" '
                'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
                f'<item id="airman" parentID="0" restricted="1"><dc:title>{title}</dc:title>'
                '<upnp:class>object.item.audioItem.musicTrack</upnp:class>'
                f'<res protocolInfo="{PROTOCOL_INFO}">{escape(url)}</res></item></DIDL-Lite>')
        try:
            await self._device.audio.set_volume(volume)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("%s: volume before playing failed", self.name, exc_info=True)
        await self._device.call(AVTRANSPORT, "SetAVTransportURI", {
            "InstanceID": 0, "CurrentURI": url, "CurrentURIMetaData": didl})
        await self._device.call(AVTRANSPORT, "Play", {"InstanceID": 0, "Speed": 1})
        try:
            await asyncio.wait_for(self._first(self._connected), CONNECT_TIMEOUT)
        except asyncio.TimeoutError:
            raise ConnectionError(f"{self.name} did not fetch the stream") from None
        while not self._stopped.is_set():
            if self._ended.is_set():
                # Let the renderer play what it buffered before the next song starts.
                ahead = self._started + self._sent / BYTES_PER_SECOND - time.monotonic()
                await self._first(self._stopped, timeout=max(0.0, ahead))
                return
            if self._writer is None or self._writer.done():
                # Dropped: fetching again soon, or someone switched the radio over.
                self._connected.clear()
                if not await self._first(self._connected, timeout=RECONNECT_TIMEOUT):
                    _LOGGER.info("%s: the renderer stopped fetching", self.name)
                    return
                continue
            await self._first(self._stopped, timeout=0.5)

    async def _first(self, event: asyncio.Event, timeout: float | None = None) -> bool:
        try:
            await asyncio.wait_for(event.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                     token: str, source: Any) -> None:
        peer = (writer.get_extra_info("peername") or ("",))[0]
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            method, path = (head.split(b"\r\n", 1)[0].decode("latin-1").split(" ") + ["", ""])[:2]
            if peer != self._device.renderer.address or path != f"/{token}.pcm":
                _LOGGER.warning("DLNA stream: refused %s from %s", method, peer)
                writer.write(b"HTTP/1.0 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                return
            writer.write(("HTTP/1.0 200 OK\r\n"
                          f"Content-Type: {MIME}\r\n"
                          "transferMode.dlna.org: Streaming\r\n"
                          "contentFeatures.dlna.org: DLNA.ORG_PN=LPCM;DLNA.ORG_OP=00;"
                          "DLNA.ORG_FLAGS=01700000000000000000000000000000\r\n"
                          "Cache-Control: no-cache\r\nConnection: close\r\n\r\n").encode())
            if method != "GET":
                return
            if self._writer is not None and not self._writer.done():
                self._writer.cancel()  # a new fetch replaces the old one
            self._writer = asyncio.current_task()
            self._connected.set()
            _LOGGER.debug("%s: fetching the stream", self.name)
            await self._send(writer, source)
        except (ConnectionError, OSError, asyncio.IncompleteReadError, asyncio.TimeoutError,
                asyncio.LimitOverrunError):
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def _send(self, writer: asyncio.StreamWriter, source: Any) -> None:
        if not self._started:
            self._started = time.monotonic()
        frames = CHUNK // (CHANNELS * SAMPLE_SIZE)
        while not self._stopped.is_set():
            # Stay AHEAD_SECONDS ahead of real time, no more.
            ahead = self._started + self._sent / BYTES_PER_SECOND - time.monotonic()
            if ahead > AHEAD_SECONDS:
                await asyncio.sleep(min(0.5, ahead - AHEAD_SECONDS))
                continue
            data = await source.readframes(frames)
            if not data:
                self._ended.set()
                return
            writer.write(data)
            await writer.drain()
            self._sent += len(data)

    def stop(self) -> None:
        self._stopped.set()

    async def close(self) -> None:
        self._stopped.set()
        if self._device.playing is self:
            self._device.playing = None
        if self._server is not None:
            self._server.close()
            self._server = None
        if self._writer is not None and not self._writer.done():
            self._writer.cancel()
        try:
            await self._device.call(AVTRANSPORT, "Stop", {"InstanceID": 0})
        except Exception:  # noqa: BLE001
            pass
