"""Gestionnaire de jobs : exécution asynchrone en sous-process (qgis_process) ou stub."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from typing import Any

from app.core.config import Settings
from app.registry.base import ProcessDescription

from . import store as st
from .store import JobStore

log = logging.getLogger(__name__)


class JobFailed(Exception):
    pass


class JobManager:
    def __init__(self, settings: Settings, store: JobStore):
        self._s = settings
        self._store = store
        self._sem = asyncio.Semaphore(settings.max_concurrent_jobs)
        self._tasks: dict[str, asyncio.Task] = {}
        self._procs: dict[str, asyncio.subprocess.Process] = {}

    @property
    def store(self) -> JobStore:
        return self._store

    def job_dir(self, job_id: str):
        return self._s.results_dir / job_id

    # ------------------------------------------------------------------ API
    def submit(
        self, desc: ProcessDescription, inputs: dict[str, Any], owner: str, schedule_id: str | None = None
    ) -> str:
        job_id = self._store.create(desc.id, desc.digest, inputs, owner, schedule_id)
        self._tasks[job_id] = asyncio.create_task(self._run(job_id, desc, dict(inputs)))
        return job_id

    def dismiss(self, job_id: str) -> None:
        """Annule un job actif ou supprime un job terminé (résultats compris)."""
        job = self._store.get(job_id)
        if job is None:
            return
        proc = self._procs.get(job_id)
        if proc and proc.returncode is None:
            proc.kill()
        task = self._tasks.get(job_id)
        if task and not task.done():
            self._store.update(job_id, status=st.STATUS_DISMISSED, finished=st.now(), message="Annulé")
            task.cancel()
        else:
            shutil.rmtree(self.job_dir(job_id), ignore_errors=True)
            self._store.update(job_id, status=st.STATUS_DISMISSED, finished=st.now(), results=None)

    # ------------------------------------------------------------ exécution
    async def _run(self, job_id: str, desc: ProcessDescription, inputs: dict[str, Any]) -> None:
        try:
            async with self._sem:
                if (self._store.get(job_id) or {}).get("status") == st.STATUS_DISMISSED:
                    return
                self._store.update(job_id, status=st.STATUS_RUNNING, started=st.now(), progress=0)
                inputs = self._with_destinations(job_id, desc, inputs)
                if self._s.backend == "stub":
                    results = await self._run_stub(inputs)
                else:
                    results = await self._run_qgis(job_id, desc.id, inputs)
            self._store.update(
                job_id, status=st.STATUS_SUCCESSFUL, finished=st.now(), progress=100, results=results
            )
        except asyncio.CancelledError:
            pass  # dismiss() a déjà positionné le statut
        except JobFailed as exc:
            self._store.update(job_id, status=st.STATUS_FAILED, finished=st.now(), message=str(exc))
        except Exception as exc:
            log.exception("Job %s en erreur", job_id)
            self._store.update(job_id, status=st.STATUS_FAILED, finished=st.now(), message=repr(exc))
        finally:
            self._procs.pop(job_id, None)
            self._tasks.pop(job_id, None)

    def _with_destinations(self, job_id: str, desc: ProcessDescription, inputs: dict) -> dict:
        """Les sorties non fournies sont écrites dans RESULTS_DIR/<jobId>/."""
        out_dir = self.job_dir(job_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        merged = dict(inputs)
        for name, out in desc.outputs.items():
            ext = out.get("schema", {}).get("x-qgis", {}).get("defaultExtension")
            if ext and name not in merged:
                merged[name] = str(out_dir / f"{name}.{ext}")
        return merged

    async def _run_stub(self, inputs: dict[str, Any]) -> dict[str, Any]:
        delay = float(inputs.get("delay", 0) or 0)
        await asyncio.sleep(delay)
        if inputs.get("fail"):
            raise JobFailed("Échec demandé (stub)")
        return {"echo": inputs}

    async def _run_qgis(self, job_id: str, algo_id: str, inputs: dict[str, Any]) -> dict[str, Any]:
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
        proc = await asyncio.create_subprocess_exec(
            self._s.qgis_process_bin, "run", algo_id, "-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        self._procs[job_id] = proc
        payload = json.dumps({"inputs": inputs}).encode()
        try:
            out, err = await asyncio.wait_for(proc.communicate(payload), self._s.job_timeout_seconds)
        except asyncio.TimeoutError:
            proc.kill()
            raise JobFailed(f"Délai dépassé ({self._s.job_timeout_seconds}s)") from None
        if proc.returncode != 0:
            tail = (err or out).decode(errors="replace")[-800:]
            raise JobFailed(f"qgis_process a échoué (code {proc.returncode}): {tail}")
        return self._parse_results(out.decode(errors="replace"))

    @staticmethod
    def _parse_results(stdout: str) -> dict[str, Any]:
        """qgis_process peut écrire des logs avant le JSON : on isole le premier objet JSON."""
        start = stdout.find("{")
        if start < 0:
            raise JobFailed("Sortie de qgis_process non JSON")
        try:
            data, _ = json.JSONDecoder().raw_decode(stdout[start:])
        except ValueError as exc:
            raise JobFailed(f"Sortie de qgis_process illisible: {exc}") from exc
        return data.get("results", data)
