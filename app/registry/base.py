"""Registre dynamique des processus : interface et cache à invalidation par empreinte."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

JOB_CONTROL_OPTIONS = ["async-execute"]  # pas d'exécution synchrone (décision du 2026-11-25)
OUTPUT_TRANSMISSION = ["value", "reference"]
# Types that can be deployed / replaced / undeployed, and their sub-folder in ALGORITHMS_DIR.
MUTABLE_TYPES = {"model": "models", "script": "scripts"}


@dataclass
class ProcessDescription:
    """Description d'un processus, indépendante du backend (QGIS ou stub)."""

    id: str  # "<type>:<algorithme>", ex. native:buffer
    title: str
    description: str = ""
    keywords: list[str] = field(default_factory=list)
    version: str = "1.0.0"
    inputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    outputs: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def type(self) -> str:
        return self.id.split(":", 1)[0]

    @property
    def digest(self) -> str:
        """Empreinte de la description (stockée avec chaque job)."""
        raw = json.dumps(
            [self.id, self.inputs, self.outputs, self.version], sort_keys=True, default=str
        )
        return hashlib.sha1(raw.encode()).hexdigest()[:12]

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "keywords": self.keywords,
            "version": self.version,
            "jobControlOptions": JOB_CONTROL_OPTIONS,
            "outputTransmission": OUTPUT_TRANSMISSION,
            "mutable": self.type in MUTABLE_TYPES,
        }

    def full(self) -> dict[str, Any]:
        return {**self.summary(), "inputs": self.inputs, "outputs": self.outputs}


class Registry(ABC):
    @abstractmethod
    def version(self) -> str:
        """Identifiant d'état du catalogue (change quand le catalogue change)."""

    @abstractmethod
    def list(self) -> list[ProcessDescription]: ...

    @abstractmethod
    def get(self, process_id: str) -> ProcessDescription | None: ...


class CachedRegistry(Registry):
    """Cache invalidé par l'empreinte (chemin, mtime, taille) du dossier algorithms/."""

    def __init__(self, algorithms_dir: Path, check_interval: float = 0.0):
        self._dir = algorithms_dir
        self._interval = check_interval
        self._lock = threading.Lock()
        self._fingerprint: str | None = None
        self._last_check = 0.0
        self._cache: dict[str, ProcessDescription] = {}

    # -- à implémenter par les backends -------------------------------------------------
    @abstractmethod
    def _load_all(self) -> dict[str, ProcessDescription]: ...

    @abstractmethod
    def extension(self, kind: str) -> str:
        """File extension of a `model` or `script` source."""

    @abstractmethod
    def inspect(self, kind: str, path: Path) -> str:
        """Process id declared by a source file. Raises ValueError if it cannot be loaded."""

    # -- logique commune ----------------------------------------------------------------
    def folder(self, kind: str) -> Path:
        return self._dir / MUTABLE_TYPES[kind]

    def invalidate(self) -> None:
        """Force a reload on the next access (ignores REGISTRY_CHECK_INTERVAL)."""
        with self._lock:
            self._fingerprint = None

    def _compute_fingerprint(self) -> str:
        h = hashlib.sha1()
        if self._dir.exists():
            for p in sorted(self._dir.rglob("*")):
                if p.is_file():
                    st = p.stat()
                    h.update(f"{p.relative_to(self._dir)}|{st.st_mtime_ns}|{st.st_size}".encode())
        return h.hexdigest()[:12]

    def _refresh(self) -> None:
        now = time.monotonic()
        if self._fingerprint is not None and now - self._last_check < self._interval:
            return
        fp = self._compute_fingerprint()
        self._last_check = now
        if fp == self._fingerprint:
            return
        with self._lock:
            if fp == self._fingerprint:
                return
            self._cache = self._load_all()
            self._fingerprint = fp

    def version(self) -> str:
        self._refresh()
        return self._fingerprint or ""

    def list(self) -> list[ProcessDescription]:
        self._refresh()
        return sorted(self._cache.values(), key=lambda p: p.id)

    def get(self, process_id: str) -> ProcessDescription | None:
        self._refresh()
        return self._cache.get(process_id)
