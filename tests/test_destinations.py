from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.registry.mapping import destination_to_input

from .conftest import ALICE, ECHO, make_settings, write_stub

EXECUTE = "/oapi/processes/native:save/execution"


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "output"
    folder.mkdir()
    return folder


@pytest.fixture
def server(tmp_path, algos, out):
    desc = {
        **ECHO,
        "id": "native:save",
        "inputs": {**ECHO["inputs"], "OUTPUT": destination_to_input("fileDestination", name="OUTPUT", title="S")},
        "outputs": {"OUTPUT": {"title": "S", "schema": {"x-qgis": {"defaultExtension": "qgs"}}}},
    }
    write_stub(algos, desc)

    def client(**settings):
        settings.setdefault("output_dirs", [str(out)])
        return TestClient(create_app(make_settings(tmp_path, algos, **settings)), headers=ALICE)

    return client


def finished(client, response):
    assert response.status_code == 201, response.text
    url = response.headers["location"].split("testserver")[1]
    for _ in range(100):
        job = client.get(url).json()
        if job["status"] not in {"accepted", "running"}:
            return client.get(f"{url}/results").json()
        time.sleep(0.05)
    raise AssertionError("job non terminé")


def post(client, value):
    return client.post(EXECUTE, json={"inputs": {"text": "a", "OUTPUT": value}})


def test_chosen_destination_is_respected(server, out):
    with server() as client:
        results = finished(client, post(client, str(out / "projet.qgs")))
        assert results["echo"]["OUTPUT"] == str((out / "projet.qgs").resolve())


@pytest.mark.parametrize("value", ["TEMPORARY_OUTPUT", "", None])
def test_unset_destination_goes_to_the_job_folder(server, tmp_path, value):
    with server() as client:
        written = finished(client, post(client, value))["echo"]["OUTPUT"]
        assert written.startswith(str(tmp_path / "results")) and written.endswith("OUTPUT.qgs")


@pytest.mark.parametrize(
    "value",
    ["relatif.qgs", "{out}/../ailleurs.qgs", "{root}/ailleurs.qgs", "{out}/absent/p.qgs", "{out}/a.gpkg|layername=b", 3],
)
def test_other_destinations_are_refused(server, tmp_path, out, value):
    if isinstance(value, str):
        value = value.format(out=out, root=tmp_path)
    with server() as client:
        response = post(client, value)
        assert response.status_code == 400 and "OUTPUT" in response.json()["detail"]
        schedule = {"processId": "native:save", "inputs": {"text": "a", "OUTPUT": value},
                    "schedule": {"cron": "0 6 * * 1"}}
        assert client.post("/schedules", json=schedule).status_code == 400


def test_nothing_is_allowed_by_default(server, out):
    with server(output_dirs=[]) as client:
        response = post(client, str(out / "p.qgs"))
        assert response.status_code == 400 and "OUTPUT_DIRS" in response.json()["detail"]


@pytest.mark.parametrize("folder", ["results", "state", "algorithms"])
def test_service_folders_stay_closed(server, tmp_path, folder):
    with server(output_dirs=[str(tmp_path)]) as client:
        (tmp_path / folder).mkdir(exist_ok=True)
        assert post(client, str(tmp_path / folder / "p.qgs")).status_code == 400
