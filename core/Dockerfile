# syntax=docker/dockerfile:1.7
# DeployRisk core: engine + connectors + CLI.
#   docker compose run --rm core ping --dsn "$DSN"

# ---- build stage: produce a wheel -------------------------------------------
FROM python:3.12.8-slim-bookworm AS build
WORKDIR /src
RUN pip install --no-cache-dir --upgrade pip build
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m build --wheel --outdir /dist

# ---- runtime stage ------------------------------------------------------------
FROM python:3.12.8-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # repositories are mounted from the host, owned by another uid: git must still read them
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=*

# git for the code connector (read-only plumbing commands).
# pg_dump for the shadow database. It must be at least prod's major version, and
# Debian's own client is older, so it comes from the PostgreSQL apt repository.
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
RUN pip install /tmp/*.whl && rm -f /tmp/*.whl

WORKDIR /work
USER deployrisk
ENTRYPOINT ["deployrisk"]
CMD ["--help"]
