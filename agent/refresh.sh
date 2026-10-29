#!/bin/bash
# Weekly refresh: hard signals → briefs (only with a search key) → rebuild pages.
# Run by the launchd job in agent/com.builtatberkeley.refresh.plist, or by hand:
#   bash agent/refresh.sh
# Put BRAVE_API_KEY=... in a .env file at the repo root (gitignored) to also
# re-run the briefs; without a key they are skipped (DuckDuckGo throttles).
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p data
LOG="data/refresh.log"
PY="${PYTHON:-/Library/Frameworks/Python.framework/Versions/3.9/bin/python3}"
[ -x "$PY" ] || PY="$(command -v python3)"
[ -f .env ] && set -a && . ./.env && set +a

{
  echo "=== refresh $(date -u +%FT%TZ)"
  "$PY" agent/signals.py
  "$PY" agent/campus.py          # re-checks every tracked hackathon repo's last push
  "$PY" agent/watchlist.py       # writes this month's builders-to-watch note once
  if [ -n "${BRAVE_API_KEY:-}${SERPAPI_KEY:-}" ]; then
    "$PY" agent/brief.py --all
  else
    echo "[refresh] no BRAVE_API_KEY / SERPAPI_KEY in .env — briefs skipped"
  fi
  "$PY" agent/landing.py
  echo "=== done $(date -u +%FT%TZ)"
} >>"$LOG" 2>&1
