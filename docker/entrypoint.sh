#!/bin/sh
# 1. Prépare le profil QGIS partagé par l'API (PyQGIS) et par qgis_process :
#    les providers `model` et `script` pointent vers ALGORITHMS_DIR.
# 2. Choisit l'utilisateur de l'API avec PUID/PGID :
#    - Docker avec root : PUID/PGID = propriétaire des dossiers models et scripts sur l'hôte ;
#    - Docker rootless : PUID=0 (root du conteneur = utilisateur de l'hôte qui lance Docker).
set -e

PUID="${PUID:-10001}"
PGID="${PGID:-10001}"
case "$PUID:$PGID" in
    *[!0-9:]* | :* | *:)
        echo "PUID et PGID doivent être des entiers (reçu PUID='$PUID', PGID='$PGID')" >&2
        exit 1
        ;;
esac

ALGO_DIR="${ALGORITHMS_DIR:-/algorithms}"
PROFILE_DIR="${QGIS_CUSTOM_CONFIG_PATH:-/state/qgis}/profiles/default/QGIS"
mkdir -p "$PROFILE_DIR"
INI="$PROFILE_DIR/QGIS3.ini"

# Clé des scripts au pluriel (SCRIPTS_FOLDERS) ; ce test complète aussi les anciens profils.
if ! grep -q "SCRIPTS_FOLDERS" "$INI" 2>/dev/null; then
    cat >> "$INI" <<EOF
[Processing]
Configuration\\MODELS_FOLDER=${ALGO_DIR}/models
Configuration\\SCRIPTS_FOLDERS=${ALGO_DIR}/scripts
EOF
fi

# Conteneur lancé avec `--user` : l'identité est déjà imposée, PUID/PGID sont ignorés.
if [ "$(id -u)" != "0" ]; then
    if [ ! -w "${HOME:-/}" ]; then
        export HOME=/tmp/qps-home
        mkdir -p "$HOME"
    fi
    exec "$@"
fi

# PUID=0 : l'API reste root (cas Docker rootless).
if [ "$PUID" = "0" ]; then
    export HOME=/root
    exec "$@"
fi

# Les UID choisis n'ont pas forcément de compte dans l'image : HOME dédié.
export HOME=/tmp/qps-home
mkdir -p "$HOME"

# Les volumes d'état et de résultats suivent l'utilisateur choisi (y compris après un changement de PUID).
# Le dossier des algorithmes appartient à l'hôte : ses droits ne sont jamais modifiés.
for dir in "$HOME" "${STATE_DIR:-/state}" "${RESULTS_DIR:-/results}" "${QGIS_CUSTOM_CONFIG_PATH:-/state/qgis}"; do
    if [ -d "$dir" ] && [ "$dir" != "/" ]; then
        find "$dir" \( ! -user "$PUID" -o ! -group "$PGID" \) -exec chown -h "$PUID:$PGID" {} +
    fi
done

for dir in "$ALGO_DIR/models" "$ALGO_DIR/scripts"; do
    if ! setpriv --reuid="$PUID" --regid="$PGID" --clear-groups test -w "$dir"; then
        echo "Attention : $dir n'est pas accessible en écriture à $PUID:$PGID, la publication par l'API échouera." >&2
    fi
done

exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups -- "$@"
