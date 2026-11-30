from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from openapi_spec_validator import validate

from app.core import clock
from app.scheduler.rules import first_run, next_run, parse_rule
from tests.conftest import ADMIN, BOB

S = "/schedules"
O = "/oapi"


def body(rule: dict, **extra) -> dict:
    return {"processId": "native:echo", "inputs": {"text": "planifié"}, "schedule": rule, **extra}


def jobs_of(client, schedule_id: str, **kw) -> list[dict]:
    jobs = client.get(f"{O}/jobs?limit=100", **kw).json()["jobs"]
    return [j for j in jobs if j.get("scheduleID") == schedule_id]


def wait_for(predicate, timeout: float = 6.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError("condition non atteinte")


# --- Règles (unitaires) ---------------------------------------------------------------
def test_parse_rule_variants_and_errors():
    assert parse_rule({"cron": "0  6 * * 1"}, 60) == {"cron": "0 6 * * 1"}
    assert parse_rule({"everySeconds": 120}, 60) == {"everySeconds": 120}
    assert parse_rule({"at": "2026-12-01T06:00:00Z"}, 60) == {"at": "2026-12-01T06:00:00Z"}
    for bad in ({}, {"cron": "oups"}, {"cron": "* * * *"}, {"everySeconds": 5}, {"everySeconds": True},
                {"at": "demain"}, {"cron": "* * * * *", "everySeconds": 60}, "x"):
        with pytest.raises(ValueError):
            parse_rule(bad, 60)


def test_next_run_computation(monkeypatch):
    monkeypatch.setattr(clock, "_ZONE", timezone.utc)
    t0 = datetime(2026, 11, 25, 10, 30, tzinfo=timezone.utc)
    assert next_run({"cron": "0 12 * * *"}, t0) == datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    assert next_run({"everySeconds": 3600}, t0) == t0 + timedelta(hours=1)
    assert next_run({"at": "2026-12-01T06:00:00Z"}, t0) is None  # une seule exécution
    assert first_run({"at": "2026-12-01T06:00:00Z"}, t0) == datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)


# --- Heure locale ----------------------------------------------------------------------
@pytest.fixture
def paris(monkeypatch):
    monkeypatch.setattr(clock, "_ZONE", ZoneInfo("Europe/Paris"))


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


def test_cron_follows_local_time_across_dst(paris):
    rule = {"cron": "0 6 * * *"}
    assert next_run(rule, utc(2026, 1, 15)) == utc(2026, 1, 15, 5)  # UTC+1
    assert next_run(rule, utc(2026, 7, 15)) == utc(2026, 7, 15, 4)  # UTC+2
    assert next_run(rule, utc(2026, 3, 28, 12)) == utc(2026, 3, 29, 4)  # day of the change


def test_cron_on_skipped_and_repeated_hours(paris):
    rule = {"cron": "30 2 * * *"}
    assert next_run(rule, utc(2026, 3, 28, 12)) == utc(2026, 3, 29, 1, 30)  # 02:30 absent: 03:30
    first = next_run(rule, utc(2026, 10, 24, 12))
    assert first == utc(2026, 10, 25, 0, 30)  # first 02:30 only
    assert next_run(rule, first) == utc(2026, 10, 26, 1, 30)
    after = utc(2026, 10, 25, 1, 45)  # second pass through 02:45
    assert next_run({"cron": "*/15 * * * *"}, after) > after


def test_dates_are_read_and_shown_in_local_time(paris, client):
    assert parse_rule({"at": "2030-07-01T06:00:00"}, 60) == {"at": "2030-07-01T04:00:00Z"}
    s = client.post(S, json=body({"at": "2030-12-01T06:00:00"})).json()
    assert s["schedule"] == {"at": "2030-12-01T06:00:00+01:00"}
    assert s["nextRun"] == "2030-12-01T06:00:00+01:00"
    assert s["created"].endswith(("+01:00", "+02:00"))
    s = client.post(S, json=body({"at": "2030-07-01T04:00:00Z"})).json()
    assert s["nextRun"] == "2030-07-01T06:00:00+02:00"
    r = client.post(f"{O}/processes/native:echo/execution", json={"inputs": {"text": "x"}})
    assert r.json()["created"].endswith(("+01:00", "+02:00"))


# --- CRUD et cloisonnement ------------------------------------------------------------
def test_create_get_list_update_delete(client):
    r = client.post(S, json=body({"cron": "0 6 * * 1"}, title="Hebdo"))
    assert r.status_code == 201
    s = r.json()
    assert s["owner"] == "alice" and s["enabled"] is True and s["nextRun"]
    assert r.headers["Location"].endswith(f"/schedules/{s['scheduleId']}")
    sid = s["scheduleId"]

    assert client.get(f"{S}/{sid}").json()["title"] == "Hebdo"
    assert [x["scheduleId"] for x in client.get(S).json()["schedules"]] == [sid]

    r = client.put(f"{S}/{sid}", json=body({"everySeconds": 3600}, enabled=False))
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["nextRun"] is None
    assert r.json()["schedule"] == {"everySeconds": 3600}

    assert client.delete(f"{S}/{sid}").status_code == 204
    assert client.get(f"{S}/{sid}").status_code == 404


def test_validation_errors(client):
    assert client.post(S, json={"schedule": {"cron": "* * * * *"}}).status_code == 400  # processId
    assert client.post(S, json=body({"cron": "nope"})).status_code == 400
    assert client.post(S, json={**body({"cron": "* * * * *"}), "processId": "native:zzz"}).status_code == 404
    assert client.post(S, json={**body({"cron": "* * * * *"}), "inputs": {}}).status_code == 400  # requis


def test_schedules_are_private_per_user_and_admin_sees_all(client):
    sid = client.post(S, json=body({"cron": "0 6 * * 1"})).json()["scheduleId"]  # alice
    bob = {"headers": BOB}
    assert client.get(S, **bob).json()["schedules"] == []
    assert client.get(f"{S}/{sid}", **bob).status_code == 404
    assert client.put(f"{S}/{sid}", json=body({"cron": "0 7 * * 1"}), **bob).status_code == 404
    assert client.delete(f"{S}/{sid}", **bob).status_code == 404

    admin = {"headers": ADMIN}
    assert len(client.get(S, **admin).json()["schedules"]) == 1
    assert client.get(f"{S}?owner=bob", **admin).json()["schedules"] == []
    assert client.get(f"{S}?owner=alice", **admin).json()["schedules"][0]["scheduleId"] == sid
    assert client.get(f"{S}/{sid}", **admin).status_code == 200
    assert client.put(f"{S}/{sid}", json=body({"cron": "0 7 * * 1"}), **admin).json()["owner"] == "alice"
    assert client.delete(f"{S}/{sid}", **admin).status_code == 204


# --- Exécution planifiée --------------------------------------------------------------
def test_interval_schedule_creates_jobs_owned_by_the_schedule_owner(client):
    sid = client.post(S, json=body({"everySeconds": 1})).json()["scheduleId"]
    jobs = wait_for(lambda: jobs_of(client, sid))
    assert jobs[0]["owner"] == "alice" and jobs[0]["scheduleID"] == sid
    assert jobs_of(client, sid, headers=BOB) == []  # invisible pour bob
    assert client.get(f"{S}/{sid}").json()["lastJobId"]


def test_one_shot_schedule_runs_once_then_disables(client):
    past = (datetime.now(timezone.utc) - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sid = client.post(S, json=body({"at": past})).json()["scheduleId"]
    wait_for(lambda: jobs_of(client, sid))
    s = wait_for(lambda: (x := client.get(f"{S}/{sid}").json())["enabled"] is False and x)
    assert s["nextRun"] is None
    time.sleep(1)
    assert len(jobs_of(client, sid)) == 1


def test_no_overlap_while_previous_job_is_running(client):
    inputs = {"text": "long", "delay": 4}
    sid = client.post(
        S, json={"processId": "native:echo", "inputs": inputs, "schedule": {"everySeconds": 1}}
    ).json()["scheduleId"]
    wait_for(lambda: jobs_of(client, sid))
    time.sleep(2.5)  # plusieurs échéances passent pendant que le premier job tourne
    assert len(jobs_of(client, sid)) == 1
    assert "sautée" in (client.get(f"{S}/{sid}").json()["lastError"] or "")


def test_disabled_schedule_does_not_run(client):
    sid = client.post(S, json=body({"everySeconds": 1}, enabled=False)).json()["scheduleId"]
    time.sleep(1.8)
    assert jobs_of(client, sid) == []


# --- Documentation --------------------------------------------------------------------
def test_schedules_openapi_is_valid_and_separate(client):
    spec = client.get(f"{S}/api").json()
    assert spec["openapi"].startswith("3.0")
    validate(spec)
    assert all(p.startswith("/schedules") for p in spec["paths"])
    assert "post" in spec["paths"]["/schedules"]
    assert "requestBody" in spec["paths"]["/schedules"]["post"]


def test_central_docs_page_lists_both_definitions(client):
    html = client.get("/docs").text
    assert "/oapi/api" in html and "/schedules/api" in html and "StandaloneLayout" in html
    assert client.get("/oapi/docs").status_code == 404  # plus de docs sous /oapi
