"""Spotify login (PKCE), token handling and search results."""

from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from airman.config import Config
from airman.sources.base import Track
from airman.sources.spotify import SpotifySource
from airman.spotify import SpotifyAccounts, SpotifyError

CLIENT_ID = "0123456789abcdef0123456789abcdef"
REDIRECT = "https://192.168.1.2:42042/spotify/callback"
TRACK_URI = "spotify:track:" + "A" * 22


class SpotifyLoginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.accounts = SpotifyAccounts(CLIENT_ID, self.dir)

    async def asyncTearDown(self) -> None:
        self._tmp.cleanup()

    def _start(self) -> tuple[str, dict[str, str]]:
        url = self.accounts.login_url(REDIRECT)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        return query["state"], query

    def test_login_url_uses_pkce_without_secret(self) -> None:
        state, query = self._start()
        self.assertEqual(query["client_id"], CLIENT_ID)
        self.assertEqual(query["code_challenge_method"], "S256")
        self.assertEqual(query["redirect_uri"], REDIRECT)
        self.assertNotIn("client_secret", query)
        verifier = self.accounts._pending[state].verifier
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        self.assertEqual(query["code_challenge"], expected.rstrip(b"=").decode())

    def test_not_configured(self) -> None:
        accounts = SpotifyAccounts("not-a-client-id", self.dir)
        self.assertFalse(accounts.configured)
        with self.assertRaises(SpotifyError):
            accounts.login_url(REDIRECT)

    async def test_state_is_single_use_and_secret_file_saved(self) -> None:
        state, _ = self._start()
        tokens = {"access_token": "at", "refresh_token": "rt", "expires_in": 3600,
                  "scope": "streaming user-read-private"}
        with mock.patch.object(self.accounts, "_token_request", return_value=tokens) as req, \
                mock.patch.object(self.accounts, "_get",
                                  return_value={"id": "u1", "display_name": "Alex",
                                                "product": "premium"}):
            self.assertEqual(await self.accounts.finish_login(state, "code"), "Alex")
            sent = req.call_args.args[0]
            self.assertEqual(sent["code_verifier"], sent["code_verifier"].strip())
            self.assertEqual(sent["redirect_uri"], REDIRECT)
            with self.assertRaises(SpotifyError):
                await self.accounts.finish_login(state, "code")
        saved = json.loads((self.dir / "spotify.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["accounts"]["u1"]["refresh_token"], "rt")
        self.assertEqual(SpotifyAccounts(CLIENT_ID, self.dir).accounts(),
                         [{"id": "u1", "name": "Alex"}])

    async def test_unknown_state_is_refused(self) -> None:
        with self.assertRaises(SpotifyError):
            await self.accounts.finish_login("forged", "code")

    async def test_expired_token_is_refreshed_and_rotated(self) -> None:
        self.accounts._accounts["u1"] = {"name": "Alex", "refresh_token": "old",
                                         "access_token": "stale", "expires": time.time() - 1}
        new = {"access_token": "fresh", "refresh_token": "new", "expires_in": 3600}
        with mock.patch.object(self.accounts, "_token_request", return_value=new) as req:
            self.assertEqual(await self.accounts.access_token(), "fresh")
            self.assertEqual(await self.accounts.access_token(), "fresh")  # cached now
        self.assertEqual(req.call_count, 1)
        self.assertEqual(req.call_args.args[0]["refresh_token"], "old")
        self.assertEqual(self.accounts._accounts["u1"]["refresh_token"], "new")

    async def test_no_account(self) -> None:
        with self.assertRaises(SpotifyError):
            await self.accounts.access_token()


class SpotifySearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_results_and_validation(self) -> None:
        accounts = mock.Mock(spec=SpotifyAccounts)
        accounts.api_get = mock.AsyncMock(return_value={
            "tracks": {"items": [
                {"uri": TRACK_URI, "name": "Song", "duration_ms": 180000,
                 "artists": [{"name": "A"}, {"name": "B"}]},
                {"uri": "spotify:track:../../etc", "name": "bad"},
            ]},
            "playlists": {"items": [None, {"uri": "spotify:playlist:" + "b" * 22, "name": "Mix",
                                           "owner": {"display_name": "Alex"}}]},
        })
        source = SpotifySource(accounts)
        results = await source.search("song")
        self.assertEqual([r.title for r in results], ["Song", "Mix"])
        self.assertEqual(results[0].subtitle, "A, B")
        self.assertEqual(results[0].duration, 180)
        source.validate(results[1])
        with self.assertRaises(ValueError):
            source.validate(Track(source="spotify", ref="https://evil.example", title="x"))

    async def test_albums_with_covers(self) -> None:
        cover = "ab67616d00001e02" + "0" * 24
        accounts = mock.Mock(spec=SpotifyAccounts)
        accounts.api_get = mock.AsyncMock(return_value={
            "tracks": {"items": [{"uri": TRACK_URI, "name": "Song", "album": {"images": [
                {"url": "https://i.scdn.co/image/" + "1" * 40, "width": 640},
                {"url": "https://i.scdn.co/image/" + cover, "width": 300},
                {"url": "https://i.scdn.co/image/" + "2" * 40, "width": 64}]}}]},
            "albums": {"items": [
                {"uri": "spotify:album:" + "c" * 22, "name": "Example Album",
                 "artists": [{"name": "Some Artist"}], "release_date": "2004-05-01",
                 "images": [{"url": "https://evil.example/image/" + "3" * 40, "width": 300}]},
                {"uri": "spotify:album:../x", "name": "bad"}]},
            "playlists": {"items": []},
        })
        source = SpotifySource(accounts)
        results = await source.search("example")
        self.assertEqual([r.title for r in results], ["Song", "Example Album"])
        self.assertEqual(results[0].thumb, cover)  # smallest one of at least 160 px
        self.assertEqual(results[1].subtitle, "Album · Some Artist · 2004")
        self.assertEqual(results[1].thumb, "")  # only Spotify's own image host
        source.validate(results[1])
        self.assertEqual(Track.from_dict(results[0].to_dict()).thumb, cover)
        self.assertEqual(Track.from_dict({**results[0].to_dict(), "thumb": "../x"}).thumb, "")


class SpotifyConfigTests(unittest.TestCase):
    def test_client_id_and_redirect_are_checked(self) -> None:
        Config(spotify_client_id=CLIENT_ID, spotify_redirect_uri=REDIRECT).validate()
        Config(spotify_redirect_uri="http://127.0.0.1:42042/spotify/callback").validate()
        for bad in ({"spotify_client_id": "secret!"},
                    {"spotify_redirect_uri": "http://192.168.1.2/spotify/callback"},
                    {"spotify_redirect_uri": "https://evil.example/other"}):
            with self.assertRaises(ValueError):
                Config(**bad).validate()


if __name__ == "__main__":
    unittest.main()
