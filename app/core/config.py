"""Configuration par variables d'environnement (voir CLAUDE.md, section Configuration)."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path


def _env_list(name: str, default: str) -> list[str]:
    return [v.strip() for v in os.getenv(name, default).split(",") if v.strip()]


@dataclass
class Settings:
    # Dossier scanné pour les modèles (.model3) et scripts (.py) ; rechargé à chaud.
    algorithms_dir: Path = field(default_factory=lambda: Path(os.getenv("ALGORITHMS_DIR", "./algorithms")))
    # Providers Processing publiés (identifiants QGIS d'origine).
    enabled_providers: list[str] = field(
        default_factory=lambda: _env_list("ENABLED_PROVIDERS", "native,gdal,model,script")
    )
    results_dir: Path = field(default_factory=lambda: Path(os.getenv("RESULTS_DIR", "./results")))
    state_dir: Path = field(default_factory=lambda: Path(os.getenv("STATE_DIR", "./state")))
    # Dossiers du serveur où un client peut faire écrire une sortie (vide = aucun).
    output_dirs: list[str] = field(default_factory=lambda: _env_list("OUTPUT_DIRS", ""))
    # "qgis" (production) ou "stub" (dev/tests sans QGIS).
    backend: str = field(default_factory=lambda: os.getenv("BACKEND", "qgis"))
    # Interpréteur qui exécute les jobs (doit pouvoir importer PyQGIS). Défaut : celui de l'API.
    qgis_python_bin: str = field(default_factory=lambda: os.getenv("QGIS_PYTHON_BIN") or sys.executable)
    job_timeout_seconds: int = field(default_factory=lambda: int(os.getenv("JOB_TIMEOUT_SECONDS", "3600")))
    max_concurrent_jobs: int = field(default_factory=lambda: int(os.getenv("MAX_CONCURRENT_JOBS", "2")))
    # Intervalle mini (s) entre deux contrôles de l'empreinte du dossier algorithms/ (0 = à chaque requête).
    registry_check_interval: float = field(
        default_factory=lambda: float(os.getenv("REGISTRY_CHECK_INTERVAL", "0"))
    )
    # URL publique (derrière un proxy). Vide = déduite de la requête.
    public_base_url: str = field(default_factory=lambda: os.getenv("PUBLIC_BASE_URL", "").rstrip("/"))

    # Groupes/rôles donnant le rôle admin (sensible à la casse).
    admin_groups: list[str] = field(default_factory=lambda: _env_list("ADMIN_GROUPS", ""))
    # false = dev/tests : sans en-tête X-Forwarded-User, l'utilisateur est « anonymous » (admin).
    auth_enabled: bool = field(
        default_factory=lambda: os.getenv("AUTH_ENABLED", "true").lower() not in {"0", "false", "no"}
    )
    # true = seuls les admins publient ; false = tout utilisateur authentifié.
    publish_admin_only: bool = field(
        default_factory=lambda: os.getenv("PUBLISH_ADMIN_ONLY", "false").lower() not in {"0", "false", "no"}
    )
    scheduler_enabled: bool = field(
        default_factory=lambda: os.getenv("SCHEDULER_ENABLED", "true").lower() not in {"0", "false", "no"}
    )
    scheduler_tick_seconds: float = field(
        default_factory=lambda: float(os.getenv("SCHEDULER_TICK_SECONDS", "15"))
    )
    schedule_min_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("SCHEDULE_MIN_INTERVAL_SECONDS", "60"))
    )

    @property
    def logs_dir(self) -> Path:
        return self.state_dir / "logs"

    @property
    def db_path(self) -> Path:
        return self.state_dir / "jobs.sqlite3"
