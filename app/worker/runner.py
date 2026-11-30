"""Job runner: executes ONE algorithm with PyQGIS in its own process and writes a full log.

    python -m app.worker.runner <algorithm id> <result file>      (request on stdin, JSON)

Replaces `qgis_process run <id> -`, which drops every feedback message (info, warnings, commands)
when parameters are passed as JSON. Everything printed here (stdout and stderr, including C++ and
GDAL output) is the job log; the outcome goes to the result file:
`{"results": {...}}` or `{"error": "..."}`.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

# Read before QGIS starts: it removes the variable from the process environment.
_PASSWORD_FILE = os.environ.get("QGIS_AUTH_PASSWORD_FILE", "")


def write(text: str, prefix: str = "") -> None:
    """One flushed write per message, so that the log stays ordered with native stderr output."""
    stamp = datetime.now().strftime("%H:%M:%S")
    sys.stderr.write(f"{stamp} {prefix}{text}\n")
    sys.stderr.flush()


def make_feedback() -> Any:
    from qgis.core import QgsProcessingFeedback

    class LogFeedback(QgsProcessingFeedback):
        def __init__(self) -> None:
            super().__init__(False)  # the log is written here, not kept in memory
            self.errors: list[str] = []

        def pushInfo(self, info: str) -> None:
            write(info)

        def pushCommandInfo(self, info: str) -> None:
            write(info)

        def pushConsoleInfo(self, info: str) -> None:
            write(info)

        def pushDebugInfo(self, info: str) -> None:
            write(info)

        def pushWarning(self, warning: str) -> None:
            write(warning, "WARNING: ")

        def reportError(self, error: str, fatalError: bool = False) -> None:
            self.errors.append(error)
            write(error, "ERROR: ")

        def setProgressText(self, text: str) -> None:
            write(text)

        def pushFormattedMessage(self, html: str, text: str) -> None:
            write(text)

    return LogFeedback()


def create_application() -> Any:
    """QgsApplication on the same profile and settings as `qgis_process`."""
    from qgis.core import QgsApplication
    from qgis.PyQt.QtCore import QCoreApplication, QSettings

    QCoreApplication.setOrganizationName(QgsApplication.QGIS_ORGANIZATION_NAME)
    QCoreApplication.setOrganizationDomain(QgsApplication.QGIS_ORGANIZATION_DOMAIN)
    QCoreApplication.setApplicationName(QgsApplication.QGIS_APPLICATION_NAME)
    custom = os.environ.get("QGIS_CUSTOM_CONFIG_PATH")
    profile = str(Path(custom) / "profiles" / "default") if custom else ""
    if profile:
        QSettings.setDefaultFormat(QSettings.IniFormat)
        QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, profile)

    QgsApplication.setPrefixPath(os.environ.get("QGIS_PREFIX_PATH", "/usr"), True)
    app = QgsApplication([], False, profile)
    app.initQgis()
    return app


def unlock_authentication() -> None:
    """Opens `qgis-auth.db` with the master password file, if any (no prompt is possible here)."""
    from qgis.core import QgsApplication

    path = _PASSWORD_FILE
    if not path:
        return
    password = Path(path).read_text(encoding="utf-8").splitlines()[0].strip()
    if not QgsApplication.authManager().setMasterPassword(password, True):
        raise RuntimeError("Mot de passe principal refusé par qgis-auth.db")


def init_qgis(algorithms_dir: Path) -> Any:
    """Application with the providers of `qgis_process` (connections, models, plugins)."""
    app = create_application()
    from qgis.core import QgsApplication

    try:
        unlock_authentication()
    except Exception as exc:  # noqa: BLE001 - jobs without authcfg must still run
        write(str(exc), "WARNING: ")

    plugins = os.path.join(QgsApplication.pkgDataPath(), "python", "plugins")
    if plugins not in sys.path:
        sys.path.append(plugins)
    from processing.core.Processing import Processing  # type: ignore

    from app.registry.qgis_backend import configure_folders

    Processing.initialize()
    configure_folders(algorithms_dir)
    _load_provider_plugins()
    for provider_id in ("model", "script"):
        provider = QgsApplication.processingRegistry().providerById(provider_id)
        if provider is not None:
            provider.refreshAlgorithms()
    return app


def _load_provider_plugins() -> None:
    """Enabled plugins which add a Processing provider (e.g. GRASS), as `qgis_process` does."""
    try:
        from qgis import utils
        from qgis.core import QgsSettings

        utils.updateAvailablePlugins()
        settings = QgsSettings()
        for name in utils.available_plugins:
            if name == "processing" or not settings.value(f"PythonPlugins/{name}", False, type=bool):
                continue
            if utils.pluginMetadata(name, "hasProcessingProvider").lower() in {"yes", "true"}:
                utils.loadProcessingProvider(name)
    except Exception:  # noqa: BLE001 - a broken plugin must not stop the job
        write(traceback.format_exc(), "WARNING: ")


def jsonable(value: Any) -> Any:
    from qgis.core import NULL, QgsMapLayer

    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [jsonable(v) for v in value]
    if value == NULL:
        return None
    if isinstance(value, QgsMapLayer):
        return value.source()
    return str(value)


def _set_log_level(context: Any, debug: bool) -> None:
    """Without at least `Verbose`, a model does not log its steps and their parameters."""
    from qgis.core import Qgis, QgsProcessingContext

    if not hasattr(context, "setLogLevel"):  # QGIS < 3.32
        return
    levels = getattr(Qgis, "ProcessingLogLevel", None) or QgsProcessingContext
    verbose = getattr(levels, "Verbose", levels.ModelDebug)
    context.setLogLevel(levels.ModelDebug if debug else verbose)


def execute(algorithm_id: str, inputs: dict[str, Any], debug: bool, feedback: Any) -> dict[str, Any]:
    from qgis.core import QgsApplication, QgsProcessingContext

    algorithm = QgsApplication.processingRegistry().createAlgorithmById(algorithm_id)
    if algorithm is None:
        raise RuntimeError(f"Algorithme introuvable : {algorithm_id}")
    context = QgsProcessingContext()
    _set_log_level(context, debug)

    ok, message = algorithm.checkParameterValues(inputs, context)
    if not ok:
        raise RuntimeError(f"Paramètres refusés : {message}")
    results, ok = algorithm.run(inputs, context, feedback)
    if not ok:
        raise RuntimeError("\n".join(feedback.errors) or "L'algorithme a échoué")
    results = {k: v for k, v in results.items() if k not in {"CHILD_RESULTS", "CHILD_INPUTS"}}
    return jsonable(results)


def _on_message(message: str, tag: str, level: Any) -> None:
    write(message, f"[{tag or 'QGIS'}] ")


def main(argv: list[str]) -> int:
    algorithm_id, result_file = argv[1], Path(argv[2])
    request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    inputs, debug = request.get("inputs") or {}, bool(request.get("debug"))
    if debug:
        os.environ["CPL_DEBUG"] = "ON"  # GDAL/OGR traces, set before GDAL is used

    app = None
    outcome: dict[str, Any]
    try:
        app = init_qgis(Path(os.environ.get("ALGORITHMS_DIR", "./algorithms")))
        from qgis.core import Qgis, QgsApplication

        QgsApplication.messageLog().messageReceived.connect(_on_message)
        write(f"Algorithme : {algorithm_id}")
        write(f"QGIS {Qgis.version()}" + (" — mode debug" if debug else ""))
        write("Paramètres : " + json.dumps(inputs, ensure_ascii=False))
        outcome = {"results": execute(algorithm_id, inputs, debug, make_feedback())}
        write("Exécution terminée avec succès")
    except BaseException as exc:  # noqa: BLE001 - user code: SystemExit included
        if debug or not isinstance(exc, RuntimeError):
            write(traceback.format_exc(), "ERROR: ")
        write(str(exc), "ÉCHEC: ")
        outcome = {"error": str(exc) or type(exc).__name__}

    result_file.write_text(json.dumps(outcome), encoding="utf-8")
    sys.stdout.flush()
    if app is not None:
        app.exitQgis()
    return 0 if "results" in outcome else 1


if __name__ == "__main__":
    code = main(sys.argv)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)  # QGIS may crash while the interpreter tears down its objects
