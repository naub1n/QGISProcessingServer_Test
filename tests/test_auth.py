from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import ADMIN, ADMIN_VIA_ROLES, ALICE, BOB, make_settings
from tests.test_api import O, run, wait_final


def test_protected_routes_require_identity(anon):
    assert anon.post(f"{O}/processes/native:echo/execution", json={"inputs": {"text": "x"}}).status_code == 401
    assert anon.get(f"{O}/jobs").status_code == 401
    assert anon.get(f"{O}/jobs/abc").status_code == 401
    assert anon.get("/schedules").status_code == 401
    r = anon.post("/schedules", json={})
    assert r.status_code == 401 and r.headers["content-type"].startswith("application/problem+json")


def test_public_routes_need_no_identity(anon):
    for path in (O, f"{O}/conformance", f"{O}/api", f"{O}/processes", f"{O}/processes/native:echo",
                 "/schedules/api", "/docs", "/health"):
        assert anon.get(path).status_code == 200, path


def test_users_only_see_their_own_jobs(client):
    job_id = run(client, {"text": "secret"})  # alice
    wait_final(client, job_id)
    bob = {"headers": BOB}
    assert client.get(f"{O}/jobs", **bob).json()["jobs"] == []
    for suffix in ("", "/results", "/files/x"):
        assert client.get(f"{O}/jobs/{job_id}{suffix}", **bob).status_code == 404
    assert client.delete(f"{O}/jobs/{job_id}", **bob).status_code == 404
    # alice, elle, voit toujours son job
    assert [j["jobID"] for j in client.get(f"{O}/jobs").json()["jobs"]] == [job_id]


def test_owner_filter_is_ignored_for_non_admin(client):
    run(client, {"text": "x"})
    assert client.get(f"{O}/jobs?owner=bob").json()["jobs"][0]["owner"] == "alice"


def test_admin_lists_everything_and_filters_by_owner(client):
    a = run(client, {"text": "a"})
    b = run(client, {"text": "b"}, headers=BOB)
    admin = {"headers": ADMIN}
    ids = {j["jobID"] for j in client.get(f"{O}/jobs", **admin).json()["jobs"]}
    assert {a, b} <= ids
    only_bob = client.get(f"{O}/jobs?owner=bob", **admin).json()["jobs"]
    assert [j["jobID"] for j in only_bob] == [b]
    assert client.get(f"{O}/jobs/{a}", **admin).status_code == 200  # consulte les jobs d'autrui
    assert client.delete(f"{O}/jobs/{a}", **admin).status_code == 200  # et les annule/supprime


def test_admin_via_roles_header_and_case_sensitivity(client):
    run(client, {"text": "x"})
    assert len(client.get(f"{O}/jobs", headers=ADMIN_VIA_ROLES).json()["jobs"]) == 1  # X-User-Roles
    wrong_case = {"X-Forwarded-User": "eve", "X-User-Groups": "Admin"}  # "Admin" != "admin"
    assert client.get(f"{O}/jobs", headers=wrong_case).json()["jobs"] == []


def test_auth_disabled_gives_anonymous_admin(tmp_path, algos):
    settings = make_settings(tmp_path, algos, auth_enabled=False)
    with TestClient(create_app(settings)) as c:
        assert c.get(f"{O}/jobs").status_code == 200
        job_id = run(c, {"text": "x"})
        assert c.get(f"{O}/jobs/{job_id}").json()["owner"] == "anonymous"
        # un en-tête présent reste pris en compte
        assert c.get(f"{O}/jobs", headers=ALICE).json()["jobs"] == []


def test_files_of_other_users_are_hidden(client):
    job_id = run(client, {"text": "x"})
    wait_final(client, job_id)
    assert client.get(f"{O}/jobs/{job_id}/files/anything", headers=BOB).status_code == 404
