from __future__ import annotations

import json
import os

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.worker import auth_configs

from .conftest import make_settings

VALID = [{"id": "pgbase1", "username": "u", "password": "s3cret"}]


class Manager:
    def __init__(self, ids=()):
        self.ids, self.calls = list(ids), []

    def configIds(self):
        return self.ids

    def storeAuthenticationConfig(self, config):
        self.calls.append(("store", config.values))
        return True, config

    def updateAuthenticationConfig(self, config):
        self.calls.append(("update", config.values))
        return True


class Config:
    def __init__(self):
        self.values = {}

    def __getattr__(self, name):
        return lambda value: self.values.__setitem__(name, value)

    def setConfig(self, key, value):
        self.values[key] = value


def test_parse_defaults():
    (config,) = auth_configs.parse(json.dumps(VALID))
    assert config["name"] == "pgbase1" and config["realm"] == "" and config["uri"] == ""


@pytest.mark.parametrize(
    "value",
    [
        "pas du json s3cret",
        {"id": "pgbase1"},
        [{"id": "court", "username": "u", "password": "s3cret"}],
        [{"id": "pgbase1", "password": "s3cret"}],
        [{"id": "pgbase1", "username": "u", "type": "oauth2", "password": "s3cret"}],
        [{"id": "pgbase1", "username": "u", "pasword": "s3cret"}],
        [VALID[0], VALID[0]],
    ],
)
def test_parse_rejects_without_leaking(value):
    text = value if isinstance(value, str) else json.dumps(value)
    with pytest.raises(ValueError) as error:
        auth_configs.parse(text)
    assert "s3cret" not in str(error.value)


def test_store_adds_then_updates():
    manager = Manager(ids=["exists1"])
    configs = auth_configs.parse(json.dumps([*VALID, {"id": "exists1", "username": "v"}]))
    auth_configs.store(configs, manager, Config)
    assert [kind for kind, _ in manager.calls] == ["store", "update"]
    assert manager.calls[0][1]["setMethod"] == "Basic"
    assert manager.calls[0][1]["password"] == "s3cret"


def test_startup_hides_variable_and_creates_master_password(tmp_path, algos, monkeypatch):
    monkeypatch.setenv(auth_configs.CONFIGS_VAR, json.dumps(VALID))
    monkeypatch.setenv(auth_configs.PASSWORD_FILE_VAR, "")  # restored after the test
    with TestClient(create_app(make_settings(tmp_path, algos))):
        assert auth_configs.CONFIGS_VAR not in os.environ
        path = tmp_path / "state" / "qgis-auth.pwd"
        assert os.environ[auth_configs.PASSWORD_FILE_VAR] == str(path.resolve())
        assert len(path.read_text()) >= 32


def test_invalid_variable_stops_startup(tmp_path, algos, monkeypatch):
    monkeypatch.setenv(auth_configs.CONFIGS_VAR, "[{}]")
    with pytest.raises(ValueError), TestClient(create_app(make_settings(tmp_path, algos))):
        pass
