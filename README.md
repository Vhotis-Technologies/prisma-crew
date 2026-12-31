# prisma-crew

The detailer/crew app stack for Prisma Car Care (Expo mobile app + Django backend in `server/`).

## Running tests

Backend tests need no Postgres, Redis, or cloud credentials. They use SQLite in-memory and a fake Redis GEO client.

From the repo root (works on macOS, Linux, and Windows):

```bash
pip install -r server/requirements-dev.txt
make test
```

Or without Make (use `python` or `python3`):

```bash
python3 server/run_tests.py
```

Optional: run a single module:

```bash
python3 server/run_tests.py main.tests.test_redis_geo
```

### Business rules (source of truth)

Canonical pricing/tax values live in `server/prisma/main/utils/business_constants.py`:

- **VAT:** 13.5% (`VAT_RATE = 0.135`)
- **Travel fee:** €10 (`TRAVEL_SURCHARGE_EUR`) when the client is 25–35 km from the Spire of Dublin

### Drive-time gaps

Home-job gaps come from `server/prisma/main/utils/travel.py`. Gap = Google Routes drive time + set-up cushion, rounded up, then clamped. Login still writes phone GPS onto `Detailer.latitude` / `longitude`. The first job of the day is measured from `home_address`, `home_latitude`, and `home_longitude`.

| Setting | Default |
| --- | --- |
| `GOOGLE_ROUTES_API_KEY` | empty; falls back to `GOOGLE_PLACES_API_KEY` |
| `DRIVE_TIME_GAPS_ENABLED` | `true` (`false` restores the old fixed 30-minute gap) |
| `DRIVE_TIME_CUSHION_MINUTES` | `5` |
| `DRIVE_TIME_ROUND_TO_MINUTES` | `5` |
| `DRIVE_TIME_MIN_MINUTES` | `15` |
| `DRIVE_TIME_MAX_MINUTES` | `120` |
| `DRIVE_TIME_FALLBACK_MINUTES` | `30` |
| `DRIVE_TIME_TIMEOUT_SECONDS` | `4` |
| `DRIVE_TIME_CACHE_TTL_SECONDS` | `3600` |
| `SLOT_STEP_MINUTES` | `15` |
