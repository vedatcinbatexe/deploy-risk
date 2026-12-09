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
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --system --gid 10001 deployrisk \
 && useradd --system --uid 10001 --gid deployrisk --home-dir /work --no-create-home deployrisk

COPY --from=build /dist/*.whl /tmp/
RUN pip install /tmp/*.whl && rm -f /tmp/*.whl

WORKDIR /work
USER deployrisk
ENTRYPOINT ["deployrisk"]
CMD ["--help"]
