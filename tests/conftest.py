from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app

ECHO = {
    "id": "native:echo",
    "title": "Echo",
    "description": "Stub",
    "inputs": {
        "text": {"title": "Texte", "minOccurs": 1, "maxOccurs": 1, "schema": {"type": "string"}},
        "delay": {"title": "Délai", "minOccurs": 0, "maxOccurs": 1, "schema": {"type": "number"}},
        "fail": {"title": "Échec", "minOccurs": 0, "maxOccurs": 1, "schema": {"type": "boolean"}},
    },
    "outputs": {"echo": {"title": "Écho", "schema": {"type": "object"}}},
}

ALICE = {"X-Forwarded-User": "alice", "X-User-Groups": "sig"}
BOB = {"X-Forwarded-User": "bob", "X-User-Groups": "sig"}
ADMIN = {"X-Forwarded-User": "root", "X-User-Groups": "sig,admin"}
ADMIN_VIA_ROLES = {"X-Forwarded-User": "chef", "X-User-Roles": "admin"}


def write_stub(directory: Path, desc: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    name = desc["id"].replace(":", "-") + ".stub.json"
    (directory / name).write_text(json.dumps(desc), encoding="utf-8")


def make_settings(tmp_path: Path, algos: Path, **overrides) -> Settings:
    base = {
        "algorithms_dir": algos,
        "results_dir": tmp_path / "results",
        "state_dir": tmp_path / "state",
        "backend": "stub",
        "registry_check_interval": 0,
        "public_base_url": "",
        "admin_groups": ["admin"],
        "auth_enabled": True,
        "publish_admin_only": False,
        "scheduler_enabled": True,
        "scheduler_tick_seconds": 0.2,
        "schedule_min_interval_seconds": 1,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def algos(tmp_path: Path) -> Path:
    d = tmp_path / "algorithms"
    write_stub(d, ECHO)
    return d


@pytest.fixture
def client(tmp_path: Path, algos: Path):
    """Client authentifié en tant qu'alice (en-têtes par défaut)."""
    with TestClient(create_app(make_settings(tmp_path, algos)), headers=ALICE) as c:
        yield c


@pytest.fixture
def anon(tmp_path: Path, algos: Path):
    """Client sans en-têtes d'identité."""
    with TestClient(create_app(make_settings(tmp_path, algos))) as c:
        yield c
