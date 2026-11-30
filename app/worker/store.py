"""Stockage d'état (SQLite) : jobs et planifications. Accès sérialisé par un verrou."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STATUS_ACCEPTED = "accepted"
STATUS_RUNNING = "running"
STATUS_SUCCESSFUL = "successful"
STATUS_FAILED = "failed"
STATUS_DISMISSED = "dismissed"
FINAL_STATUSES = {STATUS_SUCCESSFUL, STATUS_FAILED, STATUS_DISMISSED}

_JOBS = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    process_id TEXT NOT NULL,
    process_digest TEXT,
    status TEXT NOT NULL,
    progress INTEGER,
    message TEXT,
    created TEXT NOT NULL,
    started TEXT,
    finished TEXT,
    updated TEXT NOT NULL,
    inputs TEXT,
    results TEXT,
    schedule_id TEXT,
    owner TEXT,
    debug INTEGER NOT NULL DEFAULT 0
)
"""

_SCHEDULES = """
CREATE TABLE IF NOT EXISTS schedules (
    schedule_id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    process_id TEXT NOT NULL,
    title TEXT,
    inputs TEXT,
    rule TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    next_run TEXT,
    last_run TEXT,
    last_job_id TEXT,
    last_error TEXT,
    debug INTEGER NOT NULL DEFAULT 0
)
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class JobStore:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute(_JOBS)
            self._db.execute(_SCHEDULES)
            self._migrate()
            # Un redémarrage interrompt les jobs en cours : on ne les laisse pas « running ».
            self._db.execute(
                "UPDATE jobs SET status=?, message=?, finished=?, updated=? WHERE status IN (?,?)",
                (STATUS_FAILED, "Interrompu par un redémarrage du serveur", now(), now(),
                 STATUS_ACCEPTED, STATUS_RUNNING),
            )
            self._db.commit()

    def _migrate(self) -> None:
        cols = {r["name"] for r in self._db.execute("PRAGMA table_info(jobs)")}
        if "owner" not in cols:  # bases créées avant le cloisonnement : jobs visibles des admins seuls
            self._db.execute("ALTER TABLE jobs ADD COLUMN owner TEXT")
        for table in ("jobs", "schedules"):
            cols = {r["name"] for r in self._db.execute(f"PRAGMA table_info({table})")}
            if "debug" not in cols:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN debug INTEGER NOT NULL DEFAULT 0")

    # ------------------------------------------------------------------ jobs
    def create(
        self, process_id: str, digest: str, inputs: dict, owner: str, schedule_id: str | None = None,
        debug: bool = False,
    ) -> str:
        job_id = str(uuid.uuid4())
        t = now()
        with self._lock:
            self._db.execute(
                "INSERT INTO jobs (job_id, process_id, process_digest, status, progress, created,"
                " updated, inputs, schedule_id, owner, debug) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (job_id, process_id, digest, STATUS_ACCEPTED, 0, t, t, json.dumps(inputs),
                 schedule_id, owner, int(debug)),
            )
            self._db.commit()
        return job_id

    def update(self, job_id: str, **fields: Any) -> None:
        if "results" in fields:
            fields["results"] = json.dumps(fields["results"])
        fields["updated"] = now()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._db.execute(f"UPDATE jobs SET {cols} WHERE job_id=?", (*fields.values(), job_id))
            self._db.commit()

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return self._job_row(row) if row else None

    def list(
        self, limit: int, offset: int, status: str | None, process_id: str | None, owner: str | None
    ) -> list[dict]:
        """`owner=None` : tous les propriétaires (réservé aux admins par l'appelant)."""
        sql, args = "SELECT * FROM jobs WHERE 1=1", []
        for column, value in (("status", status), ("process_id", process_id), ("owner", owner)):
            if value:
                sql += f" AND {column}=?"
                args.append(value)
        sql += " ORDER BY created DESC, rowid DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._job_row(r) for r in rows]

    def has_active_job(self, schedule_id: str) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM jobs WHERE schedule_id=? AND status IN (?,?) LIMIT 1",
                (schedule_id, STATUS_ACCEPTED, STATUS_RUNNING),
            ).fetchone()
        return row is not None

    @staticmethod
    def _job_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["inputs"] = json.loads(d["inputs"]) if d.get("inputs") else {}
        d["results"] = json.loads(d["results"]) if d.get("results") else None
        d["debug"] = bool(d.get("debug"))
        return d

    # ------------------------------------------------------------- schedules
    def create_schedule(
        self, owner: str, process_id: str, inputs: dict, rule: dict, enabled: bool,
        next_run: str | None, title: str | None, debug: bool = False,
    ) -> str:
        schedule_id = str(uuid.uuid4())
        t = now()
        with self._lock:
            self._db.execute(
                "INSERT INTO schedules (schedule_id, owner, process_id, title, inputs, rule, enabled,"
                " created, updated, next_run, debug) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (schedule_id, owner, process_id, title, json.dumps(inputs), json.dumps(rule),
                 int(enabled), t, t, next_run, int(debug)),
            )
            self._db.commit()
        return schedule_id

    def update_schedule(self, schedule_id: str, **fields: Any) -> None:
        for key in ("inputs", "rule"):
            if key in fields:
                fields[key] = json.dumps(fields[key])
        for key in ("enabled", "debug"):
            if key in fields:
                fields[key] = int(fields[key])
        fields["updated"] = now()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._db.execute(
                f"UPDATE schedules SET {cols} WHERE schedule_id=?", (*fields.values(), schedule_id)
            )
            self._db.commit()

    def get_schedule(self, schedule_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM schedules WHERE schedule_id=?", (schedule_id,)
            ).fetchone()
        return self._schedule_row(row) if row else None

    def list_schedules(self, limit: int, offset: int, owner: str | None) -> list[dict]:
        sql, args = "SELECT * FROM schedules WHERE 1=1", []
        if owner:
            sql += " AND owner=?"
            args.append(owner)
        sql += " ORDER BY created DESC, rowid DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._schedule_row(r) for r in rows]

    def delete_schedule(self, schedule_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM schedules WHERE schedule_id=?", (schedule_id,))
            self._db.commit()

    def due_schedules(self, now_iso: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM schedules WHERE enabled=1 AND next_run IS NOT NULL AND next_run<=?"
                " ORDER BY next_run",
                (now_iso,),
            ).fetchall()
        return [self._schedule_row(r) for r in rows]

    @staticmethod
    def _schedule_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["inputs"] = json.loads(d["inputs"]) if d.get("inputs") else {}
        d["rule"] = json.loads(d["rule"])
        d["enabled"] = bool(d["enabled"])
        d["debug"] = bool(d["debug"])
        return d
