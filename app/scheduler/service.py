"""Planificateur : transforme les planifications échues en jobs standards.

Tourne dans le process de l'API (UNE seule instance de l'API, sinon exécutions en double).
Politique anti-chevauchement : si un job de la planification est encore `accepted`/`running`,
l'échéance est sautée (aucun job créé).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from fastapi.concurrency import run_in_threadpool

from app.core.config import Settings
from app.registry.base import Registry
from app.worker.manager import JobManager
from app.worker.store import JobStore

from .rules import fmt, next_run

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(self, settings: Settings, store: JobStore, jobs: JobManager, registry: Registry):
        self._s = settings
        self._store = store
        self._jobs = jobs
        self._registry = registry

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Erreur du planificateur")
            await asyncio.sleep(self._s.scheduler_tick_seconds)

    async def tick(self, now: datetime | None = None) -> None:
        now = now or datetime.now(timezone.utc)
        for schedule in self._store.due_schedules(fmt(now)):
            await self._fire(schedule, now)

    async def _fire(self, schedule: dict, now: datetime) -> None:
        sid = schedule["schedule_id"]
        nxt = next_run(schedule["rule"], now)
        updates: dict = {"next_run": fmt(nxt) if nxt else None}
        if nxt is None:  # exécution unique : la planification se désactive
            updates["enabled"] = False

        if self._store.has_active_job(sid):
            log.info("Planification %s : échéance sautée (job précédent en cours)", sid)
            updates["last_error"] = "Échéance sautée : le job précédent est encore en cours"
        else:
            desc = await run_in_threadpool(self._registry.get, schedule["process_id"])
            if desc is None:
                log.warning("Planification %s : processus inconnu %s", sid, schedule["process_id"])
                updates["last_error"] = f"Processus inconnu : {schedule['process_id']}"
            else:
                job_id = self._jobs.submit(
                    desc, schedule["inputs"], schedule["owner"], sid, schedule["debug"]
                )
                updates.update(last_run=fmt(now), last_job_id=job_id, last_error=None)
                log.info("Planification %s : job %s créé", sid, job_id)
        self._store.update_schedule(sid, **updates)
