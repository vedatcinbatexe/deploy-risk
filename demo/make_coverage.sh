#!/usr/bin/env bash
# Runs the demo app's Vitest suite with coverage at each release ref and writes
# demo/coverage/<scenario>.lcov, the evidence `make demo` gives Test Impact.
#
# The lcov files are committed so `make demo` needs neither Node nor the network;
# re-run this after changing the demo app's sources or tests:
#
#   ./make_app_repo.sh && ./make_coverage.sh
#
# Needs Node 20+ and npm (the first run installs Vitest into demo/.generated/node).
set -euo pipefail

DEMO_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO="$DEMO_DIR/.generated/loyalty-web"
NODE_DIR="$DEMO_DIR/.generated/node"
OUT="$DEMO_DIR/coverage"
[ -d "$REPO/.git" ] || { echo "run ./make_app_repo.sh first" >&2; exit 2; }

# One install for every ref: the release's package.json lists every dependency.
if [ ! -d "$NODE_DIR/node_modules/vitest" ]; then
  mkdir -p "$NODE_DIR"
  git -C "$REPO" show release/142:package.json > "$NODE_DIR/package.json"
  (cd "$NODE_DIR" && npm install --no-package-lock --no-audit --no-fund --loglevel=error)
fi

mkdir -p "$OUT"
for scenario in good flawed; do
  ref=release/142; [ "$scenario" = flawed ] && ref=release/142-flawed
  work="$DEMO_DIR/.generated/coverage-$scenario"
  rm -rf "$work" && mkdir -p "$work"
  git -C "$REPO" archive "$ref" | tar -x -C "$work"
  ln -s "$NODE_DIR/node_modules" "$work/node_modules"
  # A failing suite still writes coverage (reportOnFailure); the flawed release's does fail.
  (cd "$work" && ./node_modules/.bin/vitest run --coverage) || echo "($scenario: some tests failed)"
  sed "s#^SF:$work/#SF:#" "$work/coverage/lcov.info" > "$OUT/$scenario.lcov"
  echo "wrote coverage/$scenario.lcov ($(grep -c '^SF:' "$OUT/$scenario.lcov") files)"
done
