"""Endpoints hors /oapi : racine (redirection), santé et documentation centralisée /docs."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

router = APIRouter()

_SWAGGER_CDN = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5"

# Une seule page Swagger UI, deux définitions (menu déroulant) : chacune garde son propre document
# OpenAPI (celui de /oapi reste purement OGC). URLs relatives à l'origine : pas de mixed content.
_DOCS_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <title>QGIS Processing Server - Documentation</title>
  <link rel="stylesheet" href="{_SWAGGER_CDN}/swagger-ui.css">
</head>
<body>
  <div id="swagger-ui"></div>
  <script src="{_SWAGGER_CDN}/swagger-ui-bundle.js"></script>
  <script src="{_SWAGGER_CDN}/swagger-ui-standalone-preset.js"></script>
  <script>
    window.onload = function () {{
      SwaggerUIBundle({{
        urls: [
          {{url: "/oapi/api", name: "OGC API - Processes (/oapi)"}},
          {{url: "/schedules/api", name: "Planifications (/schedules)"}}
        ],
        "urls.primaryName": "OGC API - Processes (/oapi)",
        dom_id: "#swagger-ui",
        deepLinking: true,
        presets: [SwaggerUIBundle.presets.apis, SwaggerUIStandalonePreset],
        layout: "StandaloneLayout"
      }});
    }};
  </script>
</body>
</html>
"""


@router.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    # Location relative : reste correcte derrière un proxy TLS.
    return RedirectResponse("/oapi", status_code=307)


@router.get("/health", include_in_schema=False)
def health() -> dict:
    return {"status": "ok"}


@router.get("/docs", include_in_schema=False)
def docs() -> HTMLResponse:
    return HTMLResponse(_DOCS_HTML)
