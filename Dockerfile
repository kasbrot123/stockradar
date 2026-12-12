FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    STOCKRADAR_DB=/data/stockradar.db \
    STOCKRADAR_LEGACY_JSON=/data/aktien_config.json \
    XDG_CACHE_HOME=/data/cache \
    STOCKRADAR_HOST=0.0.0.0 \
    STOCKRADAR_PORT=7337

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY stockradar.py .
COPY radar ./radar
COPY docker-entrypoint.sh /docker-entrypoint.sh

# Set by the GitHub workflow; shown on the settings page. Kept late so a new
# version number does not invalidate the cached layers above.
ARG VERSION=dev
ENV STOCKRADAR_VERSION=$VERSION

# /data holds database and cache. The entrypoint makes it writable and then
# drops root: the app runs as PUID:PGID (default 1000:1000).
VOLUME /data
EXPOSE 7337

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('STOCKRADAR_PORT', '7337'), timeout=4)"

ENTRYPOINT ["/bin/sh", "/docker-entrypoint.sh"]
CMD ["python", "stockradar.py"]
