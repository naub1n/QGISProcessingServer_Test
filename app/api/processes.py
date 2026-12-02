"""/oapi/processes : catalogue (public), description (public) et exécution (authentifiée)."""

from __future__ import annotations

import json

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from app.core.auth import User, current_user
from app.core.errors import (
    DUPLICATED_PROCESS,
    FORBIDDEN,
    IMMUTABLE_PROCESS,
    INVALID_PARAMETER,
    NO_SUCH_PROCESS,
    SERVER_ERROR,
    UNSUPPORTED_MEDIA_TYPE,
    OgcError,
)
from app.registry.base import ProcessDescription
from app.registry.publish import MAX_CONTENT_BYTES, PublishError, Reason, publish, unpublish

from . import common
from .inputs import check_destinations, normalize_inputs, parse_debug, validate_inputs

router = APIRouter(tags=["Processes"])


def _links(desc: ProcessDescription, base: str) -> list[dict]:
    return [
        common.link(f"{base}/processes/{desc.id}", "self", title="Description du processus"),
        common.link(
            f"{base}/processes/{desc.id}/execution",
            "http://www.opengis.net/def/rel/ogc/1.0/execute",
            title="Exécution",
        ),
    ]


async def get_process_or_404(request: Request, process_id: str) -> ProcessDescription:
    desc = await run_in_threadpool(common.registry(request).get, process_id)
    if desc is None:
        raise OgcError(404, NO_SUCH_PROCESS, "Unknown process", f"Processus inconnu: {process_id}")
    return desc


@router.get("/processes", summary="Liste des processus")
async def list_processes(
    request: Request,
    limit: int = Query(100, ge=1, le=10000),
    offset: int = Query(0, ge=0),
) -> dict:
    base = common.oapi_base(request)
    items = await run_in_threadpool(common.registry(request).list)
    page = items[offset : offset + limit]
    links = [common.link(f"{base}/processes?limit={limit}&offset={offset}", "self")]
    if offset + limit < len(items):
        links.append(common.link(f"{base}/processes?limit={limit}&offset={offset + limit}", "next"))
    if offset > 0:
        links.append(
            common.link(f"{base}/processes?limit={limit}&offset={max(offset - limit, 0)}", "prev")
        )
    return {"processes": [{**d.summary(), "links": _links(d, base)} for d in page], "links": links}


@router.get("/processes/{process_id}", summary="Description d'un processus")
async def describe_process(request: Request, process_id: str) -> dict:
    desc = await get_process_or_404(request, process_id)
    return {**desc.full(), "links": _links(desc, common.oapi_base(request))}


# --- Deploy / Replace / Undeploy (OGC API - Processes Part 2, projet) --------------------------
PACKAGE_TYPES = ("application/ogcapppkg+json", "application/json")
_PUBLISH_ERRORS = {
    Reason.INVALID: (400, INVALID_PARAMETER, "Invalid package"),
    Reason.IMMUTABLE: (403, IMMUTABLE_PROCESS, "Immutable process"),
    Reason.DUPLICATE: (409, DUPLICATED_PROCESS, "Duplicated process"),
    Reason.NOT_FOUND: (404, NO_SUCH_PROCESS, "Unknown process"),
    Reason.STORAGE: (500, SERVER_ERROR, "Storage error"),
}
_PACKAGE_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "application/ogcapppkg+json": {
                "schema": {
                    "type": "object",
                    "required": ["processDescription", "executionUnit"],
                    "properties": {
                        "processDescription": {
                            "type": "object",
                            "required": ["id"],
                            "properties": {"id": {"type": "string", "example": "model:mon_modele"}},
                        },
                        "executionUnit": {
                            "type": "object",
                            "required": ["value"],
                            "properties": {
                                "mediaType": {"type": "string", "example": "application/x-qgis-model+xml"},
                                "value": {
                                    "type": "string",
                                    "description": "Contenu du fichier .model3 (XML) ou du script Python.",
                                },
                            },
                        },
                    },
                }
            }
        },
    }
}


def deployer(request: Request, user: User = Depends(current_user)) -> User:  # noqa: B008
    """Publishing a script means running arbitrary code; PUBLISH_ADMIN_ONLY restricts it to admins."""
    if request.app.state.settings.publish_admin_only and not user.is_admin:
        raise OgcError(403, FORBIDDEN, "Forbidden", "La publication de processus est réservée aux admins")
    return user


async def _read_package(request: Request) -> tuple[str | None, str]:
    """Returns (process id, source content) from an OGC Application Package."""
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type not in PACKAGE_TYPES:
        raise OgcError(415, UNSUPPORTED_MEDIA_TYPE, "Unsupported media type", f"Attendu : {PACKAGE_TYPES[0]}")
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > 2 * MAX_CONTENT_BYTES:  # JSON escaping margin
            raise OgcError(413, INVALID_PARAMETER, "Payload too large", "Paquet trop volumineux")
    try:
        package = json.loads(raw)
        content = package["executionUnit"]["value"]
        description = package.get("processDescription") or {}
        process_id = description.get("id") or (description.get("process") or {}).get("id")
        if not isinstance(content, str) or not isinstance(process_id, str | None):
            raise TypeError
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise OgcError(
            400,
            INVALID_PARAMETER,
            "Invalid package",
            'Attendu : {"processDescription": {"id": "..."}, "executionUnit": {"value": "..."}}',
        ) from exc
    return process_id, content


async def _run_publication(func, request: Request, *args, **kwargs):
    enabled = request.app.state.settings.enabled_providers
    try:
        return await run_in_threadpool(func, common.registry(request), enabled, *args, **kwargs)
    except PublishError as exc:
        status, type_, title = _PUBLISH_ERRORS[exc.reason]
        raise OgcError(status, type_, title, exc.detail) from exc


@router.post(
    "/processes", status_code=201, summary="Déployer un modèle ou un script", openapi_extra=_PACKAGE_BODY
)
async def deploy(request: Request, user: User = Depends(deployer)):  # noqa: B008
    process_id, content = await _read_package(request)
    if not process_id:
        raise OgcError(400, INVALID_PARAMETER, "Invalid package", "`processDescription.id` est obligatoire")
    desc = await _run_publication(publish, request, process_id, content, replace=False)
    base = common.oapi_base(request)
    return JSONResponse(
        {**desc.summary(), "links": _links(desc, base)},
        status_code=201,
        headers={"Location": f"{base}/processes/{desc.id}"},
    )


@router.put(
    "/processes/{process_id}",
    status_code=204,
    summary="Remplacer un modèle ou un script",
    openapi_extra=_PACKAGE_BODY,
)
async def replace(request: Request, process_id: str, user: User = Depends(deployer)):  # noqa: B008
    declared, content = await _read_package(request)
    if declared and declared != process_id:
        raise OgcError(400, INVALID_PARAMETER, "Invalid package", "L'identifiant du paquet diffère de l'URL")
    await _run_publication(publish, request, process_id, content, replace=True)
    return Response(status_code=204)


@router.delete("/processes/{process_id}", status_code=204, summary="Retirer un modèle ou un script")
async def undeploy(request: Request, process_id: str, user: User = Depends(deployer)):  # noqa: B008
    await _run_publication(unpublish, request, process_id)
    return Response(status_code=204)


@router.post("/processes/{process_id}/execution", summary="Exécution d'un processus")
async def execute(
    request: Request,
    process_id: str,
    body: dict = Body(default={}),  # noqa: B008
    user: User = Depends(current_user),  # noqa: B008
):
    desc = await get_process_or_404(request, process_id)
    inputs = normalize_inputs(body.get("inputs") or {})
    inputs = check_destinations(desc, inputs, request.app.state.settings)
    validate_inputs(desc, inputs)
    debug = parse_debug(body)

    manager = common.jobs(request)
    base = common.oapi_base(request)
    job_id = manager.submit(desc, inputs, owner=user.name, debug=debug)

    # Exécution TOUJOURS asynchrone (jobControlOptions = ["async-execute"]), avec ou sans `Prefer`.
    job = manager.store.get(job_id)
    headers = {"Location": f"{base}/jobs/{job_id}"}
    if "respond-async" in request.headers.get("prefer", ""):
        headers["Preference-Applied"] = "respond-async"
    return JSONResponse(common.status_info(job, base), status_code=201, headers=headers)
