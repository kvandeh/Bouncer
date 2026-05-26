from collections import Counter
from datetime import datetime, timedelta
import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from api.models import Decision, GuestBan, Queue, Setting, SkipVote, Track, User
from api.models._base import utcnow
from api.modules.data import get_db
from api.modules.metrics import estimated_cost_usd
from api.modules.templates import templates

router = APIRouter(prefix="/admin", tags=["admin"])


async def require_admin(request: Request, db: AsyncSession = Depends(get_db)) -> User:
    user_id = request.session.get("user_id")
    if not user_id:
        raise HTTPException(401, "Not signed in.")
    user = await db.get(User, user_id)
    if not user or not user.is_admin:
        raise HTTPException(403, "Admin only.")
    return user


@router.get("", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    users = await User.all(db)
    queues = (
        (await db.execute(select(Queue).order_by(Queue.created_at.desc()).limit(20)))
        .scalars()
        .all()
    )
    decisions = (
        (
            await db.execute(
                select(Decision).order_by(Decision.decided_at.desc()).limit(500)
            )
        )
        .scalars()
        .all()
    )
    skip_events = await SkipVote.recent_triggered(db, limit=20)
    cost = await estimated_cost_usd(db)
    force_login = await Setting.get_bool("force_guest_login", db, False)
    stats = _compute_stats(decisions)

    user_stats: dict[str, dict] = {}
    for u in users:
        uq = [q for q in queues if q.user_id == u.id]
        ud = [d for d in decisions if d.requester_user_id == u.id]
        user_stats[u.id] = {
            "queue_count": len(uq),
            "request_count": len(ud),
            "accepted": sum(1 for d in ud if d.allowed),
        }

    return templates.TemplateResponse(
        "admin/dashboard.j2",
        {
            "request": request,
            "admin": admin,
            "users": users,
            "queues": queues,
            "decisions": decisions[:30],
            "stats": stats,
            "cost": cost,
            "force_login": force_login,
            "now": utcnow(),
            "skip_events": skip_events,
            "user_stats": user_stats,
        },
    )


def _compute_stats(decisions: list[Decision]) -> dict:
    total = len(decisions)
    accepted = sum(1 for d in decisions if d.allowed)
    overrides = sum(1 for d in decisions if d.host_override)
    return {
        "total": total,
        "accepted": accepted,
        "rejected": total - accepted,
        "approval_rate": round(100 * accepted / total) if total else 0,
        "override_rate": round(100 * overrides / total) if total else 0,
        "avg_score": (
            round(sum(d.similarity for d in decisions) / total, 2) if total else 0
        ),
    }


@router.get("/api/genre-breakdown")
async def genre_breakdown(
    admin: User = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    decisions = (
        (
            await db.execute(
                select(Decision).order_by(Decision.decided_at.desc()).limit(200)
            )
        )
        .scalars()
        .all()
    )
    counter: Counter = Counter()
    for d in decisions:
        track = await db.get(Track, d.track_id)
        if not track:
            continue
        for tag in json.loads(track.genres) + json.loads(track.lastfm_tags):
            counter[tag.lower()] += 1
    top = counter.most_common(12)
    return {"labels": [t for t, _ in top], "values": [v for _, v in top]}


@router.get("/api/approval-timeline")
async def approval_timeline(
    admin: User = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    cutoff = utcnow() - timedelta(hours=24)
    decisions = (
        (await db.execute(select(Decision).where(Decision.decided_at >= cutoff)))
        .scalars()
        .all()
    )
    buckets = {h: [0, 0] for h in range(24)}
    for d in decisions:
        hours_ago = int((utcnow() - d.decided_at).total_seconds() // 3600)
        if 0 <= hours_ago < 24:
            buckets[23 - hours_ago][0 if d.allowed else 1] += 1
    return {
        "labels": [f"-{23-h}h" for h in range(24)],
        "accepted": [buckets[h][0] for h in range(24)],
        "rejected": [buckets[h][1] for h in range(24)],
    }


@router.post("/users")
async def add_user(
    email: str = Form(...),
    days: int = Form(30),
    is_admin: str = Form("false"),
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    is_admin_b = is_admin.lower() in ("true", "on", "1")
    existing = await User.by_email(email, db)
    if existing:
        existing.can_use_until = utcnow() + timedelta(days=days)
        existing.is_admin = is_admin_b or existing.is_admin
        existing.is_banned = False
    else:
        db.add(
            User(
                spotify_id=f"pending:{email.lower()}",
                email=email.lower(),
                is_admin=is_admin_b,
                can_use_until=utcnow() + timedelta(days=days),
            )
        )
    await db.commit()
    return RedirectResponse("/admin", status_code=303)


@router.post("/users/{user_id}/ban")
async def ban_user(
    user_id: str,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(404)
    user.is_banned = True
    await db.commit()
    return RedirectResponse("/admin", status_code=303)


@router.post("/users/{user_id}/unban")
async def unban_user(
    user_id: str,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(404)
    user.is_banned = False
    await db.commit()
    return RedirectResponse("/admin", status_code=303)


@router.post("/users/{user_id}/extend")
async def extend_user(
    user_id: str,
    days: int = Form(30),
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(404)
    base = max(user.can_use_until or utcnow(), utcnow())
    user.can_use_until = base + timedelta(days=days)
    await db.commit()
    return RedirectResponse("/admin", status_code=303)


@router.post("/settings/force-login")
async def set_force_login(
    enabled: str = Form("false"),
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    await Setting.set(
        "force_guest_login", "1" if enabled.lower() == "true" else "0", db
    )
    return RedirectResponse("/admin", status_code=303)


@router.post("/queues/{queue_id}/end")
async def end_queue(
    queue_id: str,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    queue = await db.get(Queue, queue_id)
    if not queue:
        raise HTTPException(404)
    queue.expires_after = utcnow()
    await db.commit()
    return RedirectResponse("/admin", status_code=303)


@router.post("/queues/{queue_id}/ban-guest")
async def ban_guest(
    queue_id: str,
    identifier: str = Form(...),
    reason: str = Form(""),
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    await GuestBan.ban(queue_id, identifier, reason, db)
    return RedirectResponse("/admin", status_code=303)


@router.get("/users/{user_id}", response_class=HTMLResponse)
async def user_detail(
    user_id: str,
    request: Request,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    user = await db.get(User, user_id)
    if not user:
        raise HTTPException(404)
    queues_result = await db.execute(
        select(Queue).where(Queue.user_id == user_id).order_by(Queue.created_at.desc())
    )
    queues = queues_result.scalars().all()

    sessions = []
    for q in queues:
        d_result = await db.execute(
            select(Decision)
            .where(Decision.queue_id == q.id)
            .order_by(Decision.decided_at.asc())
        )
        q_decisions = d_result.scalars().all()
        skip_result = await db.execute(
            select(SkipVote)
            .where(SkipVote.queue_id == q.id, SkipVote.skip_triggered.is_(True))
            .order_by(SkipVote.triggered_at.desc())
        )
        q_skips = skip_result.scalars().all()
        total = len(q_decisions)
        accepted = sum(1 for d in q_decisions if d.allowed)
        sessions.append(
            {
                "queue": q,
                "decisions": q_decisions,
                "skips": q_skips,
                "total": total,
                "accepted": accepted,
                "rejected": total - accepted,
                "approval_rate": round(100 * accepted / total) if total else 0,
            }
        )

    guest_decisions_result = await db.execute(
        select(Decision)
        .where(Decision.requester_user_id == user_id)
        .order_by(Decision.decided_at.desc())
        .limit(100)
    )
    guest_decisions = guest_decisions_result.scalars().all()

    return templates.TemplateResponse(
        "admin/user_detail.j2",
        {
            "request": request,
            "admin": admin,
            "user": user,
            "sessions": sessions,
            "guest_decisions": guest_decisions,
            "now": utcnow(),
        },
    )
