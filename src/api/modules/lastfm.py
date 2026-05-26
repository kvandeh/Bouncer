import os

import httpx

LASTFM_API = "https://ws.audioscrobbler.com/2.0/"


async def get_track_tags(title: str, artist: str) -> list[str]:
    key = os.environ.get("LASTFM_API_KEY")
    if not key:
        return []

    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(
                LASTFM_API,
                params={
                    "method": "track.getTopTags",
                    "track": title,
                    "artist": artist,
                    "api_key": key,
                    "format": "json",
                    "limit": 15,
                    "autocorrect": 1,
                },
                timeout=5,
            )
            if r.status_code != 200:
                return []
            data = r.json()
            tags = data.get("toptags", {}).get("tag", [])
            return [t["name"].lower() for t in tags if int(t.get("count", 0)) > 10]
    except Exception:
        return []
