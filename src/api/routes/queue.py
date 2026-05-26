from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from api.models import Decision, GuestBan, Instruction, Queue, SkipVote
from api.models.user import User
from api.models._base import utcnow
from api.modules.data import get_db
from api.modules.limiter import limiter
from api.modules.templates import templates
from api.schemas.queue import SetInstructionRequest


class QueueSettingsBody(BaseModel):
    force_login_override: str | None = None
    cooldown_seconds: int | None = None
    repeat_window_minutes: int | None = None
    skip_vote_threshold: float | None = None
    broadcast_message: str | None = None


router = APIRouter(prefix="/api/queue", tags=["queue"])


async def require_queue(request: Request, db: AsyncSession = Depends(get_db)) -> Queue:
    return await Queue.by_session(request.session, db)


@router.post("/instruction")
@limiter.limit("10/minute")
async def set_instruction(
    request: Request,
    body: SetInstructionRequest,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    instruction = await Instruction.create(queue.id, body.prompt, body.threshold, db)
    return {"ok": True, "expanded": instruction.expanded_query}


@router.get("/decisions", response_class=HTMLResponse)
@limiter.limit("120/minute")
async def get_decisions(
    request: Request,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    decisions = await queue.recent_decisions(db)
    return templates.TemplateResponse(
        "host/partials/decisions.j2", {"request": request, "decisions": decisions}
    )


@router.post("/decisions/{decision_id}/override")
@limiter.limit("30/minute")
async def override_decision(
    decision_id: str,
    request: Request,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Decision).where(
            Decision.id == decision_id, Decision.queue_id == queue.id
        )
    )
    decision = result.scalars().first()
    if not decision:
        raise HTTPException(404, "Decision not found.")
    decision.host_override = True
    decision.overridden_at = utcnow()
    decision.overridden_by_user_id = request.session.get("user_id")
    decision.allowed = not decision.allowed
    await db.commit()
    return {"ok": True, "now_allowed": decision.allowed}


@router.post("/settings")
@limiter.limit("60/minute")
async def update_settings(
    request: Request,
    body: QueueSettingsBody,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    for field in (
        "force_login_override",
        "cooldown_seconds",
        "repeat_window_minutes",
        "skip_vote_threshold",
        "broadcast_message",
    ):
        value = getattr(body, field)
        if value is not None:
            setattr(queue, field, value)
    await db.commit()
    return {"ok": True}


@router.get("/skip-votes/{track_uri:path}")
@limiter.limit("60/minute")
async def get_skip_votes(
    track_uri: str,
    request: Request,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    count = await SkipVote.count(queue.id, track_uri, db)
    required = queue.votes_required(await queue.active_guest_count(db))
    return {"count": count, "required": required}


@router.post("/skip")
@limiter.limit("10/minute")
async def host_skip(
    request: Request,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    await queue.spotify.skip_to_next()
    await db.commit()
    return {"ok": True}


@router.get("/vibe-drift")
@limiter.limit("30/minute")
async def vibe_drift(
    request: Request,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    """Avg decision score binned into 10 chronological buckets. Shows party energy over time."""
    decisions = await queue.recent_decisions(db, limit=1000)
    decisions = sorted(decisions, key=lambda d: d.decided_at)
    if not decisions:
        return {"labels": [], "scores": [], "approval_rate": []}
    bucket_size = max(1, len(decisions) // 10)
    labels, scores, rates = [], [], []
    for i in range(0, len(decisions), bucket_size):
        chunk = decisions[i : i + bucket_size]
        labels.append(chunk[0].decided_at.strftime("%H:%M"))
        scores.append(round(sum(d.similarity for d in chunk) / len(chunk), 2))
        rates.append(round(100 * sum(1 for d in chunk if d.allowed) / len(chunk)))
    return {"labels": labels, "scores": scores, "approval_rate": rates}


@router.get("/token-health")
@limiter.limit("30/minute")
async def token_health(
    request: Request,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    """Check Spotify connection. Commits any token refresh that occurs so it persists."""
    try:
        me = await queue.spotify.me()
        await db.commit()
        return {"ok": True, "display_name": me.get("display_name")}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@router.get("/decisions-json")
@limiter.limit("120/minute")
async def get_decisions_json(
    request: Request,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    decisions = await queue.recent_decisions(db, limit=100)
    bans = await GuestBan.for_queue(queue.id, db)
    banned_ids = {b.identifier for b in bans}

    user_ids = {d.requester_user_id for d in decisions if d.requester_user_id}
    user_map: dict[str, str] = {}
    if user_ids:
        result = await db.execute(select(User).where(User.id.in_(user_ids)))
        for u in result.scalars().all():
            user_map[u.id] = u.display_name or u.email or u.spotify_id

    fingerprints_ordered: list[str] = []
    seen: set[str] = set()
    for d in sorted(decisions, key=lambda d: d.decided_at):
        fp = d.requester_fingerprint
        if fp and fp not in seen and not d.requester_user_id:
            fingerprints_ordered.append(fp)
            seen.add(fp)
    fp_to_name = {fp: f"Guest-{i + 1}" for i, fp in enumerate(fingerprints_ordered)}

    items = []
    for d in decisions:
        if d.requester_user_id:
            name = user_map.get(d.requester_user_id, "User")
            identifier = d.requester_user_id
        else:
            identifier = d.requester_fingerprint
            name = fp_to_name.get(identifier, "Unknown") if identifier else "Unknown"
        items.append(
            {
                "id": d.id,
                "track_title": d.track_title,
                "track_artists": d.track_artists,
                "allowed": d.allowed,
                "reason": d.reason,
                "similarity": round(d.similarity * 100),
                "host_override": d.host_override,
                "fingerprint": identifier,
                "guest_name": name,
                "banned": identifier in banned_ids,
                "decided_at": d.decided_at.strftime("%H:%M"),
            }
        )

    seen_fp: set[str] = set()
    requesters = []
    for item in reversed(items):
        fp = item["fingerprint"]
        if fp and fp not in seen_fp:
            requesters.append({"fp": fp, "name": item["guest_name"]})
            seen_fp.add(fp)

    return {"decisions": items, "requesters": requesters}


@router.post("/ban")
@limiter.limit("20/minute")
async def ban_guest(
    request: Request,
    body: dict,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    identifier = (body.get("identifier") or "").strip()
    if not identifier:
        raise HTTPException(400, "identifier required")
    await GuestBan.ban(queue.id, identifier, body.get("reason", "Banned by host"), db)
    return {"ok": True}


@router.get("/status")
@limiter.limit("60/minute")
async def get_status(
    request: Request,
    queue: Queue = Depends(require_queue),
    db: AsyncSession = Depends(get_db),
):
    decisions = await queue.recent_decisions(db, limit=1000)
    instruction = await queue.latest_instruction(db)
    return {
        "queue_url": queue.url,
        "accepted": sum(1 for d in decisions if d.allowed),
        "rejected": sum(1 for d in decisions if not d.allowed),
        "overrides": sum(1 for d in decisions if d.host_override),
        "avg_gpt_score": (
            round(sum(d.gpt_score for d in decisions) / len(decisions), 2)
            if decisions
            else 0
        ),
        "instruction": {"prompt": instruction.prompt if instruction else None},
    }
