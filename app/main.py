"""Point d'entrée : `uvicorn app.main:create_app --factory`."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool

from app import __version__
from app.api import jobs, landing, misc, processes, schedules
from app.api.common import OAPI_PREFIX
from app.core.config import Settings
from app.core.errors import install_handlers
from app.registry import create_registry
from app.scheduler.service import Scheduler
from app.worker import auth_configs, connections
from app.worker.manager import JobManager
from app.worker.store import JobStore

log = logging.getLogger(__name__)


async def _warmup(registry) -> None:
    start = time.monotonic()
    log.info("Chargement du catalogue d'algorithmes (initialisation de QGIS)...")
    try:
        items = await run_in_threadpool(registry.list)
        log.info("Catalogue prêt : %d processus en %.1fs", len(items), time.monotonic() - start)
    except Exception:
        log.exception("Échec du chargement du catalogue")


def create_app(settings: Settings | None = None) -> FastAPI:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.results_dir.mkdir(parents=True, exist_ok=True)
        settings.algorithms_dir.mkdir(parents=True, exist_ok=True)
        app.state.settings = settings
        # Avant toute initialisation de QGIS et tout job.
        await run_in_threadpool(auth_configs.setup, settings)
        app.state.registry = create_registry(settings)
        app.state.store = JobStore(settings.db_path)
        app.state.jobs = JobManager(settings, app.state.store)
        # Préchauffage en tâche de fond : l'initialisation de QGIS (plusieurs secondes) ne
        # doit pas tomber sur la première requête d'un client (timeout de proxy).
        background = [
            asyncio.create_task(_warmup(app.state.registry)),
            asyncio.create_task(run_in_threadpool(connections.log_at_startup, settings)),
        ]
        app.state.scheduler = Scheduler(settings, app.state.store, app.state.jobs, app.state.registry)
        if settings.scheduler_enabled:
            background.append(asyncio.create_task(app.state.scheduler.run()))
        yield
        for task in background:
            task.cancel()
        close = getattr(app.state.registry, "close", None)
        if close:
            close()

    # openapi_url/docs_url désactivés : /oapi/api, /schedules/api et /docs sont fournis par les routeurs.
    app = FastAPI(
        title="QGIS Processing Server",
        version=__version__,
        lifespan=lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    install_handlers(app)
    app.include_router(misc.router)
    for router in (landing.router, processes.router, jobs.router):
        app.include_router(router, prefix=OAPI_PREFIX)
    app.include_router(schedules.router)
    return app
