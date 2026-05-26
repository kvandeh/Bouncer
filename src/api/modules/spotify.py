import asyncio
import os
from time import time
from typing import TYPE_CHECKING

import httpx
from fastapi import HTTPException

if TYPE_CHECKING:
    from api.models.queue import Queue

SPOTIFY_API = "https://api.spotify.com/v1"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"


class SpotifyClient:
    def __init__(self, queue: "Queue") -> None:
        self._q = queue
        self._client_id = os.environ["SPOTIFY_CLIENT_ID"]

    async def _token(self) -> str:
        if time() > self._q.token_expires_at - 60:
            await self._refresh()
        return self._q.spotify_access_token

    async def _refresh(self) -> None:
        async with httpx.AsyncClient() as c:
            r = await c.post(
                SPOTIFY_TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": self._q.spotify_refresh_token,
                    "client_id": self._client_id,
                },
                timeout=10,
            )
            if r.status_code in (400, 401):
                raise HTTPException(401, "Spotify session expired. Please reconnect.")
            r.raise_for_status()
            data = r.json()
            self._q.spotify_access_token = data["access_token"]
            self._q.token_expires_at = time() + data.get("expires_in", 3600)
            if "refresh_token" in data:
                self._q.spotify_refresh_token = data["refresh_token"]

    async def _get(self, path: str, **params) -> dict:
        token = await self._token()
        url = f"{SPOTIFY_API}/{path.lstrip('/')}"
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient() as c:
            r = await c.get(url, headers=headers, params=params, timeout=10)
            if r.status_code >= 500:
                await asyncio.sleep(0.8)
                r = await c.get(url, headers=headers, params=params, timeout=10)
        if r.status_code >= 500:
            raise HTTPException(
                503,
                f"Spotify is temporarily unavailable ({r.status_code}). Try again in a moment.",
            )
        r.raise_for_status()
        return r.json()

    async def _post(self, path: str, **params) -> None:
        token = await self._token()
        async with httpx.AsyncClient() as c:
            r = await c.post(
                f"{SPOTIFY_API}/{path.lstrip('/')}",
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                timeout=10,
            )
            r.raise_for_status()

    async def me(self) -> dict:
        return await self._get("/me")

    async def search(self, query: str) -> list[dict]:
        data = await self._get("/search", q=query, type="track", limit=10, offset=0)
        return [_format(t) for t in data["tracks"]["items"]]

    async def get_track(self, track_id: str) -> dict:
        return _format(
            await self._get(f"/tracks/{track_id.removeprefix('spotify:track:')}")
        )

    async def get_artist_genres(self, artist_id: str) -> list[str]:
        return (await self._get(f"/artists/{artist_id}")).get("genres", [])

    async def get_audio_features(self, track_id: str) -> dict:
        clean_id = track_id.removeprefix("spotify:track:")
        try:
            data = await self._get(f"/audio-features/{clean_id}")
            keys = (
                "energy",
                "danceability",
                "valence",
                "acousticness",
                "instrumentalness",
                "liveness",
                "speechiness",
                "tempo",
            )
            return {k: data[k] for k in keys if k in data}
        except Exception:
            return {}

    async def add_to_queue(self, uri: str) -> None:
        try:
            await self._post("/me/player/queue", uri=uri)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise HTTPException(
                    503,
                    "No active Spotify device — start playing something on Spotify first.",
                )
            raise

    async def currently_playing(self) -> dict | None:
        try:
            token = await self._token()
        except HTTPException:
            return None
        async with httpx.AsyncClient() as c:
            r = await c.get(
                f"{SPOTIFY_API}/me/player/currently-playing",
                headers={"Authorization": f"Bearer {token}"},
                timeout=10,
            )
        if r.status_code in (204, 401, 403, 404) or not r.content:
            return None
        r.raise_for_status()
        item = r.json().get("item")
        return _format(item) if item else None

    async def skip_to_next(self) -> None:
        try:
            await self._post("/me/player/next")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                raise HTTPException(503, "No active Spotify device.")
            raise


def _format(t: dict) -> dict:
    images = t.get("album", {}).get("images", [])
    return {
        "id": t["uri"],
        "name": t["name"],
        "artists": [a["name"] for a in t.get("artists", [])],
        "artist_ids": [a["id"] for a in t.get("artists", [])],
        "cover": images[0]["url"] if images else "",
        "preview_url": t.get("preview_url") or "",
        "explicit": t.get("explicit", False),
    }
