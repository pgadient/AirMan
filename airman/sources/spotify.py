"""Spotify search (Web API, with the user's own developer app) and playback
through Spotify's own player Soloist (see .soloist)."""

from __future__ import annotations

import logging
import re
from typing import Any

from ..spotify import SpotifyAccounts, SpotifyError
from .base import SPOTIFY_IMAGE, DownloadProgress, PreparedAudio, Source, SourceError, Track
from .soloist import Soloist

_LOGGER = logging.getLogger(__name__)

SEARCH_LIMIT = 10  # the most Spotify allows for development-mode apps
SPOTIFY_URI = re.compile(r"^spotify:(track|playlist|album):[A-Za-z0-9]{22}$")


class SpotifySource(Source):
    name = "spotify"
    label = "Spotify"

    def __init__(self, accounts: SpotifyAccounts, soloist: Soloist | None = None) -> None:
        self.accounts = accounts
        self._soloist = soloist

    paged = True

    async def search(self, query: str, page: int = 0) -> list[Track]:
        try:
            data = await self.accounts.api_get("/search", {
                "q": query, "type": "track,album,playlist", "limit": str(SEARCH_LIMIT),
                "offset": str(page * SEARCH_LIMIT)})
        except SpotifyError as ex:
            raise SourceError(str(ex)) from None
        tracks = [t for t in map(self._track, _items(data, "tracks")) if t]
        albums = [t for t in map(self._album, _items(data, "albums")) if t]
        playlists = [t for t in map(self._playlist, _items(data, "playlists")) if t]
        _LOGGER.debug("Spotify search %r: %d songs, %d albums, %d playlists", query,
                      len(tracks), len(albums), len(playlists))
        return tracks + albums + playlists

    def _track(self, item: dict[str, Any]) -> Track | None:
        uri, title = item.get("uri"), item.get("name")
        if not isinstance(uri, str) or not SPOTIFY_URI.match(uri) or not title:
            return None
        artists = ", ".join(str(a.get("name")) for a in item.get("artists") or []
                            if isinstance(a, dict) and a.get("name"))
        duration = item.get("duration_ms")
        album = item.get("album") if isinstance(item.get("album"), dict) else {}
        return Track(
            source=self.name, ref=uri, title=str(title)[:300], subtitle=artists[:300],
            duration=duration / 1000 if isinstance(duration, int) and duration > 0 else None,
            thumb=_cover(album.get("images")),
        )

    def _album(self, item: dict[str, Any]) -> Track | None:
        uri, title = item.get("uri"), item.get("name")
        if not isinstance(uri, str) or not SPOTIFY_URI.match(uri) or not title:
            return None
        artists = ", ".join(str(a.get("name")) for a in item.get("artists") or []
                            if isinstance(a, dict) and a.get("name"))
        year = str(item.get("release_date") or "")[:4]
        details = ["Album", artists, year if year.isdigit() else ""]
        return Track(source=self.name, ref=uri, title=str(title)[:300],
                     subtitle=" · ".join(d for d in details if d)[:300],
                     thumb=_cover(item.get("images")))

    def _playlist(self, item: dict[str, Any]) -> Track | None:
        uri, title = item.get("uri"), item.get("name")
        if not isinstance(uri, str) or not SPOTIFY_URI.match(uri) or not title:
            return None
        owner = item.get("owner") if isinstance(item.get("owner"), dict) else {}
        details = ["Playlist", str(owner.get("display_name") or "")]
        return Track(source=self.name, ref=uri, title=str(title)[:300],
                     subtitle=" · ".join(d for d in details if d)[:300],
                     thumb=_cover(item.get("images")))

    def validate(self, track: Track) -> None:
        if not SPOTIFY_URI.match(track.ref):
            raise ValueError("Not a Spotify song, album or playlist")

    async def prepare(self, track: Track, start: float = 0,
                      progress: DownloadProgress | None = None) -> PreparedAudio:
        if not self._soloist or not self._soloist.supported:
            raise SourceError("Spotify playback is not supported on this system")
        if not self._soloist.paired:
            raise SourceError("Set up Spotify's player Soloist once (Spotify tab)")
        return await self._soloist.play(track.ref, start)


def _cover(images: Any) -> str:
    """Id of the smallest cover of at least 160 px (else the largest) on i.scdn.co;
    AirMan fetches it itself (see thumbs.py). Other image hosts are skipped."""
    found: list[tuple[int, str]] = []
    for image in images if isinstance(images, list) else []:
        url = image.get("url") if isinstance(image, dict) else None
        if isinstance(url, str) and url.startswith("https://i.scdn.co/image/"):
            image_id = url.rsplit("/", 1)[1]
            if SPOTIFY_IMAGE.match(image_id):
                width = image.get("width")
                found.append((width if isinstance(width, int) else 300, image_id))
    if not found:
        return ""
    big = sorted(f for f in found if f[0] >= 160)
    return (big[0] if big else max(found))[1]


def _items(data: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    # Spotify returns null for playlists it hides; skip those.
    block = data.get(kind)
    items = block.get("items") if isinstance(block, dict) else None
    return [i for i in items or [] if isinstance(i, dict)]
