"""Landing page, conformance et OpenAPI dynamique OGC (montés sous /oapi)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import common
from .openapi import build_openapi

router = APIRouter()

# Uniquement ce qui est implémenté ET testé (CLAUDE.md §5.4).
CONFORMANCE = [
    "http://www.opengis.net/spec/ogcapi-processes-1/1.0/conf/core",
    "http://www.opengis.net/spec/ogcapi-processes-1/1.0/conf/ogc-process-description",
    "http://www.opengis.net/spec/ogcapi-processes-1/1.0/conf/json",
    "http://www.opengis.net/spec/ogcapi-processes-1/1.0/conf/oas30",
    "http://www.opengis.net/spec/ogcapi-processes-1/1.0/conf/job-list",
    "http://www.opengis.net/spec/ogcapi-processes-1/1.0/conf/dismiss",
]


@router.get("", summary="Landing page", tags=["Capabilities"])
@router.get("/", include_in_schema=False)
def landing(request: Request) -> dict:
    b = common.oapi_base(request)
    return {
        "title": "QGIS Processing Server",
        "description": "OGC API - Processes pour les algorithmes et modèles QGIS Processing.",
        "links": [
            common.link(f"{b}", "self", title="Cette page"),
            common.link(f"{b}/api", "service-desc", common.OPENAPI_TYPE, "Définition OpenAPI"),
            # Documentation centralisée (OGC API + planifications) hors /oapi.
            common.link(f"{common.base_url(request)}/docs", "service-doc", "text/html", "Documentation Swagger"),
            common.link(f"{b}/conformance", common.REL_CONFORMANCE, title="Conformité"),
            common.link(f"{b}/processes", common.REL_PROCESSES, title="Processus"),
            common.link(f"{b}/jobs", common.REL_JOBS, title="Jobs"),
        ],
    }


@router.get("/conformance", summary="Classes de conformité", tags=["Capabilities"])
def conformance() -> dict:
    return {"conformsTo": CONFORMANCE}


@router.get("/api", include_in_schema=False)
def openapi_document(request: Request) -> JSONResponse:
    # URL relative sauf si PUBLIC_BASE_URL est fixée (évite le « mixed content » derrière un proxy TLS).
    spec = build_openapi(request.app, request.app.state.settings.public_base_url)
    return JSONResponse(spec, media_type=common.OPENAPI_TYPE)
