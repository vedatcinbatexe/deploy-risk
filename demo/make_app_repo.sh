#!/usr/bin/env bash
# Builds the demo application repository `loyalty-web` from the overlays in
# demo/app/ into demo/.generated/loyalty-web (git-ignored).
#
# The result is deterministic: fixed authors, fixed dates and an isolated git
# config, so commit SHAs are the same on every machine.
#
#   v1.4.0 ──┬── H1 (hotfix INC-5521) ─────────────────────────── env/prod
#            │                        └── R1' ── R2' ──────────── release/142          (correct)
#            ├── R1 ── R2 (feature/RELEASE-142) ─┐
#            ├── W1 (feature/LOY-977, WIP) ──────┼─ merges ────── env/test             (what QA tested)
#            ├── W2 (feature/RPT-310, WIP) ──────┘
#            └── R2'' ── F1 ───────────────────────────────────── release/142-flawed   (bad cherry-pick)
set -euo pipefail

DEMO_DIR="$(cd "$(dirname "$0")" && pwd)"
OVERLAYS="$DEMO_DIR/app"
REPO="${1:-$DEMO_DIR/.generated/loyalty-web}"

# Isolate from the user's git config (hooks, signing, templates, default branch).
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_COMMITTER_NAME="Release Bot" GIT_COMMITTER_EMAIL="release-bot@example.test"
TICK=0
next_date() { TICK=$((TICK + 1)); printf '2026-11-%02dT10:00:00+03:00' "$TICK"; }

g() { git -C "$REPO" -c commit.gpgsign=false -c tag.gpgsign=false "$@"; }

as() {  # as <name> <email>: set the author for the next commit
  export GIT_AUTHOR_NAME="$1" GIT_AUTHOR_EMAIL="$2"
}

apply_and_commit() {  # apply_and_commit <overlay> <message>
  cp -R "$OVERLAYS/$1/." "$REPO/"
  g add -A
  local d; d=$(next_date)
  GIT_AUTHOR_DATE="$d" GIT_COMMITTER_DATE="$d" g commit -q -m "$2"
}

merge() {  # merge <branch> <message>
  local d; d=$(next_date)
  GIT_AUTHOR_DATE="$d" GIT_COMMITTER_DATE="$d" g merge -q --no-ff "$1" -m "$2"
}

cherry_pick() {  # cherry_pick <commit>
  local d; d=$(next_date)
  GIT_COMMITTER_DATE="$d" g cherry-pick -x "$1" >/dev/null
}

rm -rf "$REPO"
mkdir -p "$REPO"
git init -q -b main "$REPO"

# --- v1.4.0: what is in prod at the last release ------------------------------
as "Dev Ayse" "ayse@example.test"
apply_and_commit 00-base-v1.4.0 "Release 1.4.0"
g tag v1.4.0

# --- env/prod: v1.4.0 + a hotfix applied directly in prod ----------------------
g switch -q -c env/prod v1.4.0
as "Ops Mert" "mert@example.test"
apply_and_commit 10-hotfix-INC-5521 "INC-5521: reject non-positive transaction amounts (hotfix)"

# --- the release, developed on a feature branch -------------------------------
g switch -q -c feature/RELEASE-142 v1.4.0
as "Dev Ayse" "ayse@example.test"
apply_and_commit 20-release-142-cap-ui "RELEASE-142: show campaign bonus cap"
R1=$(g rev-parse HEAD)
apply_and_commit 21-release-142-points "RELEASE-142: cap in points preview, expiring points API"
R2=$(g rev-parse HEAD)

# --- unreleased work in progress ----------------------------------------------
g switch -q -c feature/LOY-977 v1.4.0
as "Dev Can" "can@example.test"
apply_and_commit 30-wip-LOY-977-tier-promo "LOY-977 (WIP): December tier promo label"

g switch -q -c feature/RPT-310 v1.4.0
as "Dev Elif" "elif@example.test"
apply_and_commit 31-wip-RPT-310-reports "RPT-310 (WIP): transaction count in daily report"

# --- env/test: what QA tested (release + WIP, but not the prod hotfix) --------
g switch -q -c env/test v1.4.0
as "Release Bot" "release-bot@example.test"
merge feature/RELEASE-142 "Deploy feature/RELEASE-142 to test"
merge feature/LOY-977 "Deploy feature/LOY-977 to test"
merge feature/RPT-310 "Deploy feature/RPT-310 to test"

# --- release/142: correct release, cut from prod -------------------------------
g switch -q -c release/142 env/prod
cherry_pick "$R1"
cherry_pick "$R2"

# --- release/142-flawed: cut from the old tag, R1 forgotten, edited after QA ---
g switch -q -c release/142-flawed v1.4.0
cherry_pick "$R2"
as "Dev Ayse" "ayse@example.test"
apply_and_commit 40-flawed-after-qa "Expiring points: add grace period"

g switch -q main
echo "✓ loyalty-web built at $REPO"
g log --oneline --graph --all --decorate | sed 's/^/  /'
