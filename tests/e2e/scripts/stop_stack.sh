#!/usr/bin/env bash
set -euo pipefail
PID_DIR="${LOCAL_ROOT:-/agent/repos/prisma-local}/pids"
if [[ ! -d "$PID_DIR" ]]; then exit 0; fi
for f in "$PID_DIR"/*.pid; do
  [[ -f "$f" ]] || continue
  pid=$(cat "$f")
  name=$(basename "$f" .pid)
  if kill -0 "$pid" 2>/dev/null; then
    kill "$pid" 2>/dev/null || true
    sleep 0.2
    kill -9 "$pid" 2>/dev/null || true
    echo "[stop] $name ($pid)"
  fi
  rm -f "$f"
done
