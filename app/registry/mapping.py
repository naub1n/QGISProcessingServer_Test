"""Table UNIQUE de correspondance paramètres QGIS -> JSON Schema OGC (CLAUDE.md §5.3).

Fonctions pures : elles ne dépendent que des *valeurs* extraites des objets QGIS (type(),
bornes, options...), ce qui les rend testables sans QGIS.
"""

from __future__ import annotations

import json
import math
from typing import Any

# Types de paramètres QGIS (QgsProcessingParameterDefinition.type()) -> famille de schéma.
_STRING_TYPES = {
    "string", "expression", "field", "authcfg", "datetime", "color", "crs", "extent", "point",
    "geometry", "coordinateoperation", "providerconnection", "databaseschema", "databasetable",
}
_LAYER_TYPES = {
    "source", "vector", "raster", "layer", "mesh", "pointcloud", "annotation", "vectortile",
    "file", "folder", "maplayer",
}
_NUMBER_TYPES = {"distance", "area", "volume", "duration", "scale", "number"}

_HINTS = {
    "crs": "Code CRS (ex. EPSG:2154), WKT ou identifiant de couche.",
    "extent": "Étendue « xmin,xmax,ymin,ymax[EPSG:xxxx] ».",
    "point": "Point « x,y[EPSG:xxxx] ».",
    "source": "Chemin/URI de la couche (fichier, base de données, URL).",
    "vector": "Chemin/URI d'une couche vecteur.",
    "raster": "Chemin/URI d'une couche raster.",
    "file": "Chemin d'un fichier.",
    "folder": "Chemin d'un dossier.",
}


def _finite(v: Any) -> bool:
    # QGIS utilise ±DBL_MAX comme « pas de borne » : on l'écarte aussi.
    return (
        isinstance(v, (int, float))
        and not isinstance(v, bool)
        and math.isfinite(v)
        and abs(v) < 1e300
    )


def json_safe(value: Any) -> Any:
    """Retourne `value` s'il est sérialisable en JSON, sinon None."""
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return None


def parameter_to_input(
    ptype: str,
    *,
    name: str,
    title: str,
    description: str = "",
    optional: bool = False,
    default: Any = None,
    multiple: bool = False,
    is_integer: bool = False,
    minimum: float | None = None,
    maximum: float | None = None,
    options: list[str] | None = None,
    static_strings: bool = False,
) -> dict[str, Any]:
    """Construit un `inputDescription` OGC à partir des propriétés d'un paramètre QGIS."""
    t = ptype.lower()
    qgis_meta: dict[str, Any] = {"parameterType": ptype}

    if t == "boolean":
        schema: dict[str, Any] = {"type": "boolean"}
    elif t == "enum":
        opts = options or []
        if static_strings:  # QGIS expects the option string itself, not its index
            schema = {"type": "string", "enum": list(dict.fromkeys(opts)), "x-enumLabels": opts}
            if multiple and isinstance(default, str):
                default = [default]
        else:
            schema = {"type": "integer", "enum": list(range(len(opts))), "x-enumLabels": opts}
        if multiple:
            schema = {"type": "array", "items": schema}
    elif t in _NUMBER_TYPES:
        schema = {"type": "integer" if is_integer else "number"}
        if _finite(minimum):
            schema["minimum"] = minimum
        if _finite(maximum):
            schema["maximum"] = maximum
    elif t in {"band"}:
        schema = {"type": "integer"}
    elif t in {"multilayer", "range", "matrix"}:
        schema = {"type": "array"}
        if t == "range":
            schema = {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}
    elif t in _LAYER_TYPES or t in _STRING_TYPES:
        schema = {"type": "string"}
    else:  # inconnu : on reste permissif plutôt que de rejeter l'entrée
        schema = {}
        qgis_meta["unmapped"] = True

    if multiple and t not in {"enum", "multilayer"} and schema.get("type") == "string":
        schema = {"type": "array", "items": schema}

    if default is not None and json_safe(default) is not None:
        schema["default"] = default
    hint = _HINTS.get(t)
    desc = " ".join(x for x in (description, hint) if x)
    schema["x-qgis"] = qgis_meta

    out: dict[str, Any] = {
        "title": title or name,
        "minOccurs": 0 if optional else 1,
        "maxOccurs": 1,
        "schema": schema,
    }
    if desc:
        out["description"] = desc
    return out


def destination_to_input(
    ptype: str, *, name: str, title: str, description: str = "", required: bool = False
) -> dict[str, Any]:
    """A destination may be chosen by the client (see OUTPUT_DIRS); otherwise the server fills it.

    `required`: the server cannot fill it (a folder, which has no default extension).
    """
    hint = "Chemin absolu sur le serveur, dans un dossier autorisé."
    return {
        "title": title or name,
        "description": " ".join(x for x in (description, hint) if x),
        "minOccurs": 1 if required else 0,
        "maxOccurs": 1,
        "schema": {"type": "string", "x-qgis": {"parameterType": ptype, "destination": True}},
    }


def output_to_description(
    otype: str, *, name: str, title: str, description: str = "", default_extension: str | None = None
) -> dict[str, Any]:
    """Construit un `outputDescription` OGC (sorties/destinations QGIS)."""
    t = otype.lower()
    if t in {"outputnumber"}:
        schema: dict[str, Any] = {"type": "number"}
    elif t in {"outputstring", "outputboolean"}:
        schema = {"type": "boolean" if t == "outputboolean" else "string"}
    else:  # couches, fichiers, dossiers, html... : référence vers un fichier produit
        schema = {"type": "string", "format": "uri-reference"}
    meta: dict[str, Any] = {"outputType": otype}
    if default_extension:
        meta["defaultExtension"] = default_extension
    schema["x-qgis"] = meta
    out: dict[str, Any] = {"title": title or name, "schema": schema}
    if description:
        out["description"] = description
    return out
