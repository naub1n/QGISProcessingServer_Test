"""QGIS authentication configurations declared by the container (`QGIS_AUTH_CONFIGS`).

At startup, the API stores them in the profile's `qgis-auth.db`, where jobs read them through
their `authcfg` id. Only the `Basic` method is supported. The database is written by a separate
process (`python -m app.worker.auth_configs`, JSON on stdin) using the same profile as the jobs.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Any

from app.core.config import Settings

from .logs import redact

log = logging.getLogger(__name__)

CONFIGS_VAR = "QGIS_AUTH_CONFIGS"
PASSWORD_FILE_VAR = "QGIS_AUTH_PASSWORD_FILE"  # read by QGIS itself
_FIELDS = {"id", "type", "name", "username", "password", "realm", "uri"}
_ID = re.compile(r"[A-Za-z0-9]{7}")  # QGIS authcfg ids


def parse(text: str) -> list[dict[str, str]]:
    """Validates the variable. Error messages never contain values (they may be secrets)."""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{CONFIGS_VAR} : JSON illisible") from exc
    if not isinstance(data, list):
        raise ValueError(f"{CONFIGS_VAR} : une liste JSON est attendue")  # noqa: TRY004
    configs: list[dict[str, str]] = []
    for number, item in enumerate(data, 1):
        where = f"{CONFIGS_VAR}, entrée {number}"
        if not isinstance(item, dict) or not all(isinstance(v, str) for v in item.values()):
            raise ValueError(f"{where} : un objet dont les valeurs sont des chaînes est attendu")
        if set(item) - _FIELDS:
            raise ValueError(f"{where} : champ inconnu (champs acceptés : {sorted(_FIELDS)})")
        if not _ID.fullmatch(item.get("id", "")):
            raise ValueError(f"{where} : `id` doit comporter 7 lettres ou chiffres")
        if item.get("type", "basic").lower() != "basic":
            raise ValueError(f"{where} : seul le type `basic` est pris en charge")
        if not item.get("username"):
            raise ValueError(f"{where} : `username` est requis")
        if any(c["id"] == item["id"] for c in configs):
            raise ValueError(f"{where} : `id` en double")
        configs.append(
            {
                "id": item["id"],
                "name": item.get("name") or item["id"],
                "username": item["username"],
                "password": item.get("password", ""),
                "realm": item.get("realm", ""),
                "uri": item.get("uri", ""),
            }
        )
    return configs


def _master_password_file(state_dir: Path, needed: bool) -> None:
    """Without a file given by the user, a random master password is kept in STATE_DIR."""
    if os.environ.get(PASSWORD_FILE_VAR):
        return
    path = (state_dir / "qgis-auth.pwd").resolve()
    if not path.is_file():
        if not needed:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(secrets.token_urlsafe(32))
    os.environ[PASSWORD_FILE_VAR] = str(path)  # inherited by the job processes


def setup(settings: Settings) -> None:
    """Called once at startup. A wrong configuration stops the server."""
    # Removed from the environment so that job processes do not inherit the passwords.
    text = os.environ.pop(CONFIGS_VAR, "").strip()
    configs = parse(text) if text else []
    _master_password_file(settings.state_dir, needed=bool(configs))
    if not configs or settings.backend != "qgis":
        return
    root = str(Path(__file__).resolve().parents[2])
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": os.pathsep.join(p for p in (root, os.environ.get("PYTHONPATH")) if p),
    }
    done = subprocess.run(
        [settings.qgis_python_bin, "-m", "app.worker.auth_configs"],
        input=json.dumps(configs).encode(),
        capture_output=True,
        env=env,
        timeout=120,
        check=False,  # the return code is reported below
    )
    if done.returncode != 0:
        detail = redact(done.stderr.decode("utf-8", errors="replace")[-2000:])
        raise RuntimeError(f"Enregistrement des configurations d'authentification impossible : {detail}")
    log.info("Configurations d'authentification enregistrées : %s", ", ".join(c["id"] for c in configs))


def store(configs: list[dict[str, str]], manager: Any, config_class: Any) -> None:
    """Adds or updates each configuration; the others are left untouched."""
    existing = set(manager.configIds())
    for item in configs:
        config = config_class()
        config.setId(item["id"])
        config.setName(item["name"])
        config.setMethod("Basic")
        config.setUri(item["uri"])
        for key in ("username", "password", "realm"):
            config.setConfig(key, item[key])
        if item["id"] in existing:
            done = manager.updateAuthenticationConfig(config)
        else:
            done = manager.storeAuthenticationConfig(config)
        if not (done[0] if isinstance(done, tuple) else done):
            raise RuntimeError(f"configuration {item['id']} refusée par QGIS")


def main() -> int:
    configs = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    from app.worker.runner import create_application, unlock_authentication

    app = create_application()
    from qgis.core import QgsApplication, QgsAuthMethodConfig

    try:
        unlock_authentication()
        store(configs, QgsApplication.authManager(), QgsAuthMethodConfig)
        code = 0
    except Exception as exc:  # noqa: BLE001 - reported to the parent process
        sys.stderr.write(f"{exc}\n")
        code = 1
    app.exitQgis()
    return code


if __name__ == "__main__":
    exit_code = main()
    sys.stderr.flush()
    os._exit(exit_code)
