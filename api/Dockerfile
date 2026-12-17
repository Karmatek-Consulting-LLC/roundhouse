# ---- Stage 1: Build the React frontend ----
# Runs on the build host's own architecture: the output is static JS/CSS, and
# Node crashes (SIGILL) and hangs under QEMU when emulating arm64.
FROM --platform=$BUILDPLATFORM node:22-alpine AS frontend-build

# Optional corp CA: drop a PEM at api/docker/corp-ca.crt before building when
# the build host's egress goes through a TLS-inspecting proxy. The [t] glob
# lets the COPY silently skip when the file is absent (lab / dev case).
COPY api/docker/corp-ca.cr[t] /tmp/build-ca/
RUN if [ -s /tmp/build-ca/corp-ca.crt ]; then \
        apk add --no-cache ca-certificates && \
        cp /tmp/build-ca/corp-ca.crt /usr/local/share/ca-certificates/corp-ca.crt && \
        update-ca-certificates; \
    fi && rm -rf /tmp/build-ca
ENV NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

RUN corepack enable && corepack prepare pnpm@10.33.0 --activate
WORKDIR /build
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml frontend/.npmrc* ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

# ---- Stage 2: Python runtime ----
FROM python:3.12-slim AS runtime

# Optional corp CA - same convention as the frontend stage.
COPY api/docker/corp-ca.cr[t] /tmp/build-ca/
RUN if [ -s /tmp/build-ca/corp-ca.crt ]; then \
        cp /tmp/build-ca/corp-ca.crt /usr/local/share/ca-certificates/corp-ca.crt && \
        cat /tmp/build-ca/corp-ca.crt >> /etc/ssl/certs/ca-certificates.crt && \
        update-ca-certificates; \
    fi && rm -rf /tmp/build-ca
ENV PIP_CERT=/etc/ssl/certs/ca-certificates.crt \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

# Unbuffered stdout/stderr so uvicorn/app logs stream to `docker service logs`
# in real time (previously set per-deployment via the stack file).
ENV PYTHONUNBUFFERED=1

# pg_dump / pg_restore (postgresql-client-16) back the platform backup/restore
# feature and MUST match the postgres:16 server major — Debian's default client
# is too old to dump a v16 server — so we pull client 16 from the PGDG apt repo.
# curl uses the system trust store, which already carries any corp CA injected
# above, so this works behind a TLS-inspecting proxy.
RUN apt-get update && apt-get install -y --no-install-recommends \
        netcat-openbsd \
        tar \
        git \
        libpq5 \
        curl \
        ca-certificates \
        gnupg \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(. /etc/os-release && echo "$VERSION_CODENAME")-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update && apt-get install -y --no-install-recommends postgresql-client-16 \
    && rm -rf /var/lib/apt/lists/*

# ruff is shelled out from PythonFormatter to canonicalize generated server.py.
RUN pip install --no-cache-dir ruff

WORKDIR /app

COPY api/pyproject.toml /app/pyproject.toml
RUN pip install --no-cache-dir .

COPY api/app /app/app
COPY api/alembic /app/alembic
COPY api/alembic.ini /app/alembic.ini
COPY templates /app/templates
COPY --from=frontend-build /build/dist /app/public/frontend

COPY api/docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

# Writable dirs for spec storage + Traefik dynamic config.
RUN mkdir -p /var/lib/roundhouse/servers

EXPOSE 8000

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
