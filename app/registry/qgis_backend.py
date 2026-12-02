"""Backend PyQGIS : introspection des algorithmes en mémoire (jamais via qgis_process list/help).

Toute interaction avec QGIS passe par UN SEUL thread dédié (objets QGIS non thread-safe).
Aucune exécution de job ici : les jobs tournent dans des sous-process (app/worker/runner.py).
"""

from __future__ import annotations

import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from app.core.config import Settings

from .base import CachedRegistry, ProcessDescription
from .mapping import destination_to_input, json_safe, output_to_description, parameter_to_input

log = logging.getLogger(__name__)


def configure_folders(base: Path) -> None:
    """Pointe les providers `model` et `script` vers ALGORITHMS_DIR (API et lanceur de jobs)."""
    from processing.core.ProcessingConfig import ProcessingConfig  # type: ignore

    for key, sub in (("MODELS_FOLDER", "models"), ("SCRIPTS_FOLDERS", "scripts")):  # pluriel côté scripts
        const = getattr(ProcessingConfig, key, key)
        folder = base / sub
        folder.mkdir(parents=True, exist_ok=True)  # le validateur QGIS exige un dossier existant
        ProcessingConfig.setSettingValue(const, str(folder.resolve()))


class QgisRegistry(CachedRegistry):
    def __init__(self, settings: Settings):
        super().__init__(settings.algorithms_dir, settings.registry_check_interval)
        self._settings = settings
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qgis")
        self._qgs: Any = None

    # ---------------------------------------------------------------- thread QGIS
    def _load_all(self) -> dict[str, ProcessDescription]:
        return self._executor.submit(self._load_in_qgis_thread).result()

    def extension(self, kind: str) -> str:
        return {"model": ".model3", "script": ".py"}[kind]

    def inspect(self, kind: str, path: Path) -> str:
        return self._executor.submit(self._inspect_in_qgis_thread, kind, path).result()

    def _inspect_in_qgis_thread(self, kind: str, path: Path) -> str:
        """Loading a script executes its code: callers must be trusted (admin only)."""
        self._ensure_qgis()
        if kind == "model":
            from qgis.core import QgsProcessingModelAlgorithm

            model = QgsProcessingModelAlgorithm()
            if not model.fromFile(str(path)):
                raise ValueError("modèle .model3 illisible")
            return f"model:{model.name()}"
        from processing.script import ScriptUtils  # type: ignore

        try:
            alg = ScriptUtils.loadAlgorithm(f"qps_inspect_{path.stem}", str(path))
            name = alg.name() if alg is not None else None
        except Exception as exc:  # user code: anything can be raised
            raise ValueError(f"script non chargeable ({type(exc).__name__}: {exc})") from exc
        if not name:
            raise ValueError("aucun algorithme Processing dans le script")
        return f"script:{name}"

    def close(self) -> None:
        def _exit() -> None:
            if self._qgs is not None:
                self._qgs.exitQgis()

        self._executor.submit(_exit).result()
        self._executor.shutdown()

    def _ensure_qgis(self) -> None:
        if self._qgs is not None:
            return
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from qgis.core import QgsApplication  # import tardif : QGIS absent en mode stub

        QgsApplication.setPrefixPath(os.environ.get("QGIS_PREFIX_PATH", "/usr"), True)
        self._qgs = QgsApplication([], False)
        self._qgs.initQgis()

        plugins = os.path.join(QgsApplication.pkgDataPath(), "python", "plugins")
        if plugins not in sys.path:
            sys.path.append(plugins)
        from processing.core.Processing import Processing  # type: ignore

        Processing.initialize()
        configure_folders(self._settings.algorithms_dir)

    def _load_in_qgis_thread(self) -> dict[str, ProcessDescription]:
        from qgis.core import QgsApplication

        self._ensure_qgis()
        registry = QgsApplication.processingRegistry()
        for provider_id in ("model", "script"):  # rechargement à chaud des fichiers
            provider = registry.providerById(provider_id)
            if provider is not None:
                provider.refreshAlgorithms()

        enabled = set(self._settings.enabled_providers)
        found: dict[str, ProcessDescription] = {}
        for alg in registry.algorithms():
            provider = alg.provider()
            if provider is None or provider.id() not in enabled:
                continue
            if self._is_hidden(alg):
                continue
            try:
                desc = self._describe(alg)
            except Exception:  # un algo cassé ne doit pas casser tout le catalogue
                log.exception("Description impossible pour %s", alg.id())
                continue
            found[desc.id] = desc
        return found

    # ------------------------------------------------------------ introspection
    @staticmethod
    def _is_hidden(alg: Any) -> bool:
        from qgis.core import QgsProcessingAlgorithm

        flag = getattr(QgsProcessingAlgorithm, "FlagHideFromToolbox", None)
        return bool(flag is not None and alg.flags() & flag)

    @staticmethod
    def _param_flag(name: str) -> Any:
        from qgis.core import QgsProcessingParameterDefinition as D

        try:
            from qgis.core import Qgis

            return getattr(Qgis.ProcessingParameterFlag, name)
        except AttributeError:  # QGIS < 3.36
            return getattr(D, f"Flag{name}")

    def _describe(self, alg: Any) -> ProcessDescription:
        hidden = self._param_flag("Hidden")
        optional = self._param_flag("Optional")

        inputs: dict[str, dict[str, Any]] = {}
        for p in alg.parameterDefinitions():
            if p.flags() & hidden:
                continue
            if p.isDestination():
                inputs[p.name()] = destination_to_input(
                    p.type(),
                    name=p.name(),
                    title=p.description(),
                    description=p.help() if hasattr(p, "help") else "",
                    required=not p.flags() & optional and not p.defaultFileExtension(),
                )
                continue
            multiple = bool(p.allowMultiple()) if hasattr(p, "allowMultiple") else False
            is_int = False
            if p.type() == "number" and hasattr(p, "dataType"):
                from qgis.core import QgsProcessingParameterNumber

                is_int = p.dataType() == QgsProcessingParameterNumber.Integer
            inputs[p.name()] = parameter_to_input(
                p.type(),
                name=p.name(),
                title=p.description(),
                description=p.help() if hasattr(p, "help") else "",
                optional=bool(p.flags() & optional),
                default=json_safe(p.defaultValue()),
                multiple=multiple,
                is_integer=is_int,
                minimum=p.minimum() if hasattr(p, "minimum") else None,
                maximum=p.maximum() if hasattr(p, "maximum") else None,
                options=list(p.options()) if hasattr(p, "options") else None,
                static_strings=bool(p.usesStaticStrings()) if hasattr(p, "usesStaticStrings") else False,
            )

        extensions = {
            d.name(): d.defaultFileExtension()
            for d in alg.destinationParameterDefinitions()
            if hasattr(d, "defaultFileExtension")
        }
        outputs: dict[str, dict[str, Any]] = {}
        for o in alg.outputDefinitions():
            outputs[o.name()] = output_to_description(
                o.type(),
                name=o.name(),
                title=o.description(),
                default_extension=extensions.get(o.name()),
            )

        return ProcessDescription(
            id=alg.id(),
            title=alg.displayName(),
            description=alg.shortDescription() or alg.shortHelpString() or "",
            keywords=[t for t in alg.tags() if t] + [alg.group()],
            inputs=inputs,
            outputs=outputs,
        )
