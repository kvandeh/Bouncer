from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from api.models import Decision, GuestBan, Queue, Setting, SkipVote, Track
from api.models._base import utcnow
from api.modules.data import get_db
from api.modules.limiter import limiter
from api.schemas.track import RequestTrackBody

router = APIRouter(prefix="/api/q", tags=["tracks"])


def _guest_identifier(request: Request) -> str:
    return request.session.get("spotify_id") or request.session.get(
        "guest_fingerprint", ""
    )


async def _ensure_guest_allowed(
    request: Request, queue: Queue, db: AsyncSession
) -> None:
    if queue.force_login_override == "on":
        force = True
    elif queue.force_login_override == "off":
        force = False
    else:
        force = await Setting.get_bool("force_guest_login", db, False)
    if force and not request.session.get("spotify_id"):
        raise HTTPException(401, "Sign in with Spotify to request tracks.")
    identifier = _guest_identifier(request)
    if identifier and await GuestBan.is_banned(queue.id, identifier, db):
        raise HTTPException(403, "You're banned from this queue.")


async def _check_cooldown(request: Request, queue: Queue, db: AsyncSession) -> None:
    if queue.cooldown_seconds <= 0:
        return
    identifier = _guest_identifier(request)
    if not identifier:
        return
    cutoff = utcnow() - timedelta(seconds=queue.cooldown_seconds)
    result = await db.execute(
        select(Decision)
        .where(
            Decision.queue_id == queue.id,
            Decision.requester_fingerprint == identifier,
            Decision.decided_at >= cutoff,
        )
        .order_by(Decision.decided_at.desc())
        .limit(1)
    )
    last = result.scalars().first()
    if last:
        wait = queue.cooldown_seconds - int(
            (utcnow() - last.decided_at).total_seconds()
        )
        raise HTTPException(429, f"Slow down — try again in {wait}s.")


async def _check_recent_repeat(queue: Queue, track_id: str, db: AsyncSession) -> None:
    if queue.repeat_window_minutes <= 0:
        return
    cutoff = utcnow() - timedelta(minutes=queue.repeat_window_minutes)
    result = await db.execute(
        select(Decision)
        .where(
            Decision.queue_id == queue.id,
            Decision.track_id == track_id,
            Decision.allowed.is_(True),
            Decision.decided_at >= cutoff,
        )
        .limit(1)
    )
    if result.scalars().first():
        raise HTTPException(
            409, "That song was just added — try again in a few minutes."
        )


@router.get("/{code}/search")
@limiter.limit("30/minute")
async def search(
    code: str, query: str, request: Request, db: AsyncSession = Depends(get_db)
):
    queue = await Queue.by_url(code, db)
    await _ensure_guest_allowed(request, queue, db)
    results = await queue.spotify.search(query)
    await db.commit()
    return results


@router.get("/{code}/banner")
@limiter.limit("30/minute")
async def get_banner(code: str, request: Request, db: AsyncSession = Depends(get_db)):
    queue = await Queue.by_url(code, db)
    return {"message": queue.broadcast_message}


@router.get("/{code}/now-playing")
@limiter.limit("60/minute")
async def now_playing(code: str, request: Request, db: AsyncSession = Depends(get_db)):
    queue = await Queue.by_url(code, db)
    track = await queue.spotify.currently_playing()
    if not track:
        return {"playing": False}
    required = queue.votes_required(await queue.active_guest_count(db))
    votes = await SkipVote.count(queue.id, track["id"], db)
    return {
        "playing": True,
        "track": track,
        "votes": votes,
        "required": required,
        "skip_enabled": required > 0,
    }


@router.get("/{code}/status-ticker")
@limiter.limit("120/minute")
async def status_ticker(
    code: str, request: Request, db: AsyncSession = Depends(get_db)
):
    """Combined banner + now-playing poll — one request every 5s replaces two separate polls."""
    queue = await Queue.by_url(code, db)
    track = await queue.spotify.currently_playing()
    playing = track is not None
    votes, required, skip_enabled = 0, 0, False
    if playing:
        required = queue.votes_required(await queue.active_guest_count(db))
        votes = await SkipVote.count(queue.id, track["id"], db)
        skip_enabled = required > 0
    return {
        "playing": playing,
        "track": track,
        "votes": votes,
        "required": required,
        "skip_enabled": skip_enabled,
        "message": queue.broadcast_message or "",
    }


@router.post("/{code}/skip-vote")
@limiter.limit("10/minute")
async def cast_skip_vote(
    code: str, body: dict, request: Request, db: AsyncSession = Depends(get_db)
):
    queue = await Queue.by_url(code, db)
    if queue.skip_vote_threshold <= 0:
        raise HTTPException(404, "Voting disabled for this queue.")
    track_uri = body.get("track_uri", "")
    if not track_uri:
        raise HTTPException(400, "Missing track_uri.")
    fingerprint = _guest_identifier(request) or request.client.host
    was_new, count = await SkipVote.cast(queue.id, track_uri, fingerprint, db)
    required = queue.votes_required(await queue.active_guest_count(db))
    skipped = False
    if was_new and required > 0 and count >= required:
        already = await SkipVote.skip_already_triggered(queue.id, track_uri, db)
        if not already:
            await SkipVote.mark_triggered(queue.id, track_uri, db)
            try:
                await queue.spotify.skip_to_next()
            except Exception:
                pass
            skipped = True
    return {"count": count, "required": required, "skipped": skipped}


@router.post("/{code}/request")
@limiter.limit("10/minute")
async def request_track(
    code: str,
    body: RequestTrackBody,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    queue = await Queue.by_url(code, db)
    await _ensure_guest_allowed(request, queue, db)
    await _check_cooldown(request, queue, db)
    await _check_recent_repeat(queue, body.track_id, db)
    track = await Track.get_or_fetch(body.track_id, queue.spotify, db)
    instruction = await queue.latest_instruction(db)

    from api.models.instruction import DecisionResult

    if instruction:
        result = await instruction.decide(track, db)
    else:
        result = DecisionResult(
            allowed=True,
            reason="No filter set",
            final=1.0,
            embed=1.0,
            tag=1.0,
            audio=1.0,
        )

    db.add(
        Decision.log(
            queue,
            track,
            result.allowed,
            result.reason,
            result.final,
            instruction_id=instruction.id if instruction else None,
            requester_user_id=request.session.get("user_id"),
            requester_fingerprint=_guest_identifier(request),
            embed_score=result.embed,
            tag_score=result.tag,
            audio_score=result.audio,
        )
    )
    if result.allowed:
        await queue.spotify.add_to_queue(body.track_id)
    await db.commit()
    return {"allowed": result.allowed, "reason": result.reason}
