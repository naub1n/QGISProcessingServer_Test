#!/bin/sh
# Prépare le profil QGIS partagé par l'API (PyQGIS) et par qgis_process :
# les providers `model` et `script` pointent vers ALGORITHMS_DIR.
set -e

PROFILE_DIR="${QGIS_CUSTOM_CONFIG_PATH:-/state/qgis}/profiles/default/QGIS"
mkdir -p "$PROFILE_DIR"
INI="$PROFILE_DIR/QGIS3.ini"

# Clé des scripts au pluriel (SCRIPTS_FOLDERS) ; ce test complète aussi les anciens profils.
if ! grep -q "SCRIPTS_FOLDERS" "$INI" 2>/dev/null; then
    cat >> "$INI" <<EOF
[Processing]
Configuration\\MODELS_FOLDER=${ALGORITHMS_DIR:-/algorithms}/models
Configuration\\SCRIPTS_FOLDERS=${ALGORITHMS_DIR:-/algorithms}/scripts
EOF
fi

exec "$@"
