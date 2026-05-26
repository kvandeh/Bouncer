import io
from typing import Annotated

import qrcode
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func
from sqlmodel import select

from api.deps import Db
from api.models import Queue
from api.modules.templates import templates

router = APIRouter(tags=["pages"])


async def _host_queue(request: Request, db: Db) -> Queue | None:
    queue_id = request.session.get("queue_id")
    if not queue_id:
        return None
    result = await db.execute(select(Queue).where(Queue.id == queue_id))
    queue = result.scalars().first()
    return queue if queue and not queue.is_expired else None


HostQueue = Annotated[Queue | None, Depends(_host_queue)]


@router.get("/", response_class=HTMLResponse)
@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request, db: Db, queue: HostQueue):
    if not queue:
        return templates.TemplateResponse("host/create.j2", {"request": request})
    instruction = await queue.latest_instruction(db)
    return templates.TemplateResponse("host/dashboard.j2",
                                      {"request": request, "queue": queue, "instruction": instruction})


@router.get("/q/{code}", response_class=HTMLResponse)
async def guest_page(code: str, request: Request, db: Db):
    from api.models import Decision, Setting
    queue = await Queue.by_url(code, db)
    force_login = await Setting.get_bool("force_guest_login", db, False)
    if force_login and not request.session.get("spotify_id"):
        request.session["return_to"] = f"/q/{code}"
        return RedirectResponse("/auth/login?mode=guest")

    guest_label = request.session.get("display_name", "")
    if not guest_label:
        fp = request.session.get("guest_fingerprint", "")
        if fp:
            result = await db.execute(
                select(Decision.requester_fingerprint)
                .where(Decision.queue_id == queue.id, Decision.requester_fingerprint != "")
                .group_by(Decision.requester_fingerprint)
                .order_by(func.min(Decision.decided_at))
            )
            fps = result.scalars().all()
            fp_map = {f: f"Guest-{i + 1}" for i, f in enumerate(fps)}
            guest_label = fp_map.get(fp, "Guest")

    return templates.TemplateResponse("guest/search.j2",
                                      {"request": request, "queue": queue, "code": code,
                                       "guest_label": guest_label})


@router.get("/not-allowed", response_class=HTMLResponse)
async def not_allowed(request: Request):
    return templates.TemplateResponse("not_allowed.j2", {"request": request})


@router.get("/api/queue/qr")
async def qr_code(request: Request, queue: HostQueue):
    if not queue:
        raise HTTPException(401, "Not authenticated.")
    buf = io.BytesIO()
    qrcode.make(f"{str(request.base_url).rstrip('/')}/q/{queue.url}").save(buf, format="PNG")
    buf.seek(0)
    return Response(content=buf.read(), media_type="image/png")
