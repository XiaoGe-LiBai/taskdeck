# Multi-stage Dockerfile for TaskDeck v2
# Stage 1 builds the Vite React SPA static bundle; Stage 2 serves /api/* and frontend/dist via FastAPI (single worker).

FROM node:22-bookworm-slim AS frontend-builder

WORKDIR /build/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY frontend/ ./
RUN npm run build


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    TASKDECK_FRONTEND_DIST_DIR=/app/frontend/dist \
    TASKDECK_DATA_DIR=/app/data \
    TASKDECK_DATABASE_URL=sqlite:////app/data/taskdeck.db \
    FORWARDED_ALLOW_IPS=*

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tini \
        tzdata \
        sqlite3 \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r ./backend/requirements.txt

# Copy only explicit backend runtime files (excludes backend/data/.runtime_secret and backend/tests).
COPY backend/pyproject.toml backend/alembic.ini ./backend/
COPY backend/alembic ./backend/alembic
COPY backend/app ./backend/app
COPY --from=frontend-builder /build/frontend/dist ./frontend/dist

RUN printf '%s\n' \
        '#!/bin/sh' \
        'set -eu' \
        'DATA_DIR="${TASKDECK_DATA_DIR:-/app/data}"' \
        'if [ ! -w "$DATA_DIR" ]; then' \
        '    echo "ERROR: $DATA_DIR is not writable by uid=$(id -u) gid=$(id -g) (expected appuser 10001:10001)." >&2' \
        '    echo "Fix host bind-mount permissions with: chown -R 10001:10001 ./data" >&2' \
        '    exit 1' \
        'fi' \
        'cd /app/backend' \
        'alembic upgrade head' \
        'exec uvicorn app.main:app --host 0.0.0.0 --port 13012 --workers 1 --proxy-headers --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}"' \
        > /usr/local/bin/docker-entrypoint.sh \
    && chmod 0755 /usr/local/bin/docker-entrypoint.sh \
    && groupadd -g 10001 appuser \
    && useradd -m -u 10001 -g 10001 -s /bin/bash appuser \
    && mkdir -p /app/data \
    && chown -R 10001:10001 /app

USER 10001:10001
WORKDIR /app/backend

EXPOSE 13012
VOLUME ["/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import sys, urllib.request; r = urllib.request.urlopen('http://127.0.0.1:13012/api/ready', timeout=3); sys.exit(0 if r.status == 200 else 1)"

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/usr/local/bin/docker-entrypoint.sh"]
