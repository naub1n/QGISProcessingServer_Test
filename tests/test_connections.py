from __future__ import annotations

import logging
import subprocess

import pytest

from app.worker import connections
from app.worker.connections import clean_url, describe_database

from .conftest import make_settings


@pytest.mark.parametrize(
    "uri",
    [
        "dbname='ref' host=db port=5432 user='bob' password='s3cret'",
        "dbname='ref' password='a host=s3cret' host=db",
        "dbname='ref' password='it\\'s s3cret' host=db",
        "dbname='postgresql://bob:s3cret@db/ref' host=db",
        "host=db token=s3cret",
        "driver=x;password=s3cret;",
    ],
)
def test_database_description_never_shows_secrets(uri):
    assert "s3cret" not in describe_database(uri)


def test_database_description():
    assert describe_database("service='ma_base' authcfg=abc1234") == "service=ma_base authcfg=abc1234"
    assert describe_database("/data/ref.gpkg") == "/data/ref.gpkg"


def test_clean_url():
    url = "https://u:s3cret@wms.example:8443/ows?token=s3cret#x"
    assert clean_url(url) == "https://wms.example:8443/ows"


def test_startup_log_only_in_debug(tmp_path, algos, monkeypatch, caplog):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        out = b"bruit de QGIS\nQPS-CONNECTION\tConnexions :\nQPS-CONNECTION\t  postgres\n"
        return subprocess.CompletedProcess(args, 0, out, b"")

    monkeypatch.setattr(connections.subprocess, "run", fake_run)
    settings = make_settings(tmp_path, algos, backend="qgis")
    with caplog.at_level(logging.INFO, logger=connections.__name__):
        connections.log_at_startup(settings)
    assert not calls
    with caplog.at_level(logging.DEBUG, logger=connections.__name__):
        connections.log_at_startup(settings)
    assert caplog.messages == ["Connexions :\n  postgres"]


def test_startup_log_never_fails(tmp_path, algos, caplog):
    settings = make_settings(tmp_path, algos, backend="qgis", qgis_python_bin="absent-python")
    with caplog.at_level(logging.DEBUG, logger=connections.__name__):
        connections.log_at_startup(settings)
    assert "non lues" in caplog.text
