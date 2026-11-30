# Image épinglée (LTR). Ne jamais utiliser `latest` (CLAUDE.md §7).
ARG QGIS_IMAGE=qgis/qgis:3.40.8
FROM ${QGIS_IMAGE}

ENV QT_QPA_PLATFORM=offscreen \
    QGIS_PREFIX_PATH=/usr \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    QGIS_CUSTOM_CONFIG_PATH=/state/qgis \
    ALGORITHMS_DIR=/algorithms \
    RESULTS_DIR=/results \
    STATE_DIR=/state \
    BACKEND=qgis \
    PUID=10001 \
    PGID=10001

# p7zip-full : commande `7z`, appelée par des scripts Processing publiés.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3-venv python3-pip tzdata p7zip-full \
    && rm -rf /var/lib/apt/lists/*

# venv avec accès aux paquets système : PyQGIS reste importable.
RUN python3 -m venv --system-site-packages /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

WORKDIR /srv
COPY pyproject.toml ./
COPY app ./app
RUN pip install --no-cache-dir .

COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh \
    && command -v setpriv \
    && useradd --create-home --uid 10001 qps \
    && mkdir -p /algorithms/models /algorithms/scripts /data /results /state \
    && chown -R qps:qps /algorithms /results /state

# Pas d'instruction USER : l'entrypoint démarre en root puis bascule vers PUID:PGID (10001 par défaut).
# PUID=0 conserve root (Docker rootless).
VOLUME ["/algorithms", "/data", "/results", "/state"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status==200 else 1)"

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
