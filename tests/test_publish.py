"""Deploy / replace / undeploy (OGC API - Processes Part 2) with the stub backend."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
from openapi_spec_validator import validate

from app.main import create_app
from tests.conftest import ADMIN, ALICE, ECHO, make_settings

PKG = {"Content-Type": "application/ogcapppkg+json", **ADMIN}
URL = "/oapi/processes"


def package(process_id: str, title: str = "T", declared: str | None = None) -> str:
    source = {**ECHO, "id": declared or process_id, "title": title}
    return json.dumps(
        {"processDescription": {"id": process_id}, "executionUnit": {"value": json.dumps(source)}}
    )


def paths(client) -> dict:
    spec = client.get("/oapi/api").json()
    validate(spec)
    return spec["paths"]


def test_lifecycle_updates_catalog_and_openapi(client, algos):
    for kind in ("model", "script"):
        pid = f"{kind}:demo"
        execution = f"{URL}/{pid}/execution"
        assert execution not in paths(client)

        r = client.post(URL, content=package(pid, "v1"), headers=PKG)
        assert r.status_code == 201, r.text
        assert r.headers["Location"].endswith(f"/oapi/processes/{pid}")
        assert r.json()["id"] == pid and r.json()["mutable"] is True
        assert (algos / f"{kind}s" / "demo.stub.json").is_file()
        assert paths(client)[execution]["post"]["summary"] == "v1"

        r = client.put(f"{URL}/{pid}", content=package(pid, "v2"), headers=PKG)
        assert r.status_code == 204, r.text
        assert client.get(f"{URL}/{pid}").json()["title"] == "v2"
        assert paths(client)[execution]["post"]["summary"] == "v2"

        assert client.delete(f"{URL}/{pid.replace(':', '%3A')}", headers=ADMIN).status_code == 204
        assert client.get(f"{URL}/{pid}").status_code == 404
        assert execution not in paths(client)


def test_openapi_documents_the_three_routes(client):
    spec = paths(client)
    assert "application/ogcapppkg+json" in spec[URL]["post"]["requestBody"]["content"]
    assert {"put", "delete"} <= set(spec[f"{URL}/{{process_id}}"])


def test_only_model_and_script(client, algos):
    for pid in ("native:demo", "gdal:demo", "demo"):
        r = client.post(URL, content=package(pid), headers=PKG)
        assert r.status_code == 403 and r.json()["type"].endswith("immutable-process"), pid
    assert client.put(f"{URL}/native:echo", content=package("native:echo"), headers=PKG).status_code == 403
    assert client.delete(f"{URL}/native:echo", headers=ADMIN).status_code == 403
    assert client.get(f"{URL}/native:echo").json()["mutable"] is False
    assert (algos / "native-echo.stub.json").is_file()


def test_any_authenticated_user_can_publish_by_default(client, anon):
    headers = {"Content-Type": "application/ogcapppkg+json"}
    assert anon.post(URL, content=package("model:x"), headers=headers).status_code == 401
    assert anon.delete(f"{URL}/model:x").status_code == 401
    # `client` is alice, authenticated but not admin
    assert client.post(URL, content=package("model:x"), headers=headers).status_code == 201
    assert client.put(f"{URL}/model:x", content=package("model:x", "v2"), headers=headers).status_code == 204
    assert client.delete(f"{URL}/model:x").status_code == 204


def test_publish_admin_only(tmp_path, algos):
    headers = {"Content-Type": "application/ogcapppkg+json", **ALICE}
    app = create_app(make_settings(tmp_path, algos, publish_admin_only=True))
    with TestClient(app) as c:
        assert c.post(URL, content=package("model:x"), headers=headers).status_code == 403
        assert c.put(f"{URL}/model:x", content=package("model:x"), headers=headers).status_code == 403
        assert c.delete(f"{URL}/model:x", headers=ALICE).status_code == 403
        assert c.post(URL, content=package("model:x"), headers=PKG).status_code == 201
        assert c.delete(f"{URL}/model:x", headers=ADMIN).status_code == 204


def test_duplicate_and_unknown(client):
    assert client.post(URL, content=package("model:a"), headers=PKG).status_code == 201
    r = client.post(URL, content=package("model:a"), headers=PKG)
    assert r.status_code == 409 and r.json()["type"].endswith("duplicated-process")
    assert client.put(f"{URL}/model:b", content=package("model:b"), headers=PKG).status_code == 404
    assert client.delete(f"{URL}/model:b", headers=ADMIN).status_code == 404


def test_invalid_packages_write_nothing(client, algos):
    def post(body: str, headers=PKG):
        return client.post(URL, content=body, headers=headers)

    for name in ("../evil", "a/b", ".hidden", "é", "a b", ""):
        assert post(package(f"model:{name}")).status_code == 400, name
    assert post(package("model:a", declared="model:other")).status_code == 400
    assert post("not json").status_code == 400
    assert post(json.dumps({"processDescription": {"id": "model:a"}})).status_code == 400
    broken = {"processDescription": {"id": "model:a"}, "executionUnit": {"value": "{"}}
    assert post(json.dumps(broken)).status_code == 400
    assert post(package("model:a"), {**ADMIN, "Content-Type": "text/plain"}).status_code == 415
    assert not list(algos.rglob("models/*")) and not list(algos.rglob("scripts/*"))


def test_failed_replace_keeps_previous_version(client):
    assert client.post(URL, content=package("model:a", "v1"), headers=PKG).status_code == 201
    bad = package("model:a", "v2", declared="model:other")
    assert client.put(f"{URL}/model:a", content=bad, headers=PKG).status_code == 400
    assert client.get(f"{URL}/model:a").json()["title"] == "v1"


def test_file_name_may_differ_from_declared_id(client, algos):
    (algos / "models").mkdir(exist_ok=True)
    dropped = algos / "models" / "whatever.stub.json"
    dropped.write_text(json.dumps({**ECHO, "id": "model:manual"}), encoding="utf-8")
    assert client.delete(f"{URL}/model:manual", headers=ADMIN).status_code == 204
    assert not dropped.exists()
