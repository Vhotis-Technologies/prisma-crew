#!/usr/bin/env bash
# Start local Prisma stack: client:8000, crew:8001, support:8002 + celery + redis subscribers.
# Requires local Postgres + Redis. Uses stub Stripe / empty Places. Never points at production.
set -euo pipefail

ROOT_CREW="${ROOT_CREW:-/agent/repos/prisma-crew}"
ROOT_CLIENT="${ROOT_CLIENT:-/agent/repos/prisma-client}"
ROOT_SUPPORT="${ROOT_SUPPORT:-/agent/repos/prisma-support}"
LOCAL="${LOCAL_ROOT:-/agent/repos/prisma-local}"
E2E_PY="$ROOT_CREW/tests/e2e"
LOG="$LOCAL/logs"
PID="$LOCAL/pids"
mkdir -p "$LOG" "$PID" "$LOCAL/media"/{crew,client,support}

load_env() {
  local file="$1"
  set -a
  # shellcheck disable=SC1090
  source "$file"
  set +a
}

start_one() {
  local name="$1"
  local venv="$2"
  local workdir="$3"
  local py_extra="$4"
  local envfile="$5"
  local cmd="$6"
  local logfile="$LOG/${name}.log"

  if [[ -f "$PID/$name.pid" ]] && kill -0 "$(cat "$PID/$name.pid")" 2>/dev/null; then
    echo "[skip] $name already running pid=$(cat "$PID/$name.pid")"
    return 0
  fi

  (
    load_env "$envfile"
    export PYTHONPATH="${py_extra}:${E2E_PY}${PYTHONPATH:+:$PYTHONPATH}"
    cd "$workdir"
    # shellcheck disable=SC2086
    nohup "$venv" -u $cmd >"$logfile" 2>&1 &
    echo $! >"$PID/$name.pid"
  )
  echo "[start] $name pid=$(cat "$PID/$name.pid") log=$logfile"
}

echo "=== Migrating databases ==="
(
  load_env "$LOCAL/env/crew.env"
  export PYTHONPATH="$ROOT_CREW/server/prisma:$E2E_PY"
  cd "$ROOT_CREW/server/prisma"
  "$LOCAL/venvs/crew/bin/python" manage.py migrate --noinput
)
(
  load_env "$LOCAL/env/client.env"
  export PYTHONPATH="$ROOT_CLIENT/server/prisma:$E2E_PY"
  cd "$ROOT_CLIENT/server/prisma"
  "$LOCAL/venvs/client/bin/python" manage.py migrate --noinput
)
(
  load_env "$LOCAL/env/support.env"
  export PYTHONPATH="$ROOT_SUPPORT/server/prisma:$E2E_PY"
  cd "$ROOT_SUPPORT/server/prisma"
  "$LOCAL/venvs/support/bin/python" manage.py migrate --noinput
)

echo "=== Starting ASGI servers (daphne) ==="
start_one crew_api "$LOCAL/venvs/crew/bin/python" "$ROOT_CREW/server/prisma" \
  "$ROOT_CREW/server/prisma" "$LOCAL/env/crew.env" \
  "-m daphne -b 127.0.0.1 -p 8001 prisma.asgi:application"

start_one client_api "$LOCAL/venvs/client/bin/python" "$ROOT_CLIENT/server/prisma" \
  "$ROOT_CLIENT/server/prisma" "$LOCAL/env/client.env" \
  "-m daphne -b 127.0.0.1 -p 8000 prisma.asgi:application"

start_one support_api "$LOCAL/venvs/support/bin/python" "$ROOT_SUPPORT/server/prisma" \
  "$ROOT_SUPPORT/server/prisma" "$LOCAL/env/support.env" \
  "-m daphne -b 127.0.0.1 -p 8002 prisma.asgi:application"

echo "=== Starting Celery workers ==="
start_one crew_celery "$LOCAL/venvs/crew/bin/python" "$ROOT_CREW/server/prisma" \
  "$ROOT_CREW/server/prisma" "$LOCAL/env/crew.env" \
  "-m celery -A prisma.celery worker --loglevel=info -Q detailer_queue --concurrency=1"

start_one client_celery "$LOCAL/venvs/client/bin/python" "$ROOT_CLIENT/server/prisma" \
  "$ROOT_CLIENT/server/prisma" "$LOCAL/env/client.env" \
  "-m celery -A prisma.celery worker --loglevel=info -Q client_queue --concurrency=1"

start_one support_celery "$LOCAL/venvs/support/bin/python" "$ROOT_SUPPORT/server/prisma" \
  "$ROOT_SUPPORT/server/prisma" "$LOCAL/env/support.env" \
  "-m celery -A prisma.celery worker --loglevel=info --concurrency=1"

echo "=== Starting Redis stream subscribers ==="
start_one crew_appt_sub "$LOCAL/venvs/crew/bin/python" "$ROOT_CREW/server/prisma" \
  "$ROOT_CREW/server/prisma" "$LOCAL/env/crew.env" \
  "manage.py appointment_subscriber"

start_one client_job_sub "$LOCAL/venvs/client/bin/python" "$ROOT_CLIENT/server/prisma" \
  "$ROOT_CLIENT/server/prisma" "$LOCAL/env/client.env" \
  "manage.py subscribe_redis"

echo "=== Waiting for health ==="
for port in 8000 8001 8002; do
  for i in $(seq 1 40); do
    if curl -sf "http://127.0.0.1:${port}/health" >/dev/null 2>&1 || \
       curl -sf "http://127.0.0.1:${port}/" >/dev/null 2>&1 || \
       curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:${port}/" | grep -qE '^[2345]'; then
      echo "[ok] port $port responding"
      break
    fi
    if [[ $i -eq 40 ]]; then
      echo "[warn] port $port not healthy yet — check $LOG"
    fi
    sleep 0.5
  done
done

echo "Stack start attempted. Logs in $LOG"
