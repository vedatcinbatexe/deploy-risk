# DeployRisk

Pre-deployment risk analysis for database patches. DeployRisk checks that a hand-prepared SQL patch is **exactly what was tested**, that it **will run on production**, and whether **test/prod drift** means test results won't carry over to prod.

- Architecture: [ARCHITECTURE.md](ARCHITECTURE.md)
- Roadmap to the MVP: [ROADMAP.md](ROADMAP.md)
- Demo dataset and expected findings: [demo/EXPECTED.md](demo/EXPECTED.md)

> Status: Phase A in progress. The project skeleton and demo dataset are ready, and the analysis engine is next.

## Quickstart

Requirements: Docker, Python 3.12, make.

```bash
make install        # .venv with the core package and dev tools
make up             # pg-test :54321, pg-prod :54322, app-db :54320
make seed           # load the demo dataset
make check          # lint + type check + tests
```

Talk to a database through the CLI, locally or in Docker:

```bash
.venv/bin/deployrisk ping --dsn postgresql://deployrisk_ro:deployrisk_ro@localhost:54321/app
docker compose run --rm core ping --dsn postgresql://deployrisk_ro:deployrisk_ro@pg-test:5432/app
```

`make help` lists every command. `make reset` deletes all local database data.

## Repository layout

| Path | What |
|---|---|
| `core/` | Python package `deployrisk`: engine, connectors, CLI (with its own `Dockerfile`) |
| `demo/` | Demo environments (base, test-only and prod-only changes) and the good and flawed patches |
| `docker/` | Init scripts for the local Postgres containers |
| `docker-compose.yml` | Local stack |

## Safety

DeployRisk only reads customer environments. It connects with a read-only role, and every session is forced read-only. Only schema and source metadata is read, never data rows.
