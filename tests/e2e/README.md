# Prisma local deep-test harness

Reusable scripts to stand up **crew + client + support** on one VM with local Postgres/Redis, stub Stripe, filesystem media, and no production hosts or live keys.

## Layout

| Path | Purpose |
|------|---------|
| `e2e_local_settings/` | Django settings overlays (filesystem storage + Stripe stub) |
| `scripts/start_stack.sh` | Migrate + start Daphne, Celery, Redis stream subscribers |
| `scripts/stop_stack.sh` | Stop processes started by the harness |
| `scripts/seed_data.py` | Seed customers, detailers, support staff |
| `scripts/seed_and_deep_test.py` | HTTP deep tests + findings JSON |
| `results/` | Machine-readable run output |

## Prerequisites

- Postgres + Redis on localhost
- Python venvs with each repo’s `server/requirements.txt`
- Sibling clones: `prisma-client`, `prisma-support` next to `prisma-crew`
- Env files under `/agent/repos/prisma-local/env/` (or adapt paths in the scripts)

## Safety

- Never set production URLs (`*.prismavalet.com`) or live Stripe/Places/SMS keys.
- Set `PRISMA_STRIPE_STUB=1` and stub webhook header `Stripe-Signature: t=1,v1=stub`.
- Detailers must be GEO-indexed in Redis (`update_detailer_location`) before booking assignment works.

## Quick run

```bash
./tests/e2e/scripts/start_stack.sh
# seed + deep test
export CLIENT_API_URL=http://127.0.0.1:8000 DETAILER_APP_URL=http://127.0.0.1:8001 SUPPORT_API_URL=http://127.0.0.1:8002
# plus shared internal secrets matching the three env files
python tests/e2e/scripts/seed_and_deep_test.py
```

See root `REPORT.md` for findings from the investigation run.
