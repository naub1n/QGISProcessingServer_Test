"""Génération DYNAMIQUE des documents OpenAPI.

- OGC (`/oapi/api`) : un chemin d'exécution par processus publié, reconstruit dès que l'empreinte
  du registre change (jamais figé au démarrage).
- Planifications (`/schedules/api`) : document séparé (CLAUDE.md §6) ; `/docs` affiche les deux.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app import __version__

from .common import OAPI_PREFIX, SCHEDULES_PREFIX

_cache: dict[tuple[str, str], dict[str, Any]] = {}


def _op_id(process_id: str) -> str:
    return "execute_" + re.sub(r"\W+", "_", process_id)


def _execution_path(desc) -> dict[str, Any]:
    props = {name: i["schema"] for name, i in desc.inputs.items()}
    required = [name for name, i in desc.inputs.items() if i.get("minOccurs", 1) >= 1]
    inputs_schema: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        inputs_schema["required"] = required
    body = {
        "type": "object",
        "properties": {
            "inputs": inputs_schema,
            "outputs": {"type": "object", "additionalProperties": {"type": "object"}},
            "response": {"type": "string", "enum": ["document", "raw"], "default": "document"},
            "debug": {"type": "boolean", "default": False, "description": "Extension : journal détaillé."},
        },
        "required": ["inputs"] if required else [],
    }
    if not body["required"]:
        del body["required"]
    return {
        "post": {
            "tags": [f"Algorithmes {desc.type}"],
            "summary": desc.title,
            "description": desc.description,
            "operationId": _op_id(desc.id),
            "parameters": [
                {
                    "name": "Prefer",
                    "in": "header",
                    "required": False,
                    "schema": {"type": "string", "enum": ["respond-async"]},
                    "description": "Facultatif : l'exécution est toujours asynchrone (201 + Location).",
                }
            ],
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": body}},
            },
            "responses": {
                "201": {"description": "Job créé ; suivre `Location` (/oapi/jobs/{jobId})."},
                "400": {"description": "Entrées invalides."},
                "401": {"description": "Non authentifié (en-tête X-Forwarded-User manquant)."},
                "404": {"description": "Processus inconnu."},
            },
        }
    }


def _spec_for_prefix(app: FastAPI, prefix: str, title: str, description: str, base: str) -> dict[str, Any]:
    """Spec OpenAPI 3.0 limitée aux chemins sous `prefix`.

    On génère depuis `app.routes` puis on filtre : les versions récentes de FastAPI incluent les
    routeurs paresseusement (`app.routes` ne contient pas de `APIRoute` par préfixe).
    """
    spec = get_openapi(
        title=title,
        version=__version__,
        openapi_version="3.0.2",
        description=description,
        routes=app.routes,
    )
    spec["paths"] = {p: v for p, v in spec.get("paths", {}).items() if p.startswith(prefix)}
    used_tags = {t for item in spec["paths"].values() for op in item.values() for t in op.get("tags", [])}
    if "tags" in spec:
        spec["tags"] = [t for t in spec["tags"] if t["name"] in used_tags]
    spec["servers"] = [{"url": base or "/"}]
    return spec


def build_openapi(app: FastAPI, base: str) -> dict[str, Any]:
    """Document OGC API - Processes (chemins sous /oapi uniquement)."""
    key = (app.state.registry.version(), base)
    if key in _cache:
        return _cache[key]
    spec = _spec_for_prefix(
        app,
        OAPI_PREFIX,
        "QGIS Processing Server - OGC API Processes",
        "OGC API - Processes pour QGIS Processing. Authentification : en-têtes du proxy.",
        base,
    )
    for desc in app.state.registry.list():
        spec["paths"][f"{OAPI_PREFIX}/processes/{desc.id}/execution"] = _execution_path(desc)
    _cache.clear()  # on ne garde que la version courante
    _cache[key] = copy.deepcopy(spec)
    return spec


def build_schedules_openapi(app: FastAPI, base: str) -> dict[str, Any]:
    return _spec_for_prefix(
        app,
        SCHEDULES_PREFIX,
        "QGIS Processing Server - Planifications",
        (
            "Extension hors OGC API : planification (cron, intervalle, date unique, en heure locale du serveur). "
            "Les jobs créés sont visibles dans /oapi/jobs. Pas de chevauchement : une échéance est "
            "sautée si le job précédent de la planification est encore en cours."
        ),
        base,
    )
