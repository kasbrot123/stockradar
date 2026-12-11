FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    STOCKRADAR_DB=/data/stockradar.db \
    STOCKRADAR_LEGACY_JSON=/data/aktien_config.json \
    XDG_CACHE_HOME=/data/cache \
    STOCKRADAR_HOST=0.0.0.0 \
    STOCKRADAR_PORT=8080

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY stockradar.py .
COPY radar ./radar

# Run as an unprivileged user; /data holds the database and is meant to be a volume.
RUN useradd --system --uid 1000 --home-dir /app stockradar \
    && mkdir /data && chown stockradar /data
USER stockradar
VOLUME /data

EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"

CMD ["python", "stockradar.py"]
