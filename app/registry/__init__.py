from __future__ import annotations

from app.core.config import Settings

from .base import ProcessDescription, Registry


def create_registry(settings: Settings) -> Registry:
    if settings.backend == "stub":
        from .stub_backend import StubRegistry

        return StubRegistry(settings.algorithms_dir, settings.registry_check_interval)
    from .qgis_backend import QgisRegistry

    return QgisRegistry(settings)


__all__ = ["ProcessDescription", "Registry", "create_registry"]
