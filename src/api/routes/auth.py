import base64
import hashlib
import os
import secrets
from time import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from api.models import Queue, User
from api.modules.data import get_db
from api.modules.limiter import limiter

router = APIRouter(prefix="/auth", tags=["auth"])

SPOTIFY_AUTH_URL = "https://accounts.spotify.com/authorize"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
SPOTIFY_ME_URL = "https://api.spotify.com/v1/me"

HOST_SCOPES = (
    "user-modify-playback-state user-read-playback-state "
    "user-read-currently-playing user-read-email"
)
GUEST_SCOPES = "user-read-email"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


async def _exchange_token(code: str, verifier: str) -> dict:
    async with httpx.AsyncClient() as c:
        r = await c.post(
            SPOTIFY_TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": os.environ["SPOTIFY_REDIRECT_URI"],
                "client_id": os.environ["SPOTIFY_CLIENT_ID"],
                "code_verifier": verifier,
            },
            timeout=15,
        )
        if r.status_code != 200:
            raise HTTPException(400, f"Token exchange failed: {r.text}")
        return r.json()


async def _fetch_profile(access_token: str) -> dict:
    async with httpx.AsyncClient() as c:
        r = await c.get(
            SPOTIFY_ME_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )
        if r.status_code != 200:
            raise HTTPException(400, "Couldn't fetch Spotify profile.")
        return r.json()


@router.get("/login")
@limiter.limit("10/minute")
async def login(request: Request, name: str | None = None, mode: str = "host"):
    verifier = _b64url(secrets.token_bytes(64))
    state = secrets.token_urlsafe(24)
    request.session.update(
        {
            "verifier": verifier,
            "state": state,
            "auth_mode": mode,
            **({"queue_name": name} if name else {}),
        }
    )
    params = {
        "response_type": "code",
        "client_id": os.environ["SPOTIFY_CLIENT_ID"],
        "redirect_uri": os.environ["SPOTIFY_REDIRECT_URI"],
        "scope": GUEST_SCOPES if mode == "guest" else HOST_SCOPES,
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
    }
    return RedirectResponse(f"{SPOTIFY_AUTH_URL}?{urlencode(params)}")


@router.get("/callback")
@limiter.limit("10/minute")
async def callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    if error:
        raise HTTPException(400, f"Spotify denied: {error}")
    if state != request.session.pop("state", None):
        return RedirectResponse("/auth/login")
    verifier = request.session.pop("verifier", None)
    mode = request.session.pop("auth_mode", "host")
    if not code or not verifier:
        raise HTTPException(400, "Missing code or verifier.")

    token = await _exchange_token(code, verifier)
    profile = await _fetch_profile(token["access_token"])
    user = await User.upsert_from_spotify(profile, db)
    request.session["user_id"] = user.id
    request.session["spotify_id"] = user.spotify_id
    request.session["display_name"] = user.display_name or user.spotify_id

    if mode == "guest":
        return_to = request.session.pop("return_to", "/")
        return RedirectResponse(return_to)

    if not user.is_allowed:
        return RedirectResponse("/not-allowed")

    from sqlmodel import select as _select
    from datetime import timedelta
    from api.models._base import utcnow

    existing_queue_id = request.session.get("queue_id")
    if existing_queue_id:
        result = await db.execute(
            _select(Queue).where(
                Queue.id == existing_queue_id, Queue.user_id == user.id
            )
        )
        existing = result.scalars().first()
        if existing:
            existing.spotify_access_token = token["access_token"]
            existing.spotify_refresh_token = token["refresh_token"]
            existing.token_expires_at = time() + token.get("expires_in", 3600)
            existing.expires_after = utcnow() + timedelta(hours=12)
            await db.commit()
            return RedirectResponse("/admin" if user.is_admin else "/dashboard")

    old = await db.execute(_select(Queue).where(Queue.user_id == user.id))
    for q in old.scalars().all():
        await db.delete(q)

    queue = Queue(
        name=request.session.pop("queue_name", None),
        user_id=user.id,
        spotify_access_token=token["access_token"],
        spotify_refresh_token=token["refresh_token"],
        token_expires_at=time() + token.get("expires_in", 3600),
    )
    db.add(queue)
    await db.commit()
    await db.refresh(queue)
    request.session["queue_id"] = queue.id
    return RedirectResponse("/admin" if user.is_admin else "/dashboard")


@router.post("/logout")
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)
