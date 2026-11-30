"""Erreurs OGC API - Processes au format Problem Details (RFC 7807)."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

_EXC = "http://www.opengis.net/def/exceptions/ogcapi-processes-1/1.0"

# À vérifier contre la norme lors de la validation de conformité (voir CLAUDE.md §5.3).
NO_SUCH_PROCESS = f"{_EXC}/no-such-process"
NO_SUCH_JOB = f"{_EXC}/no-such-job"
RESULT_NOT_READY = f"{_EXC}/result-not-ready"
INVALID_PARAMETER = "http://www.opengis.net/def/exceptions/ogcapi-common-1/1.0/invalid-parameter"
NO_SUCH_SCHEDULE = "https://qgis-processing-server/exceptions/no-such-schedule"
UNAUTHORIZED = "about:blank"  # RFC 7807 : pas de type spécifique, title = « Unauthorized »
NO_SUCH_RESOURCE ="http://www.opengis.net/def/exceptions/ogcapi-common-1/1.0/not-found"
SERVER_ERROR = "http://www.opengis.net/def/exceptions/ogcapi-common-1/1.0/server-error"

# Part 2 (projet 20-044) : URI à revérifier sur le texte définitif.
_EXC2 = "https://www.opengis.net/def/exceptions/ogcapi-processes-2/1.0"
DUPLICATED_PROCESS = f"{_EXC2}/duplicated-process"
IMMUTABLE_PROCESS = f"{_EXC2}/immutable-process"
UNSUPPORTED_MEDIA_TYPE = f"{_EXC2}/unsupported-media-type"
FORBIDDEN = "about:blank"

PROBLEM_JSON = "application/problem+json"


class OgcError(Exception):
    def __init__(self, status: int, type_: str, title: str, detail: str | None = None):
        self.status = status
        self.type = type_
        self.title = title
        self.detail = detail


def problem(status: int, type_: str, title: str, detail: str | None = None) -> JSONResponse:
    body: dict = {"type": type_, "title": title, "status": status}
    if detail:
        body["detail"] = detail
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON)


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(OgcError)
    async def _ogc(_: Request, exc: OgcError) -> JSONResponse:
        return problem(exc.status, exc.type, exc.title, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        return problem(400, INVALID_PARAMETER, "Invalid request", str(exc.errors()))

    @app.exception_handler(404)
    async def _not_found(_: Request, exc) -> JSONResponse:
        return problem(404, NO_SUCH_RESOURCE, "Not found", getattr(exc, "detail", None))
