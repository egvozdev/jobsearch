#!/usr/bin/env bash
# Wrapper for cron / systemd. Put extra CLI flags after the script name, e.g.:
#   scripts/run.sh --dry-run
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

mkdir -p logs data
export PYTHONIOENCODING=utf-8

exec "$ROOT/.venv/bin/python" -m jobsearch run "$@" >> "$ROOT/logs/jobsearch.log" 2>&1
