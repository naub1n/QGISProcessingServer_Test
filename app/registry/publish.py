"""Deploy / replace / undeploy of models and scripts (files under ALGORITHMS_DIR).

No web framework here: the API layer translates `PublishError` into Problem Details.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
from enum import Enum
from pathlib import Path

from .base import MUTABLE_TYPES, CachedRegistry, ProcessDescription
from .guard import authentication_access

log = logging.getLogger(__name__)

MAX_CONTENT_BYTES = 1024 * 1024
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,99}")  # also the file name: no path characters
_lock = threading.Lock()


class Reason(Enum):
    INVALID = "invalid"
    IMMUTABLE = "immutable"
    DUPLICATE = "duplicate"
    NOT_FOUND = "not-found"
    STORAGE = "storage"


class PublishError(Exception):
    def __init__(self, reason: Reason, detail: str):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def _split_id(process_id: str, enabled: list[str]) -> tuple[str, str]:
    kind, sep, name = process_id.partition(":")
    if not sep or kind not in MUTABLE_TYPES:
        raise PublishError(
            Reason.IMMUTABLE, "Seuls les identifiants `model:<nom>` et `script:<nom>` sont publiables"
        )
    if not _NAME.fullmatch(name):
        raise PublishError(
            Reason.INVALID, "Nom invalide : lettres sans accent, chiffres, `_` et `-` (100 caractères max)"
        )
    if kind not in enabled:
        raise PublishError(Reason.INVALID, f"Le type `{kind}` n'est pas activé (ENABLED_PROVIDERS)")
    return kind, name


def _find_sources(registry: CachedRegistry, kind: str, process_id: str) -> list[Path]:
    """Files declaring `process_id` (the file name does not have to match the declared name)."""
    found = []
    folder = registry.folder(kind)
    for path in sorted(folder.rglob(f"*{registry.extension(kind)}")) if folder.exists() else []:
        try:
            if registry.inspect(kind, path) == process_id:
                found.append(path)
        except ValueError as exc:
            log.warning("Fichier ignoré %s: %s", path, exc)
    return found


def _write_atomic(target: Path, data: bytes) -> None:
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)


def _check_content(registry: CachedRegistry, kind: str, name: str, process_id: str, data: bytes) -> None:
    """Load the content outside the published folders and compare the declared id."""
    with tempfile.TemporaryDirectory() as staging:
        path = Path(staging) / f"{name}{registry.extension(kind)}"
        path.write_bytes(data)
        try:
            declared = registry.inspect(kind, path)
        except ValueError as exc:
            raise PublishError(Reason.INVALID, f"Contenu invalide : {exc}") from exc
    if declared != process_id:
        raise PublishError(
            Reason.INVALID, f"Le fichier déclare `{declared}`, différent de l'identifiant `{process_id}`"
        )


def publish(
    registry: CachedRegistry, enabled: list[str], process_id: str, content: str, *, replace: bool
) -> ProcessDescription:
    kind, name = _split_id(process_id, enabled)
    data = content.encode("utf-8")
    if not data or len(data) > MAX_CONTENT_BYTES:
        raise PublishError(Reason.INVALID, f"Contenu vide ou supérieur à {MAX_CONTENT_BYTES} octets")

    # Before anything loads (that is, executes) the content.
    forbidden = authentication_access(kind, data)
    if forbidden:
        raise PublishError(
            Reason.INVALID,
            f"Publication refusée : accès à la base d'authentification de QGIS (`{forbidden}`)",
        )

    with _lock:
        existing = registry.get(process_id)
        sources = _find_sources(registry, kind, process_id)
        if replace:
            if not sources:
                if existing is None:
                    raise PublishError(Reason.NOT_FOUND, f"Processus inconnu: {process_id}")
                raise PublishError(Reason.IMMUTABLE, f"{process_id} n'est pas géré dans ALGORITHMS_DIR")
        elif existing is not None or sources:
            raise PublishError(Reason.DUPLICATE, f"{process_id} existe déjà (utiliser PUT)")

        _check_content(registry, kind, name, process_id, data)

        target = sources[0] if replace else registry.folder(kind) / f"{name}{registry.extension(kind)}"
        if not replace and target.exists():
            raise PublishError(Reason.DUPLICATE, f"Le fichier {target.name} existe déjà")

        backup = {p: p.read_bytes() for p in sources}
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(target, data)
            for other in sources[1:]:
                other.unlink()
        except OSError as exc:
            raise PublishError(Reason.STORAGE, f"Écriture impossible : {exc}") from exc

        registry.invalidate()
        desc = registry.get(process_id)
        if desc is None:  # accepted by the loader but not published by the provider: roll back
            if target not in backup:
                target.unlink(missing_ok=True)
            for path, old in backup.items():
                _write_atomic(path, old)
            registry.invalidate()
            raise PublishError(Reason.INVALID, f"QGIS ne publie pas {process_id} (voir les logs)")
        log.info("Processus %s : %s (%s)", "remplacé" if replace else "déployé", process_id, target)
        return desc


def unpublish(registry: CachedRegistry, enabled: list[str], process_id: str) -> None:
    kind, _ = _split_id(process_id, enabled)
    with _lock:
        sources = _find_sources(registry, kind, process_id)
        if not sources:
            if registry.get(process_id) is None:
                raise PublishError(Reason.NOT_FOUND, f"Processus inconnu: {process_id}")
            raise PublishError(Reason.IMMUTABLE, f"{process_id} n'est pas géré dans ALGORITHMS_DIR")
        try:
            for path in sources:
                path.unlink()
        except OSError as exc:
            raise PublishError(Reason.STORAGE, f"Suppression impossible : {exc}") from exc
        registry.invalidate()
        log.info("Processus retiré : %s", process_id)
