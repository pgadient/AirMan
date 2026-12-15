"""Audio sources. Each one can search and turn a track into playable audio."""

from __future__ import annotations

from pathlib import Path

from .. import __version__
from ..config import Config
from ..spotify import SpotifyAccounts
from .base import DownloadProgress, PreparedAudio, Source, SourceError, Track, ffmpeg_test_tone
from .local import LocalSource
from .radio import RadioSource
from .soloist import Soloist
from .spotify import SpotifySource
from .youtube import YouTubeSource

__all__ = ["PreparedAudio", "Source", "SourceError", "Track", "Sources"]


class Sources:
    def __init__(self, config: Config, data_dir: Path) -> None:
        ffmpeg = config.ffmpeg()
        self._ffmpeg = ffmpeg
        self.youtube = YouTubeSource(data_dir / "yt-streams", data_dir / "cache", ffmpeg,
                                     config.deno(), config.youtube_cookies_file,
                                     config.offline_max_mb)
        self.local = LocalSource(config.media_dirs, data_dir / "uploads", ffmpeg,
                                 offline=self.youtube.offline_search)
        sources: list[Source] = [
            self.youtube,
            RadioSource(config.radio_api_servers, ffmpeg, f"AirMan/{__version__}"),
            self.local,
        ]
        self.spotify = SpotifyAccounts(config.spotify_client_id, data_dir)
        self.soloist = Soloist(data_dir, config.soloist, ffmpeg, config.capture_tool(),
                               config.soloist_capture_device)
        if self.spotify.configured:
            sources.insert(1, SpotifySource(self.spotify, self.soloist))
        self._by_name = {s.name: s for s in sources}

    def all(self) -> list[Source]:
        return list(self._by_name.values())

    def get(self, name: str) -> Source:
        try:
            return self._by_name[name]
        except KeyError:
            raise ValueError(f"Unknown source: {name}") from None

    def track_from_dict(self, data: object) -> Track:
        track = Track.from_dict(data)
        self.get(track.source).validate(track)
        return track

    async def prepare(self, track: Track, start: float = 0,
                      progress: DownloadProgress | None = None) -> PreparedAudio:
        return await self.get(track.source).prepare(track, start=start, progress=progress)

    async def test_tone(self) -> PreparedAudio:
        if not self._ffmpeg:
            raise SourceError("ffmpeg is missing")
        return await ffmpeg_test_tone(self._ffmpeg)
