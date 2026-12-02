"""/schedules : planification (extension hors OGC API, CLAUDE.md §6) — authentifiée et cloisonnée."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from app.core import clock
from app.core.auth import User, current_user
from app.core.errors import INVALID_PARAMETER, NO_SUCH_PROCESS, NO_SUCH_SCHEDULE, OgcError
from app.scheduler.rules import first_run, fmt, parse_rule

from . import common
from .inputs import check_destinations, normalize_inputs, parse_debug, validate_inputs
from .openapi import build_schedules_openapi

router = APIRouter(prefix=common.SCHEDULES_PREFIX, tags=["Schedules"])

SCHEDULE_BODY = {
    "type": "object",
    "required": ["processId", "schedule"],
    "properties": {
        "title": {"type": "string"},
        "processId": {"type": "string", "example": "native:buffer"},
        "inputs": {"type": "object"},
        "schedule": {
            "type": "object",
            "description": "Exactement une clé parmi cron, everySeconds, at (heure locale du serveur).",
            "properties": {
                "cron": {"type": "string", "example": "0 6 * * 1"},
                "everySeconds": {"type": "integer", "minimum": 60},
                "at": {"type": "string", "format": "date-time"},
            },
        },
        "enabled": {"type": "boolean", "default": True},
        "debug": {"type": "boolean", "default": False, "description": "Journal détaillé des jobs créés."},
    },
}
_BODY_DOC = {
    "requestBody": {"required": True, "content": {"application/json": {"schema": SCHEDULE_BODY}}}
}


def _view(s: dict[str, Any], base: str) -> dict[str, Any]:
    links = [common.link(f"{base}/{s['schedule_id']}", "self")]
    return {
        "scheduleId": s["schedule_id"],
        "title": s.get("title"),
        "owner": s["owner"],
        "processId": s["process_id"],
        "inputs": s["inputs"],
        "schedule": {"at": clock.display(s["rule"]["at"])} if "at" in s["rule"] else s["rule"],
        "enabled": s["enabled"],
        "debug": s["debug"],
        "created": clock.display(s["created"]),
        "updated": clock.display(s["updated"]),
        "nextRun": clock.display(s.get("next_run")),
        "lastRun": clock.display(s.get("last_run")),
        "lastJobId": s.get("last_job_id"),
        "lastError": s.get("last_error"),
        "links": links,
    }


def _get_or_404(request: Request, schedule_id: str, user: User) -> dict[str, Any]:
    s = request.app.state.store.get_schedule(schedule_id)
    if s is None or not user.can_access(s["owner"]):  # 404, jamais 403
        raise OgcError(404, NO_SUCH_SCHEDULE, "Unknown schedule", f"Planification inconnue: {schedule_id}")
    return s


async def _parse_body(request: Request, body: dict) -> dict[str, Any]:
    process_id = body.get("processId")
    if not isinstance(process_id, str) or not process_id:
        raise OgcError(400, INVALID_PARAMETER, "Invalid schedule", "`processId` est requis")
    desc = await run_in_threadpool(common.registry(request).get, process_id)
    if desc is None:
        raise OgcError(404, NO_SUCH_PROCESS, "Unknown process", f"Processus inconnu: {process_id}")
    raw_inputs = body.get("inputs") or {}
    if not isinstance(raw_inputs, dict):
        raise OgcError(400, INVALID_PARAMETER, "Invalid schedule", "`inputs` doit être un objet")
    inputs = check_destinations(desc, normalize_inputs(raw_inputs), request.app.state.settings)
    validate_inputs(desc, inputs)
    try:
        rule = parse_rule(body.get("schedule"), request.app.state.settings.schedule_min_interval_seconds)
    except ValueError as exc:
        raise OgcError(400, INVALID_PARAMETER, "Invalid schedule", str(exc)) from exc
    enabled = body.get("enabled", True)
    if not isinstance(enabled, bool):
        raise OgcError(400, INVALID_PARAMETER, "Invalid schedule", "`enabled` doit être un booléen")
    title = body.get("title")
    if title is not None and not isinstance(title, str):
        raise OgcError(400, INVALID_PARAMETER, "Invalid schedule", "`title` doit être une chaîne")
    nxt = first_run(rule, datetime.now(timezone.utc)) if enabled else None
    return {
        "process_id": process_id, "inputs": inputs, "rule": rule, "enabled": enabled,
        "title": title, "next_run": fmt(nxt) if nxt else None, "debug": parse_debug(body),
    }


@router.get("/api", include_in_schema=False)
def schedules_openapi(request: Request) -> JSONResponse:
    return JSONResponse(build_schedules_openapi(request.app, request.app.state.settings.public_base_url))


@router.get("", summary="Liste des planifications")
def list_schedules(
    request: Request,
    limit: int = Query(10, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    owner: str = Query("", description="Admin uniquement : filtrer par utilisateur"),
    user: User = Depends(current_user),  # noqa: B008
) -> dict:
    base = common.schedules_base(request)
    owner_filter = (owner or None) if user.is_admin else user.name
    rows = request.app.state.store.list_schedules(limit, offset, owner_filter)
    links = [common.link(f"{base}?limit={limit}&offset={offset}", "self")]
    if len(rows) == limit:
        links.append(common.link(f"{base}?limit={limit}&offset={offset + limit}", "next"))
    return {"schedules": [_view(r, base) for r in rows], "links": links}


@router.post("", summary="Crée une planification", status_code=201, openapi_extra=_BODY_DOC)
async def create_schedule(
    request: Request,
    body: dict = Body(...),  # noqa: B008
    user: User = Depends(current_user),  # noqa: B008
) -> JSONResponse:
    data = await _parse_body(request, body)
    store = request.app.state.store
    sid = store.create_schedule(
        user.name, data["process_id"], data["inputs"], data["rule"], data["enabled"],
        data["next_run"], data["title"], data["debug"],
    )
    base = common.schedules_base(request)
    return JSONResponse(
        _view(store.get_schedule(sid), base), status_code=201, headers={"Location": f"{base}/{sid}"}
    )


@router.get("/{schedule_id}", summary="Détail d'une planification")
def get_schedule(request: Request, schedule_id: str, user: User = Depends(current_user)) -> dict:  # noqa: B008
    return _view(_get_or_404(request, schedule_id, user), common.schedules_base(request))


@router.put("/{schedule_id}", summary="Remplace une planification", openapi_extra=_BODY_DOC)
async def replace_schedule(
    request: Request,
    schedule_id: str,
    body: dict = Body(...),  # noqa: B008
    user: User = Depends(current_user),  # noqa: B008
) -> dict:
    _get_or_404(request, schedule_id, user)
    data = await _parse_body(request, body)
    store = request.app.state.store
    store.update_schedule(schedule_id, **data, last_error=None)  # le propriétaire ne change jamais
    return _view(store.get_schedule(schedule_id), common.schedules_base(request))


@router.delete("/{schedule_id}", summary="Supprime une planification", status_code=204)
def delete_schedule(request: Request, schedule_id: str, user: User = Depends(current_user)) -> Response:  # noqa: B008
    _get_or_404(request, schedule_id, user)
    request.app.state.store.delete_schedule(schedule_id)
    return Response(status_code=204)
