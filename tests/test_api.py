from __future__ import annotations

import time

from openapi_spec_validator import validate

from tests.conftest import ECHO, write_stub

PREFER = {"Prefer": "respond-async"}
O = "/oapi"


def wait_final(client, job_id: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"{O}/jobs/{job_id}").json()
        if job["status"] in {"successful", "failed", "dismissed"}:
            return job
        time.sleep(0.05)
    raise AssertionError("job non terminé")


def run(client, inputs: dict, **kw) -> str:
    r = client.post(f"{O}/processes/native:echo/execution", json={"inputs": inputs}, **kw)
    assert r.status_code == 201, r.text
    return r.json()["jobID"]


# --- Préfixe /oapi --------------------------------------------------------------------
def test_legacy_paths_are_gone(client):
    for path in ("/processes", "/jobs", "/conformance", "/api"):
        assert client.get(path).status_code == 404


def test_root_redirects_to_oapi_and_health(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/oapi"
    assert client.get("/health").json() == {"status": "ok"}


def test_oapi_with_and_without_trailing_slash(client):
    assert client.get("/oapi").status_code == 200
    assert client.get("/oapi/").status_code == 200


def test_all_links_start_with_oapi(client):
    links = client.get(O).json()["links"]
    for link in links:
        assert "/oapi" in link["href"] or link["href"].endswith("/docs")
    job_id = run(client, {"text": "x"})
    st = client.get(f"{O}/jobs/{job_id}").json()
    assert all("/oapi/jobs/" in link["href"] for link in st["links"])
    p = client.get(f"{O}/processes").json()
    assert all("/oapi/processes/" in link["href"] for pr in p["processes"] for link in pr["links"])


# --- Capabilities ---------------------------------------------------------------------
def test_landing_links(client):
    rels = {link["rel"] for link in client.get(O).json()["links"]}
    assert {"self", "service-desc", "service-doc"} <= rels
    assert "http://www.opengis.net/def/rel/ogc/1.0/conformance" in rels
    assert "http://www.opengis.net/def/rel/ogc/1.0/processes" in rels


def test_conformance(client):
    conforms = client.get(f"{O}/conformance").json()["conformsTo"]
    assert any(c.endswith("/ogcapi-processes-1/1.0/conf/core") for c in conforms)


def test_openapi_is_valid_oas30_and_ogc_only(client):
    resp = client.get(f"{O}/api")
    assert resp.headers["content-type"].startswith("application/vnd.oai.openapi+json")
    spec = resp.json()
    assert spec["openapi"].startswith("3.0")
    validate(spec)
    assert all(p.startswith("/oapi") for p in spec["paths"])  # aucune route /schedules
    for expected in ("/oapi/jobs", "/oapi/jobs/{job_id}", "/oapi/processes", "/oapi/conformance",
                     "/oapi/processes/native:echo/execution"):
        assert expected in spec["paths"], expected
    assert "/oapi/api" not in spec["paths"] and "/docs" not in spec["paths"]


# --- Processus ------------------------------------------------------------------------
def test_process_list_and_description(client):
    ids = [p["id"] for p in client.get(f"{O}/processes").json()["processes"]]
    assert ids == ["native:echo"]
    desc = client.get(f"{O}/processes/native:echo").json()
    assert "text" in desc["inputs"] and "echo" in desc["outputs"]
    assert desc["jobControlOptions"] == ["async-execute"]


def test_colon_encoded_and_plain_are_equivalent(client):
    a = client.get(f"{O}/processes/native:echo")
    b = client.get(f"{O}/processes/native%3Aecho")
    assert a.status_code == b.status_code == 200
    assert a.json()["id"] == b.json()["id"] == "native:echo"


def test_unknown_process_is_problem_json(client):
    r = client.get(f"{O}/processes/native:nope")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["type"].endswith("no-such-process")


def test_hot_reload_updates_catalog_and_openapi(client, algos):
    assert "/oapi/processes/gdal:hello/execution" not in client.get(f"{O}/api").json()["paths"]
    write_stub(algos, {**ECHO, "id": "gdal:hello", "title": "Hello"})
    ids = [p["id"] for p in client.get(f"{O}/processes").json()["processes"]]
    assert "gdal:hello" in ids
    spec = client.get(f"{O}/api").json()
    assert "/oapi/processes/gdal:hello/execution" in spec["paths"]
    validate(spec)
    (algos / "gdal-hello.stub.json").unlink()
    assert "gdal:hello" not in [p["id"] for p in client.get(f"{O}/processes").json()["processes"]]


# --- Exécution ------------------------------------------------------------------------
def test_execution_is_always_async(client):
    r = client.post(f"{O}/processes/native:echo/execution", json={"inputs": {"text": "salut"}})
    assert r.status_code == 201
    job_id = r.json()["jobID"]
    assert r.headers["Location"].endswith(f"/oapi/jobs/{job_id}")
    assert "Preference-Applied" not in r.headers
    assert r.json()["owner"] == "alice"
    assert wait_final(client, job_id)["status"] == "successful"
    assert client.get(f"{O}/jobs/{job_id}/results").json()["echo"]["text"] == "salut"


def test_async_lifecycle_with_prefer(client):
    r = client.post(
        f"{O}/processes/native:echo/execution", json={"inputs": {"text": "x", "delay": 0.1}}, headers=PREFER
    )
    assert r.status_code == 201
    assert r.headers["Preference-Applied"] == "respond-async"
    job_id = r.json()["jobID"]
    assert wait_final(client, job_id)["status"] == "successful"
    assert job_id in [j["jobID"] for j in client.get(f"{O}/jobs").json()["jobs"]]


def test_results_not_ready(client):
    job_id = run(client, {"text": "x", "delay": 2})
    r = client.get(f"{O}/jobs/{job_id}/results")
    assert r.status_code == 404 and r.json()["type"].endswith("result-not-ready")
    client.delete(f"{O}/jobs/{job_id}")


def test_dismiss_running_job(client):
    job_id = run(client, {"text": "x", "delay": 5})
    r = client.delete(f"{O}/jobs/{job_id}")
    assert r.status_code == 200 and r.json()["status"] == "dismissed"
    assert client.get(f"{O}/jobs/{job_id}").json()["status"] == "dismissed"


def test_failed_job(client):
    job_id = run(client, {"text": "x", "fail": True})
    assert wait_final(client, job_id)["status"] == "failed"
    assert client.get(f"{O}/jobs/{job_id}/results").status_code == 500


def test_invalid_inputs(client):
    url = f"{O}/processes/native:echo/execution"
    assert client.post(url, json={"inputs": {}}).status_code == 400  # requis manquant
    assert client.post(url, json={"inputs": {"text": "a", "zzz": 1}}).status_code == 400
    assert client.post(url, json={"inputs": {"text": 123}}).status_code == 400  # mauvais type


def test_ogc_value_and_href_input_forms(client):
    def results(text) -> dict:
        job_id = run(client, {"text": text})
        assert wait_final(client, job_id)["status"] == "successful"
        return client.get(f"{O}/jobs/{job_id}/results").json()

    assert results({"value": "v"})["echo"]["text"] == "v"
    assert results({"href": "/d/a.gpkg"})["echo"]["text"] == "/d/a.gpkg"


def test_unknown_job(client):
    r = client.get(f"{O}/jobs/does-not-exist")
    assert r.status_code == 404 and r.json()["type"].endswith("no-such-job")
