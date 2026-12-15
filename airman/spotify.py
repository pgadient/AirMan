"""Spotify accounts (login with PKCE) and the Spotify Web API.

AirMan never sees a Spotify password: people log in on Spotify's own page and
AirMan keeps only the refresh token, in a file only this user may read. The
developer app needs no client secret (PKCE), just its public client id.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp

from .config import read_json, write_json_atomic

_LOGGER = logging.getLogger(__name__)

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API_URL = "https://api.spotify.com/v1"
# Only what the search needs: the account's country and its own playlists.
SCOPES = "user-read-private playlist-read-private playlist-read-collaborative"
CLIENT_ID = re.compile(r"^[0-9a-f]{32}$")
LOGIN_TIMEOUT = 600  # seconds to finish the login on Spotify's page
MAX_PENDING = 20


class SpotifyError(Exception):
    """Something the user should see, e.g. 'not connected'."""


@dataclass
class _Pending:
    verifier: str
    redirect_uri: str
    created: float


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class SpotifyAccounts:
    def __init__(self, client_id: str, data_dir: Path) -> None:
        self.client_id = client_id if CLIENT_ID.match(client_id or "") else ""
        self._path = data_dir / "spotify.json"
        raw = read_json(self._path, {})
        self._accounts: dict[str, dict[str, Any]] = {
            k: v for k, v in (raw.get("accounts") or {}).items()
            if isinstance(v, dict) and isinstance(v.get("refresh_token"), str)
        } if isinstance(raw, dict) else {}
        self._pending: dict[str, _Pending] = {}
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.client_id)

    def accounts(self) -> list[dict[str, str]]:
        return [{"id": k, "name": str(v.get("name") or k)} for k, v in self._accounts.items()]

    def _save(self) -> None:
        write_json_atomic(self._path, {"accounts": self._accounts}, private=True)

    # ----- login ---------------------------------------------------------------

    def login_url(self, redirect_uri: str) -> str:
        if not self.configured:
            raise SpotifyError("Spotify is not set up (spotify_client_id)")
        now = time.monotonic()
        self._pending = {s: p for s, p in self._pending.items()
                         if now - p.created < LOGIN_TIMEOUT}
        if len(self._pending) >= MAX_PENDING:
            raise SpotifyError("Too many logins at once, try again later")
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        self._pending[state] = _Pending(verifier, redirect_uri, now)
        return AUTHORIZE_URL + "?" + urllib.parse.urlencode({
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "code_challenge_method": "S256",
            "code_challenge": _challenge(verifier),
            "state": state,
            "scope": SCOPES,
        })

    async def finish_login(self, state: str, code: str) -> str:
        """Swap the code from Spotify's page for tokens; returns the account name."""
        pending = self._pending.pop(state, None)
        if pending is None or time.monotonic() - pending.created >= LOGIN_TIMEOUT:
            raise SpotifyError("Login expired, please try again")
        tokens = await self._token_request({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "client_id": self.client_id,
            "code_verifier": pending.verifier,
        })
        me = await self._get("/me", tokens["access_token"])
        user_id = str(me.get("id") or "")
        if not user_id:
            raise SpotifyError("Spotify did not tell who logged in")
        name = str(me.get("display_name") or user_id)[:100]
        async with self._lock:
            self._accounts[user_id] = {
                "name": name,
                "refresh_token": tokens["refresh_token"],
                "access_token": tokens["access_token"],
                "expires": time.time() + float(tokens.get("expires_in") or 3600),
                "premium": me.get("product") == "premium",
                "scope": str(tokens.get("scope") or ""),
            }
            self._save()
        _LOGGER.info("Spotify account connected: %s", name)
        return name

    def remove(self, user_id: str) -> None:
        if self._accounts.pop(user_id, None) is not None:
            self._save()
            _LOGGER.info("Spotify account removed")

    # ----- tokens --------------------------------------------------------------

    async def access_token(self, user_id: str | None = None) -> str:
        """A valid access token of the given (or the first) account."""
        if not self._accounts:
            raise SpotifyError("No Spotify account connected")
        user_id = user_id or next(iter(self._accounts))
        async with self._lock:
            account = self._accounts.get(user_id)
            if account is None:
                raise SpotifyError("Unknown Spotify account")
            if account.get("access_token") and account.get("expires", 0) > time.time() + 60:
                return str(account["access_token"])
            tokens = await self._token_request({
                "grant_type": "refresh_token",
                "refresh_token": account["refresh_token"],
                "client_id": self.client_id,
            })
            account["access_token"] = tokens["access_token"]
            account["expires"] = time.time() + float(tokens.get("expires_in") or 3600)
            # Spotify may hand out a new refresh token; the old one then stops working.
            if tokens.get("refresh_token"):
                account["refresh_token"] = tokens["refresh_token"]
            self._save()
            return str(account["access_token"])

    async def _token_request(self, form: dict[str, str]) -> dict[str, Any]:
        return await token_request(form)

    # ----- Web API -------------------------------------------------------------

    async def api_get(self, path: str, params: dict[str, str] | None = None,
                      user_id: str | None = None) -> dict[str, Any]:
        return await self._get(path, await self.access_token(user_id), params)

    async def api_put(self, path: str, params: dict[str, str], body: dict[str, Any],
                      user_id: str | None = None) -> None:
        """Steer playback, e.g. start a song on the AirMan device."""
        timeout = aiohttp.ClientTimeout(total=10)
        headers = {"Authorization": f"Bearer {await self.access_token(user_id)}"}
        try:
            async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
                async with session.put(API_URL + path, params=params, json=body) as resp:
                    if resp.status == 429:
                        raise SpotifyError("Spotify: too many requests, try again in a minute")
                    if resp.status in (401, 403):
                        raise SpotifyError("Spotify refused the request (account or app access)")
                    if resp.status == 404:
                        raise SpotifyError("Spotify does not see the AirMan player")
                    resp.raise_for_status()
        except (aiohttp.ClientError, TimeoutError) as ex:
            raise SpotifyError(f"Spotify not reachable ({ex})") from None

    async def _get(self, path: str, token: str,
                   params: dict[str, str] | None = None) -> dict[str, Any]:
        timeout = aiohttp.ClientTimeout(total=10)
        headers = {"Authorization": f"Bearer {token}"}
        try:
            async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
                async with session.get(API_URL + path, params=params) as resp:
                    if resp.status == 429:
                        raise SpotifyError("Spotify: too many requests, try again in a minute")
                    if resp.status in (401, 403):
                        raise SpotifyError("Spotify refused the request (account or app access)")
                    resp.raise_for_status()
                    if resp.status == 204:  # e.g. the player when nothing plays
                        return {}
                    data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as ex:
            raise SpotifyError(f"Spotify not reachable ({ex})") from None
        return data if isinstance(data, dict) else {}


async def token_request(form: dict[str, str]) -> dict[str, Any]:
    """Ask Spotify for tokens (login code or refresh token, PKCE without secret)."""
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(TOKEN_URL, data=form) as resp:
                data = await resp.json(content_type=None)
                if resp.status != 200 or not isinstance(data, dict) \
                        or not isinstance(data.get("access_token"), str):
                    error = data.get("error") if isinstance(data, dict) else resp.status
                    _LOGGER.info("Spotify token request failed: %s", error)
                    if error == "invalid_grant":
                        raise SpotifyError("Spotify login no longer valid, please log in again")
                    raise SpotifyError("Spotify login failed")
                return data
    except (aiohttp.ClientError, TimeoutError, ValueError) as ex:
        raise SpotifyError(f"Spotify not reachable ({ex})") from None
