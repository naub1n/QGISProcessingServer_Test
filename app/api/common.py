"""Aides communes aux routeurs : URL de base, liens OGC, documents de statut et de résultats."""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any

from fastapi import Request

from app.core import clock
from app.registry.base import Registry
from app.worker.manager import JobManager

OAPI_PREFIX = "/oapi"
SCHEDULES_PREFIX = "/schedules"

REL_PROCESSES = "http://www.opengis.net/def/rel/ogc/1.0/processes"
REL_JOBS = "http://www.opengis.net/def/rel/ogc/1.0/job-list"
REL_CONFORMANCE = "http://www.opengis.net/def/rel/ogc/1.0/conformance"
REL_RESULTS = "http://www.opengis.net/def/rel/ogc/1.0/results"
OPENAPI_TYPE = "application/vnd.oai.openapi+json;version=3.0"


def base_url(request: Request) -> str:
    """Racine publique du site (sans préfixe), ex. https://monsite."""
    configured = request.app.state.settings.public_base_url
    return configured or str(request.base_url).rstrip("/")


def oapi_base(request: Request) -> str:
    """Racine des ressources OGC API, ex. https://monsite/oapi."""
    return base_url(request) + OAPI_PREFIX


def schedules_base(request: Request) -> str:
    return base_url(request) + SCHEDULES_PREFIX


def registry(request: Request) -> Registry:
    return request.app.state.registry


def jobs(request: Request) -> JobManager:
    return request.app.state.jobs


def link(href: str, rel: str, type_: str = "application/json", title: str | None = None) -> dict:
    out = {"href": href, "rel": rel, "type": type_}
    if title:
        out["title"] = title
    return out


def status_info(job: dict[str, Any], base: str) -> dict[str, Any]:
    """`base` = racine OGC (…/oapi)."""
    jid = job["job_id"]
    doc: dict[str, Any] = {
        "processID": job["process_id"],
        "type": "process",
        "jobID": jid,
        "status": job["status"],
        "created": clock.display(job["created"]),
        "updated": clock.display(job["updated"]),
        "owner": job.get("owner"),
    }
    for key in ("started", "finished"):
        if job.get(key) is not None:
            doc[key] = clock.display(job[key])
    for key in ("message", "progress"):
        if job.get(key) is not None:
            doc[key] = job[key]
    if job.get("schedule_id"):
        doc["scheduleID"] = job["schedule_id"]
    if job.get("debug"):
        doc["debug"] = True
    doc["links"] = [link(f"{base}/jobs/{jid}", "self", title="Statut du job")]
    if job.get("started") is not None and job["status"] != "dismissed":
        doc["links"].append(link(f"{base}/jobs/{jid}/logs", "related", "text/plain", "Journal d'exécution"))
    if job["status"] == "successful":
        doc["links"].append(link(f"{base}/jobs/{jid}/results", REL_RESULTS, title="Résultats"))
    return doc


def results_document(job: dict[str, Any], base: str, job_dir: Path) -> dict[str, Any]:
    """Les valeurs qui sont des fichiers du dossier du job deviennent des liens `href`."""
    prefix = str(job_dir)
    out: dict[str, Any] = {}
    for name, value in (job.get("results") or {}).items():
        if isinstance(value, str) and value.startswith(prefix):
            rel = Path(value).relative_to(job_dir).as_posix()
            mime = mimetypes.guess_type(value)[0] or "application/octet-stream"
            out[name] = {"href": f"{base}/jobs/{job['job_id']}/files/{rel}", "type": mime}
        else:
            out[name] = value
    return out
