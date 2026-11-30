"""Backend de développement/tests sans QGIS : les processus sont décrits par des fichiers
`*.stub.json` placés dans ALGORITHMS_DIR (rechargés à chaud comme les vrais modèles)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .base import CachedRegistry, ProcessDescription

log = logging.getLogger(__name__)


class StubRegistry(CachedRegistry):
    def extension(self, kind: str) -> str:
        return ".stub.json"

    def inspect(self, kind: str, path: Path) -> str:
        try:
            process_id = json.loads(path.read_text(encoding="utf-8"))["id"]
        except (OSError, KeyError, TypeError) as exc:
            raise ValueError(f"description illisible ({exc})") from exc
        return str(process_id)

    def _load_all(self) -> dict[str, ProcessDescription]:
        found: dict[str, ProcessDescription] = {}
        for path in sorted(self._dir.rglob("*.stub.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                desc = ProcessDescription(
                    id=data["id"],
                    title=data.get("title", data["id"]),
                    description=data.get("description", ""),
                    keywords=data.get("keywords", []),
                    version=data.get("version", "1.0.0"),
                    inputs=data.get("inputs", {}),
                    outputs=data.get("outputs", {}),
                )
                found[desc.id] = desc
            except (OSError, ValueError, KeyError) as exc:
                log.warning("Stub invalide %s: %s", path, exc)
        return found
