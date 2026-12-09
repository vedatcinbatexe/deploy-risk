# syntax=docker/dockerfile:1.7
# DeployRisk API service and analysis worker: one image, two commands.
#   docker compose up -d api worker
# Built from the repository root (it needs core/ too):
#   docker build -f api/Dockerfile .

# ---- build stage: wheels for core and api ------------------------------------
FROM python:3.12.8-slim-bookworm AS build
WORKDIR /src
RUN pip install --no-cache-dir --upgrade pip build
COPY core/pyproject.toml core/README.md ./core/
COPY core/src ./core/src
COPY api/pyproject.toml ./api/
COPY api/src ./api/src
RUN python -m build --wheel --outdir /dist ./core \
 && python -m build --wheel --outdir /dist ./api

# ---- runtime stage --------------------------------------------------------------
FROM python:3.12.8-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # repositories are mounted from the host, owned by another uid: git must still read them
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=* \
    DEPLOYRISK_WORKSPACE=/work

# The worker runs analyses: git for the code connector, pg_dump (prod's major
# version, from the PostgreSQL apt repository) for the shadow database.
ARG PG_MAJOR=16
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
      https://www.postgresql.org/media/keys/ACCC4CF8.asc \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends git "postgresql-client-${PG_MAJOR}" \
 && apt-get purge -y curl && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

RUN groupadd --system --gid 10001 deployrisk \
 && useradd --system --uid 10001 --gid deployrisk --home-dir /work --no-create-home deployrisk

COPY --from=build /dist/*.whl /tmp/
RUN pip install /tmp/deployrisk-*.whl /tmp/deployrisk_api-*.whl && rm -f /tmp/*.whl

WORKDIR /work
USER deployrisk
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
ENTRYPOINT ["deployrisk-api"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]
