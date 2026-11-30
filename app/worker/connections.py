"""Connections declared in the QGIS profile, logged at startup at `DEBUG` level.

Only whitelisted, non secret elements are written: never a password, a token or a URL query.
They are read by a separate process (`python -m app.worker.connections`) on the profile of the jobs.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from app.core.config import Settings

log = logging.getLogger(__name__)
_MARK = "QPS-CONNECTION\t"  # tells the report apart from the messages printed by QGIS

_SHOWN = ("service", "host", "port", "dbname", "user", "authcfg", "sslmode")
# Consumes every `key=value` pair, quoted values included, so that nothing is read inside a password.
_PAIR = re.compile(r"""(\w+)=('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|[^\s'"]*)""")
_WEB_KEY = re.compile(r"connections/(.+)/items/([^/]+)/url")


def clean_url(url: str) -> str:
    """Without user, password, query and fragment."""
    try:
        parts = urlsplit(url)
        host = parts.netloc.rpartition("@")[2]
    except ValueError:
        return "(adresse illisible)"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def describe_database(uri: str) -> str:
    pairs = {key.lower(): value.strip("'\"") for key, value in _PAIR.findall(uri)}
    shown = [
        f"{key}={clean_url(pairs[key]) if '://' in pairs[key] else pairs[key]}"
        for key in _SHOWN
        if pairs.get(key)
    ]
    if shown:
        return " ".join(shown)
    if "=" not in uri:  # a file (GeoPackage, SpatiaLite)
        return clean_url(uri) if "://" in uri else uri
    return "(détails non affichés)"


def database_connections() -> list[str]:
    from qgis.core import QgsProviderRegistry

    registry = QgsProviderRegistry.instance()
    lines = []
    for key in sorted(registry.providerList()):
        try:
            found = registry.providerMetadata(key).connections(False)
        except Exception:  # noqa: BLE001, S112 - most providers have no connections
            continue
        lines += [f"{key} · {name} : {describe_database(c.uri())}" for name, c in sorted(found.items())]
    return lines


def web_connections() -> list[str]:
    """WMS, WFS, XYZ, ArcGIS, vector tiles...: every `connections/<kind>/items/<name>/url` setting."""
    from qgis.core import QgsSettings

    settings = QgsSettings()
    lines = []
    for key in sorted(settings.allKeys()):
        match = _WEB_KEY.fullmatch(key)
        if not match:
            continue
        kind = match[1].replace("/items/", "/").removesuffix("/connections")
        line = f"{kind} · {match[2]} : {clean_url(str(settings.value(key) or ''))}"
        authcfg = settings.value(key.removesuffix("url") + "authcfg")
        lines.append(f"{line} authcfg={authcfg}" if authcfg else line)
    return lines


def report() -> list[str]:
    from qgis.core import QgsSettings

    lines = database_connections() + web_connections()
    header = f"Connexions QGIS déclarées (réglages : {QgsSettings().fileName()}) :"
    return [header, *(f"  {line}" for line in lines or ["aucune"])]


def log_at_startup(settings: Settings) -> None:
    """Never fails: this is only a diagnostic."""
    if settings.backend != "qgis" or not log.isEnabledFor(logging.DEBUG):
        return
    root = str(Path(__file__).resolve().parents[2])
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": os.pathsep.join(p for p in (root, os.environ.get("PYTHONPATH")) if p),
    }
    try:
        done = subprocess.run(
            [settings.qgis_python_bin, "-m", "app.worker.connections"],
            capture_output=True,
            env=env,
            timeout=120,
            check=False,  # the return code is reported below
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("Connexions QGIS non lues : %s", exc)
        return
    output = done.stdout.decode("utf-8", errors="replace").splitlines()
    lines = [line.removeprefix(_MARK) for line in output if line.startswith(_MARK)]
    if done.returncode != 0 or not lines:
        log.warning("Connexions QGIS non lues (code %s)", done.returncode)
        return
    log.debug("\n".join(lines))


def main() -> int:
    from app.worker.runner import create_application

    app = create_application()
    for line in report():
        print(_MARK + line)
    sys.stdout.flush()
    app.exitQgis()
    return 0


if __name__ == "__main__":
    exit_code = main()
    os._exit(exit_code)
