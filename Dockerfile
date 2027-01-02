FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 NEXUS_DB=/var/lib/nexus/gateway.sqlite3
WORKDIR /app
COPY requirements-live.lock ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements-live.lock \
    && python -m pip check \
    && mkdir -p /var/lib/nexus && chown 10001:10001 /var/lib/nexus && chmod 700 /var/lib/nexus
COPY nexus_live.py nexus_router.py nexus_provider.py nexus_store.py nexus_telemetry.py ./
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/ready', timeout=4).close()"]
CMD ["python", "-m", "uvicorn", "nexus_live:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers", "--limit-concurrency", "128", "--timeout-graceful-shutdown", "60"]
