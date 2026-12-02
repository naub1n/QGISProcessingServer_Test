"""Gestionnaire de jobs : exécution asynchrone en sous-process (runner.py, PyQGIS) ou stub."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.destinations import check_destination
from app.registry.base import ProcessDescription

from . import store as st
from .logs import redact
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

    def log_path(self, job_id: str) -> Path:
        """Hors de RESULTS_DIR : le journal n'est servi que masqué, par /jobs/{id}/logs."""
        return self._s.logs_dir / f"{job_id}.log"

    # ------------------------------------------------------------------ API
    def submit(
        self, desc: ProcessDescription, inputs: dict[str, Any], owner: str, schedule_id: str | None = None,
        debug: bool = False,
    ) -> str:
        job_id = self._store.create(desc.id, desc.digest, inputs, owner, schedule_id, debug)
        self._tasks[job_id] = asyncio.create_task(self._run(job_id, desc, dict(inputs), debug))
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
            self.log_path(job_id).unlink(missing_ok=True)
            self._store.update(job_id, status=st.STATUS_DISMISSED, finished=st.now(), results=None)

    # ------------------------------------------------------------ exécution
    async def _run(self, job_id: str, desc: ProcessDescription, inputs: dict[str, Any], debug: bool) -> None:
        try:
            async with self._sem:
                if (self._store.get(job_id) or {}).get("status") == st.STATUS_DISMISSED:
                    return
                self._store.update(job_id, status=st.STATUS_RUNNING, started=st.now(), progress=0)
                inputs = self._with_destinations(job_id, desc, inputs)
                self._s.logs_dir.mkdir(parents=True, exist_ok=True)
                if self._s.backend == "stub":
                    results = await self._run_stub(job_id, inputs, debug)
                else:
                    results = await self._run_qgis(job_id, desc.id, inputs, debug)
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
        """Les sorties non fournies sont écrites dans RESULTS_DIR/<jobId>/.

        Les destinations fournies sont revérifiées : une planification peut dater d'une autre configuration.
        """
        for name, value in inputs.items():
            if desc.inputs.get(name, {}).get("schema", {}).get("x-qgis", {}).get("destination"):
                try:
                    check_destination(value, self._s)
                except ValueError as exc:
                    raise JobFailed(f"{name} : {exc}") from exc
        out_dir = self.job_dir(job_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        merged = dict(inputs)
        for name, out in desc.outputs.items():
            ext = out.get("schema", {}).get("x-qgis", {}).get("defaultExtension")
            if ext and name not in merged:
                merged[name] = str(out_dir / f"{name}.{ext}")
        return merged

    async def _run_stub(self, job_id: str, inputs: dict[str, Any], debug: bool) -> dict[str, Any]:
        text = f"Paramètres : {json.dumps(inputs)}\n" + ("mode debug\n" if debug else "")
        self.log_path(job_id).write_text(text, encoding="utf-8")
        await asyncio.sleep(float(inputs.get("delay", 0) or 0))
        if inputs.get("fail"):
            raise JobFailed("Échec demandé (stub)")
        return {"echo": inputs}

    async def _run_qgis(
        self, job_id: str, algo_id: str, inputs: dict[str, Any], debug: bool
    ) -> dict[str, Any]:
        root = str(Path(__file__).resolve().parents[2])  # `app` must be importable by the runner
        env = {
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONPATH": os.pathsep.join(p for p in (root, os.environ.get("PYTHONPATH")) if p),
            "ALGORITHMS_DIR": str(self._s.algorithms_dir.resolve()),
        }
        log_file = self.log_path(job_id)
        result_file = (self._s.logs_dir / f"{job_id}.result.json").resolve()
        # The log is written directly to disk: complete even after a crash or a timeout.
        with log_file.open("wb") as log_handle:
            proc = await asyncio.create_subprocess_exec(
                self._s.qgis_python_bin, "-m", "app.worker.runner", algo_id, str(result_file),
                stdin=asyncio.subprocess.PIPE,
                stdout=log_handle,
                stderr=log_handle,
                env=env,
            )
        self._procs[job_id] = proc
        payload = json.dumps({"inputs": inputs, "debug": debug}).encode()
        try:
            await asyncio.wait_for(proc.communicate(payload), self._s.job_timeout_seconds)
            return self._read_outcome(result_file, log_file, proc.returncode)
        except asyncio.TimeoutError:
            proc.kill()
            raise JobFailed(f"Délai dépassé ({self._s.job_timeout_seconds}s)") from None
        finally:
            result_file.unlink(missing_ok=True)

    @staticmethod
    def _read_outcome(result_file: Path, log_file: Path, returncode: int | None) -> dict[str, Any]:
        try:
            outcome = json.loads(result_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):  # crash: no result was written
            tail = log_file.read_text(encoding="utf-8", errors="replace")[-2000:]
            message = f"Le processus d'exécution s'est arrêté (code {returncode}) : {tail}"
            raise JobFailed(redact(message)) from None
        if "error" in outcome:
            raise JobFailed(redact(f"L'exécution a échoué : {outcome['error'][-4000:]}"))
        return outcome["results"]
