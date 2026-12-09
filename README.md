# DeployRisk

Pre-deployment risk analysis for releases that span **application code, database and configuration**. DeployRisk checks that what's going to prod is **exactly what was tested**, that it **will run on production**, and whether **test/prod drift** means test results won't carry over to prod.

Inputs: a release git ref (code; TypeScript/React/Next.js analyzed in depth first) and/or a hand-prepared SQL patch (PostgreSQL first), plus each environment's deployed git ref, database and config.

- Architecture: [ARCHITECTURE.md](ARCHITECTURE.md)
- Roadmap to the MVP: [ROADMAP.md](ROADMAP.md)
- Demo dataset and expected findings: [demo/EXPECTED.md](demo/EXPECTED.md)

> Status: Phase A in progress. The project skeleton and the demo (databases + a Next.js app with git history) are ready; the analysis engine is next.

## Quickstart

Requirements: Docker, Python 3.12, make.

```bash
make install        # .venv with the core package and dev tools
make up             # pg-test :54321, pg-prod :54322, pg-shadow :54323, app-db :54320
make seed           # load the demo databases and build the demo app repo
make check          # lint + type check + tests
```

Talk to a database through the CLI, locally or in Docker:

```bash
.venv/bin/deployrisk ping --dsn postgresql://deployrisk_ro:deployrisk_ro@localhost:54321/app
docker compose run --rm core ping --dsn postgresql://deployrisk_ro:deployrisk_ro@pg-test:5432/app
```

Analyze the demo releases (the expected results are in [demo/EXPECTED.md](demo/EXPECTED.md)):

```bash
make demo           # writes demo/.generated/report-good.md and report-flawed.md
```

On your own project, write a `deployrisk.yml` (see [demo/deployrisk.yml](demo/deployrisk.yml)) and run:

```bash
deployrisk analyze --release-ref release/142 --sql-patch patches/release-142 --fail-on high
deployrisk analyze ... --format json --out report.json    # or md (default), junit
deployrisk analyze ... --coverage coverage/lcov.info      # Test Impact: what the tests ran
deployrisk snapshot --env prod --out prod-baseline.json   # after a deployment: the next baseline
```

Exit codes: `0` below `--fail-on`, `1` at or above it, `2` when an input can't be read.

### On pull requests (GitHub Actions)

The repository is also a GitHub Action. It analyzes the PR head (and the SQL patch the PR changes), keeps one up-to-date report comment on the PR, annotates the changed files and fails the check at `fail-on`. See [examples/github/deployrisk.yml](examples/github/deployrisk.yml):

```yaml
- uses: vedatcinbatexe/deploy-risk@main
  with:
    patch-root: db/patches
    coverage: coverage/lcov.info   # from your `vitest run --coverage` step
    fail-on: blocker
    warn-on: high
```

`make help` lists every command. `make reset` deletes all local database data.

## Repository layout

| Path | What |
|---|---|
| `core/` | Python package `deployrisk`: engine, connectors, CLI (with its own `Dockerfile`) |
| `demo/` | Demo: DB environments and SQL patches, the `loyalty-web` Next.js app as git overlays (`demo/app/`), per-environment configs, `deployrisk.yml`, and `EXPECTED.md` |
| `docker/` | Init scripts for the local Postgres containers |
| `docker-compose.yml` | Local stack |

## Safety

DeployRisk only reads customer environments. It connects to databases with a read-only role, and every session is forced read-only. Only schema and source metadata is read, never data rows. Repositories are read from a local clone, and config values are hashed, never stored or shown.

## License

[MIT](LICENSE)
