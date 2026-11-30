from __future__ import annotations

import json

import pytest

from app.registry.guard import authentication_access
from tests.conftest import ADMIN


@pytest.mark.parametrize(
    "source",
    [
        "QgsApplication.authManager().configIds()",
        "from qgis.core import QgsAuthMethodConfig",
        "from qgis.core import QgsAuthManager as M",
        "m.loadAuthenticationConfig('abc1234', c, True)",
        "getattr(QgsApplication, 'authManager')()",
        "open('/state/qgis/profiles/default/qgis-auth.db', 'rb')",
        "os.environ['QGIS_AUTH_PASSWORD_FILE']",
        "p = b'qgis-auth.pwd'",
        "x = QgsApplication.ａuthManager()",  # full-width letter, normalised by Python
    ],
)
def test_scripts_reading_or_writing_authentication_are_refused(source):
    assert authentication_access("script", source.encode()) is not None


@pytest.mark.parametrize(
    "source",
    [
        "uri.uri(expandAuthConfig=True)",
        "uri.uri(True)",
        "uri.uri(flag)",
        "uri.uri(**options)",
        "x.connectionInfo()",
        "x.connectionInfo(True)",
        "x.load(expandAuthConfig=True)",
        "u = QgsDataSourceUri(layer.source())\nu.uri()",
        "self.u = QgsDataSourceUri()\nself.u.uri()",
        "def f(u: QgsDataSourceUri):\n    return u.uri()",
        "QgsDataSourceUri(source).uri()",
        "layer.dataProvider().uri().uri()",
        "u = layer.dataProvider().uri()\nu.uri()",
    ],
)
def test_reads_expanding_the_authentication_are_refused(source):
    assert authentication_access("script", source.encode()) is not None


@pytest.mark.parametrize(
    "source",
    [
        "u = QgsDataSourceUri(s)\nu.uri(False)",
        "u = QgsDataSourceUri(s)\nu.uri(expandAuthConfig=False)",
        "u = QgsDataSourceUri(s)\nu.connectionInfo(False)",
        "u = QgsDataSourceUri(connection.uri())\nu.sslMode()",
        "detail.uri()",
        "layer.dataProvider().uri().table()",
    ],
)
def test_reads_keeping_the_authcfg_are_allowed(source):
    assert authentication_access("script", source.encode()) is None


def test_encodings_do_not_hide_the_access():
    assert authentication_access("script", b"\xef\xbb\xbfQgsApplication.authManager()")
    assert authentication_access("script", b"# coding: utf-7\nQgsApplication.+AGE-uthManager()")


@pytest.mark.parametrize(
    "source",
    [
        "request.setAuthCfg(authcfg)",
        "uri.setAuthConfigId('abc1234')",
        "self.addParameter(QgsProcessingParameterAuthConfig('AUTH', 'Authentification'))",
        "# QgsApplication.authManager() is not used here\nx = 1",
    ],
)
def test_using_a_configuration_stays_allowed(source):
    assert authentication_access("script", source.encode()) is None


def test_models():
    assert authentication_access("model", b'<Option value="authcfg" name="parameter_type"/>') is None
    assert authentication_access("model", b'<Option value="/state/qgis-auth.db"/>')


def test_publication_is_refused_and_nothing_is_written(client, algos):
    package = {
        "processDescription": {"id": "script:vol"},
        "executionUnit": {"value": "QgsApplication.authManager()"},
    }
    headers = {"Content-Type": "application/ogcapppkg+json", **ADMIN}
    response = client.post("/oapi/processes", content=json.dumps(package), headers=headers)
    assert response.status_code == 400
    assert "authentification" in response.json()["detail"]
    assert not list(algos.rglob("vol*"))
