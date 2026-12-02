"""Normalisation et validation des entrées d'un processus (partagées par /oapi et /schedules)."""

from __future__ import annotations

from typing import Any

from jsonschema import Draft7Validator

from app.core.config import Settings
from app.core.destinations import UNSET, check_destination
from app.core.errors import INVALID_PARAMETER, OgcError
from app.registry.base import ProcessDescription


def normalize_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    """Accepte les formes OGC {"value": v} et {"href": "..."} en plus de la valeur directe."""
    out: dict[str, Any] = {}
    for name, v in inputs.items():
        if isinstance(v, dict) and set(v) == {"value"}:
            v = v["value"]
        elif isinstance(v, dict) and "href" in v:
            v = v["href"]
        out[name] = v
    return out


def is_destination(desc: ProcessDescription, name: str) -> bool:
    return bool(desc.inputs.get(name, {}).get("schema", {}).get("x-qgis", {}).get("destination"))


def check_destinations(
    desc: ProcessDescription, inputs: dict[str, Any], settings: Settings
) -> dict[str, Any]:
    """Drops the unset destinations and verifies the others."""
    out: dict[str, Any] = {}
    for name, value in inputs.items():
        if is_destination(desc, name):
            if value in UNSET:
                continue
            try:
                value = check_destination(value, settings)
            except ValueError as exc:
                raise OgcError(400, INVALID_PARAMETER, "Invalid inputs", f"{name}: {exc}") from exc
        out[name] = value
    return out


def parse_debug(body: dict[str, Any]) -> bool:
    """Membre `debug` (extension) des corps d'exécution et de planification."""
    debug = body.get("debug", False)
    if not isinstance(debug, bool):
        raise OgcError(400, INVALID_PARAMETER, "Invalid request", "`debug` doit être un booléen")
    return debug


def validate_inputs(desc: ProcessDescription, inputs: dict[str, Any]) -> None:
    unknown = sorted(set(inputs) - set(desc.inputs))
    if unknown:
        raise OgcError(400, INVALID_PARAMETER, "Invalid inputs", f"Entrées inconnues: {unknown}")
    missing = [
        n
        for n, i in desc.inputs.items()
        if i.get("minOccurs", 1) >= 1 and "default" not in i["schema"] and n not in inputs
    ]
    if missing:
        raise OgcError(400, INVALID_PARAMETER, "Invalid inputs", f"Entrées requises: {missing}")
    for name, value in inputs.items():
        errors = list(Draft7Validator(desc.inputs[name]["schema"]).iter_errors(value))
        if errors:
            raise OgcError(400, INVALID_PARAMETER, "Invalid inputs", f"{name}: {errors[0].message}")
