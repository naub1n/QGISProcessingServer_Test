"""/oapi/jobs : liste, statut, résultats, annulation — authentifiés et cloisonnés par propriétaire."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, StreamingResponse

from app.core.auth import User, current_user
from app.core.errors import NO_SUCH_JOB, RESULT_NOT_READY, SERVER_ERROR, OgcError
from app.worker.logs import read_redacted

from . import common

router = APIRouter(tags=["Jobs"])


def _job_or_404(request: Request, job_id: str, user: User) -> dict:
    """404 (jamais 403) si le job n'existe pas OU appartient à un autre utilisateur."""
    job = common.jobs(request).store.get(job_id)
    if job is None or not user.can_access(job.get("owner")):
        raise OgcError(404, NO_SUCH_JOB, "Unknown job", f"Job inconnu: {job_id}")
    return job


@router.get("/jobs", summary="Liste des jobs")
def list_jobs(
    request: Request,
    limit: int = Query(10, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    # "" = pas de filtre (évite anyOf/null, invalide en OpenAPI 3.0)
    status: str = "",
    processID: str = "",
    owner: str = Query("", description="Admin uniquement : filtrer par utilisateur"),
    user: User = Depends(current_user),  # noqa: B008
) -> dict:
    base = common.oapi_base(request)
    # Un non-admin ne voit que ses jobs ; `owner` est ignoré pour lui.
    owner_filter = (owner or None) if user.is_admin else user.name
    rows = common.jobs(request).store.list(limit, offset, status or None, processID or None, owner_filter)
    links = [common.link(f"{base}/jobs?limit={limit}&offset={offset}", "self")]
    if len(rows) == limit:
        links.append(common.link(f"{base}/jobs?limit={limit}&offset={offset + limit}", "next"))
    return {"jobs": [common.status_info(r, base) for r in rows], "links": links}


@router.get("/jobs/{job_id}", summary="Statut d'un job")
def job_status(request: Request, job_id: str, user: User = Depends(current_user)) -> dict:  # noqa: B008
    return common.status_info(_job_or_404(request, job_id, user), common.oapi_base(request))


@router.get("/jobs/{job_id}/results", summary="Résultats d'un job")
def job_results(request: Request, job_id: str, user: User = Depends(current_user)) -> dict:  # noqa: B008
    job = _job_or_404(request, job_id, user)
    if job["status"] == "failed":
        raise OgcError(500, SERVER_ERROR, "Job failed", job.get("message"))
    if job["status"] != "successful":
        raise OgcError(404, RESULT_NOT_READY, "Result not ready", f"Statut: {job['status']}")
    manager = common.jobs(request)
    return common.results_document(job, common.oapi_base(request), manager.job_dir(job_id))


@router.get("/jobs/{job_id}/logs", summary="Journal d'exécution d'un job (extension)")
def job_logs(
    request: Request, job_id: str, user: User = Depends(current_user)  # noqa: B008
) -> StreamingResponse:
    _job_or_404(request, job_id, user)
    path = common.jobs(request).log_path(job_id)
    if not path.is_file():
        raise OgcError(404, RESULT_NOT_READY, "Log not available", "Aucun journal pour ce job")
    return StreamingResponse(read_redacted(path), media_type="text/plain; charset=utf-8")


@router.delete("/jobs/{job_id}", summary="Annule ou supprime un job")
def dismiss_job(request: Request, job_id: str, user: User = Depends(current_user)) -> dict:  # noqa: B008
    _job_or_404(request, job_id, user)
    common.jobs(request).dismiss(job_id)
    return common.status_info(_job_or_404(request, job_id, user), common.oapi_base(request))


@router.get("/jobs/{job_id}/files/{file_path:path}", summary="Fichier produit par un job")
def job_file(
    request: Request, job_id: str, file_path: str, user: User = Depends(current_user)  # noqa: B008
) -> FileResponse:
    _job_or_404(request, job_id, user)
    root = common.jobs(request).job_dir(job_id).resolve()
    target = (root / file_path).resolve()
    if not target.is_relative_to(root) or not target.is_file():  # anti-traversée de répertoires
        raise OgcError(404, NO_SUCH_JOB, "Unknown file", file_path)
    return FileResponse(target)
