from __future__ import annotations

import time

import pytest

from app.worker.logs import redact

from .conftest import BOB


def wait(client, url):
    for _ in range(100):
        job = client.get(url).json()
        if job["status"] not in {"accepted", "running"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job non terminé")


def run(client, **body):
    response = client.post("/oapi/processes/native:echo/execution", json=body)
    assert response.status_code == 201, response.text
    return response.headers["location"].split("testserver")[1]


def test_logs_of_failed_job_are_private_and_masked(client):
    url = run(client, inputs={"text": "password='s3cret' host=db", "fail": True})
    job = wait(client, url)
    assert job["status"] == "failed"
    assert any(link["href"].endswith("/logs") for link in job["links"])
    logs = client.get(f"{url}/logs")
    assert logs.status_code == 200 and logs.headers["content-type"].startswith("text/plain")
    assert "host=db" in logs.text and "s3cret" not in logs.text
    assert client.get(f"{url}/logs", headers=BOB).status_code == 404
    client.delete(url)
    assert client.get(f"{url}/logs").status_code == 404


def test_debug_flag(client):
    url = run(client, inputs={"text": "a"}, debug=True)
    assert wait(client, url)["debug"] is True
    assert "mode debug" in client.get(f"{url}/logs").text
    body = {"inputs": {"text": "a"}, "debug": "yes"}
    assert client.post("/oapi/processes/native:echo/execution", json=body).status_code == 400


def test_debug_is_kept_by_schedules(client):
    body = {
        "processId": "native:echo",
        "inputs": {"text": "a"},
        "schedule": {"everySeconds": 1},
        "debug": True,
    }
    created = client.post("/schedules", json=body)
    assert created.status_code == 201 and created.json()["debug"] is True
    jobs = []
    for _ in range(100):
        jobs = client.get("/oapi/jobs").json()["jobs"]
        if jobs:
            break
        time.sleep(0.1)
    assert jobs and jobs[0]["debug"] is True
    client.delete(f"/schedules/{created.json()['scheduleId']}")


@pytest.mark.parametrize(
    "line",
    [
        "PG:\\'host=a password=s3cret dbname=b\\'",
        "dbname='x' password='s3cret with space' port=5432",
        'Paramètres : {"password": "s3cret"}',
        "postgresql://user:s3cret@host/db",
        "Authorization: Bearer s3cret",
        'password=\\"s3cret\\" host=a',
    ],
)
def test_redact(line):
    assert "s3cret" not in redact(line)
