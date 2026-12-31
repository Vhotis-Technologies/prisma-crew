# Prisma Car Care — Full-System Deep Test Report

**Date:** 2026-12-05  
**Scope:** prisma-crew, prisma-client, prisma-support (all `master` clones; PR base `staging`)  
**Mode:** Local Postgres + Redis; Daphne (Channels); Celery workers; Redis stream subscribers  
**Safety:** No production hosts, no live Stripe/Places/SMS/FCM. Stripe stubbed via `PRISMA_STRIPE_STUB=1`.  
**Harness:** `tests/e2e/` (start/stop, seed, deep tests). Artifact copy: `/opt/cursor/artifacts/REPORT.md`

## Executive summary

All three backends ran together and talked over local URLs with shared internal keys. A full booking → stub payment webhook → crew job assignment path succeeded when Redis GEO was seeded and `detailer_booking_data` was complete. Several **Critical/High** issues block or weaken the happy path and payment integrity: Stripe `amount` is not bound to the quoted total for standard bookings (negative/undercharge accepted), **cross-customer IDOR on payment/refund/confirm status**, server-built detailer payloads crash on `Decimal` lat/lng (HTTP 500), valet-block malformed UUIDs 500 with DEBUG HTML, and support crew-chat bridge auth errors 500 instead of 401/403.

Unit suites: **crew 26 OK**, **client 34 OK**, **support 17 OK**.

---

## Environment under test

| Service | Port | DB | Notes |
|---------|------|-----|-------|
| prisma-client | 8000 | `prisma_client` | Bookings, Stripe webhook, support APIs |
| prisma-crew | 8001 | `prisma_crew` | Jobs, valet blocks, Places proxy |
| prisma-support | 8002 | `prisma_support` | Staff JWT, BFF proxies, crew chat |
| Postgres 16 / Redis 7 | local | — | Docker unavailable; native services used |

**Cross-service wiring**

- Client → Crew: `DETAILER_APP_URL` + `X-Client-Internal-Key` (`DETAILER_API_SECRET` ≡ crew `CLIENT_SERVER_SECRET`)
- Support → Client/Crew: `X-Support-Internal-Key` (`SUPPORT_INTERNAL_API_KEY`)
- Crew → Support: `SUPPORT_API_URL` + same internal key
- Redis streams: `job_events` (crew `appointment_subscriber`, client `subscribe_redis`)
- Celery queues: `client_queue`, `detailer_queue`, `support_queue`

**Not used:** production domains, live Stripe, Google Places key, real SMS/email/push.

---

## Findings by severity

### Critical

#### C1. Standard checkout does not bind Stripe `amount` to server quote (negative / undercharge accepted)

- **Repo / file / line:** `prisma-client` `server/prisma/main/views/payment.py` ~1643–1729 (`create_payment_sheet`)
- **What happens:** `validate_booking_financials` checks `booking_data.total_amount` vs quote, but for **non-bulk** bookings the Stripe PaymentIntent `amount` is **not** compared to that total. Bulk bookings do compare (`expected_cents`).
- **Reproduce:**

```http
POST /api/v1/payment/create_payment_sheet/
Authorization: Bearer <customer_jwt>
Content-Type: application/json

{
  "booking_data": { "...valid quote fields...", "total_amount": 80.0, ... },
  "booking_reference": "APTNEG1",
  "detailer_booking_data": { "...minimal..." },
  "amount": -100
}
```

Also works with `"amount": 1` (1 cent) while total is €80.

- **Observed:** HTTP **200** + PaymentIntent created (stub).
- **Impact:** Attacker can underpay or send invalid amounts; money loss / accounting corruption. (€0 intentional discount path is separate and should remain allowed when server quote is 0.)
- **Exploitable:** Yes (authenticated customer).
- **Fix:** After financial validation, require `amount == expected_cents` (±2) for all charged paths; reject `amount < 0`; allow `amount == 0` only on intentional free/complimentary branches.

#### C3. Payment status / refund / confirm endpoints are IDOR’d across customers

- **Repo / file / line:** `prisma-client` `server/prisma/main/views/payment.py`
  - `get_refund_status` ~2392–2393 (`BookedAppointment.objects.get(booking_reference=...)` — **no** `user=`)
  - `check_payment_status` ~2566–2593 (same; returns amounts + Stripe PI ids)
  - `confirm_payment_intent` ~2444–2447 (lookup by `payment_intent_id` only)
- **What happens:** Any authenticated customer can read another user’s booking payment/refund state (and PI confirmation) by guessing/knowing `booking_reference` or `payment_intent_id`.
- **Reproduce (verified locally):**

```http
POST /api/v1/payment/check_payment_status/
Authorization: Bearer <customer2_jwt>
{"booking_reference":"APTGOOD13C882"}   # owned by customer1
→ 200 with booking_id, total_amount, stripe_payment_intent_id, payment rows

POST /api/v1/payment/get_refund_status/
Authorization: Bearer <customer2_jwt>
{"booking_reference":"APTGOOD13C882"} → 200

POST /api/v1/payment/confirm_payment_intent/
Authorization: Bearer <customer2_jwt>
{"payment_intent_id":"pi_stub_…"} → 200 confirmed + booking_reference
```

- **Impact:** Cross-account financial/PII disclosure; aids fraud and support social engineering.
- **Exploitable:** Yes (any logged-in customer).
- **Fix:** Scope all three queries to `request.user` (or 404); never return another user’s PI/booking metadata.

#### C2. Server-built `detailer_booking_data` 500s on Decimal lat/lng (normal checkout path)

- **Repo / file / line:** `prisma-client` `server/prisma/main/views/payment.py` `build_detailer_payload_from_booking_data` (~476–577) + `PendingBooking` JSONField save (~1683); models in `main/models/vehicle.py` ~569
- **What happens:** When the client omits `detailer_booking_data`, the server builds it from `Address.latitude`/`longitude` (`Decimal`). Saving `PendingBooking.detailer_booking_data` uses JSON serialization that rejects `Decimal` → `TypeError` → HTTP **500** `{"error":"Object of type Decimal is not JSON serializable"}`.
- **Reproduce:** Authenticated `create_payment_sheet` with valid `booking_data` / `amount: 8000` and **no** `detailer_booking_data`.
- **Impact:** Breaks the intended server-side payload path in production; apps that rely on server build cannot check out.
- **Exploitable:** Production break (not attacker profit, but hard outage for checkout).
- **Fix:** Cast lat/lng (and any Decimals) to `float` before JSONField; or use `DjangoJSONEncoder` consistently; add a regression test that omits `detailer_booking_data`.

---

### High

#### H1. Valet-block `open_block` returns 500 on malformed `detailer_id`

- **Repo / file / line:** `prisma-crew` `server/prisma/main/views/valet_block.py:61`
- **What happens:** `Detailer.objects.filter(pk=detailer_id)` with `detailer_id="not-a-uuid"` raises `ValidationError` → unhandled → **500** (DEBUG HTML traceback when `DEBUG=True`).
- **Reproduce:**

```http
POST /api/v1/valet-blocks/open_block/
X-Client-Internal-Key: <secret>
{"action":"open_block","valet_day_id":"<uuid>","detailer_id":"not-a-uuid",
 "starts_at":"2030-07-01T09:00:00+01:00","ends_at":"2030-07-01T17:00:00+01:00"}
```

- **Impact:** DoS / noisy failures for client/support callers; info leak under DEBUG.
- **Exploitable:** Yes for anyone with the internal key (or if key leaks).
- **Fix:** Validate UUID; return 400. Same for `reassign_block`.

#### H2. DEBUG traceback / filesystem path leak on 500s

- **Repo / file / line:** crew/support settings `DEBUG`; observed on valet-block and crew-chat-bridge
- **What happens:** With `DEBUG=True`, 500 bodies include full Django traceback and paths like `/agent/repos/...`.
- **Reproduce:** Same as H1 or `POST /api/v1/crew-chat-bridge/notify/` without key.
- **Impact:** Information disclosure.
- **Exploitable:** Info leak (must be `DEBUG=False` in staging/prod).
- **Fix:** Force `DEBUG=False` in deployed envs; JSON error handler; never enable browsable DEBUG errors on ASGI edge.

#### H3. Support `crew-chat-bridge` returns 500 instead of 401/403

- **Repo / file / line:** `prisma-support` `server/prisma/main/views/crew_chat.py` ~285–290 (`dispatch` + `validate_internal_key`); `main/util/proxy_helpers.py:16`
- **What happens:** Returning DRF `Response` from `dispatch()` before renderer negotiation → `AssertionError: .accepted_renderer not set on Response` → **500** HTML even for missing/invalid `X-Support-Internal-Key`.
- **Reproduce:** `POST /api/v1/crew-chat-bridge/get_or_create_thread/` with no/wrong key.
- **Impact:** Auth failures look like server bugs; masks intrusion signal; DEBUG leak.
- **Exploitable:** Breaks/ops noise; weakens auth error channel.
- **Fix:** Validate key in `initial()` or a permission class, not by returning `Response` from `dispatch()`.

#### H4. Committed RSA private key (`data/keys.json`)

- **Repo / file / line:** `prisma-client` `data/keys.json:1` (`BEGIN RSA PRIVATE KEY`)
- **What happens:** Private key material is in git (owner intentionally left it).
- **Impact:** If still trusted for signing/TLS/JWT, possession enables forgery.
- **Exploitable:** Depends on current trust of that key.
- **Fix:** Rotate anything that trusted it; keep secrets out of git (report-only; not changed per instructions).

#### H5. Live Stripe publishable key defaults in client web build files

- **Repo / file / line:**
  - `prisma-client` `docker-compose.yml:31` — default `k_live_51S0pCy…` (mangled/`pk_live`-like)
  - `prisma-client` `prisma_web/Dockerfile:9` — **`ARG VITE_STRIPE_PUBLISHABLE_KEY=pk_live_51S0pCy…`** (confirmed `pk_live_`)
- **What happens:** Image/compose defaults bake a live publishable key when env unset.
- **Impact:** Wrong-mode SPA builds; policy/compliance risk.
- **Fix:** Default empty or `pk_test_…` only; require explicit env for live.

#### H6. Incomplete client-supplied `detailer_booking_data` → paid booking refunded as “slot unavailable”

- **Repo / file / line:** client `payment.py` (`detailer_booking_data or build_…`); crew `booking.py:349` (`booking_date`), `:455` (`valet_type`); celery `fulfill_paid_booking_on_detailer`
- **What happens:** Client trusts caller `detailer_booking_data`. Missing `booking_date` / `valet_type` → crew 400 → fulfill outcome `refunded_slot_unavailable` even when the real issue is payload shape. Combined with C2, the safe server-build path is also broken.
- **Reproduce:** Webhook after sheet with incomplete detailer payload; watch client celery: `outcome=refunded_slot_unavailable`.
- **Impact:** False “slot” refunds after payment; support noise; money movement (refund) for validation bugs.
- **Fix:** Always rebuild/merge server payload; validate required crew fields before PI; map crew 400s to accurate error codes (not slot_unavailable).

#### H7. Model/migration drift on crew + client

- **Repo:** crew needs migration `0013_…` (notification type + index renames); client `0115_…` (valet day indexes / venueearning).
- **Impact:** Staging/prod schema can diverge from models after deploy.
- **Fix:** Commit `makemigrations` output on each repo (out of scope for this PR — report only).

#### H8. Crew `profile/get_user_profile` maps to a missing handler

- **Repo / file / line:** `prisma-crew` `server/prisma/main/views/profile.py:32` maps `"get_user_profile": "_get_user_profile"` but **no** `def _get_user_profile` exists.
- **What happens:** Calling the action raises `AttributeError` → typically HTTP 500.
- **Reproduce:** Authenticated `GET/POST /api/v1/profile/get_user_profile/` as a detailer.
- **Impact:** App crash / 500 for a documented profile action.
- **Exploitable:** Production break for that client call path.
- **Fix:** Implement `_get_user_profile` or remove the action map entry; add a unit test.

#### H9. Support staff privileges are flat; bridge can spoof crew `sender_id`

- **Repo / file / line:** `prisma-support` proxies under `main/views/*` (JWT `IsAuthenticated` only); bridge `crew_chat.py` ~363–389 (`sender_id` not tied to `thread.crew_user_id`); WS `crew_chat_consumer.py` ~50–51 (AccessToken without blacklist)
- **What happens:** Any support JWT can cancel bookings / delete customers / mark payouts (no object-level or admin-only gates on most proxies). Bridge with a leaked internal key can post as arbitrary `sender_id`. WS accept may ignore blacklisted access tokens until expiry.
- **Impact:** Insider abuse; key-leak impersonation; logout not immediately killing WS.
- **Exploitable:** Yes for staff JWT / leaked bridge key.
- **Fix:** Role gates on destructive actions; verify bridge `sender_id`; blacklist-check on WS connect.

---

### Medium

#### M1. Missing `/health` on client and crew

- **Repo / file / line:** `prisma-client` / `prisma-crew` `prisma/urls.py` (no health route). Support has `/health`.
- **What happens:** Compose healthchecks call `/health` → **404** (seen in local logs).
- **Impact:** Orchestrator flaps / false unhealthy.
- **Fix:** Add plain-text health views like support.

#### M2. Crew login rate limit behaviour unclear / wrong status

- **Repo / file / line:** `prisma-crew` `main/views/authentication.py` (~43, 5/m)
- **What happens:** Burst failed logins did not consistently yield **429**; sometimes **403** “You do not have permission to perform this action.”
- **Impact:** Weaker or confusing brute-force protection; hard to alert on.
- **Fix:** Ensure ratelimit works under Daphne/Redis cache; return JSON 429 via `rate_limit_json_response`.

#### M3. Crew logs full booking PII via `print`

- **Repo / file / line:** `prisma-crew` `main/views/booking.py:279` `print(f"booking data: {data}")`
- **What happens:** Client name, phone, address, vehicle plate dumped to process logs on every create.
- **Impact:** PII in log aggregators; GDPR risk.
- **Fix:** Remove print; structured log with redaction (`booking_reference` only at INFO).

#### M4. Misleading refund reason when detailer create fails for validation

- Covered under H6; celery logs `refunded_slot_unavailable` for KeyError/`booking_date`/`valet_type` failures.

#### M5. Places proxy unconfigured → 503 (expected here)

- **Repo:** crew `main/views/places.py` — public, rate-limited 120/m. Without `GOOGLE_PLACES_API_KEY`, returns 503 `places_unavailable` (good). Do not ship empty key to prod without monitoring.

---

### Low

#### L1. Firebase `google-services.json` API key prefixes committed

- **Repos:** `prisma-crew/prisma_detailer/google-services.json`, `prisma-support/support-app/google-services.json` (`AIza…`)
- **Impact:** Usual for mobile; ensure GCP API restrictions.
- **Fix:** Restrict by package/bundle + APIs.

#### L2. €0 checkout

- **Not a bug** when discounts zero the total (intentional). Do not “fix” by rejecting amount 0 on complimentary paths — only reject negative / mismatched positive amounts (see C1).

#### L3. Committed `prisma-client/data/database.sqlite`

- **Repo / file:** `prisma-client/data/database.sqlite` (present in clone)
- **Impact:** May contain leftover local data; prefer gitignore + purge history if sensitive.
- **Fix:** Remove from tracking; keep out of releases.

#### L4. Support password-reset validate returns `user_email`

- **Repo / file / line:** `prisma-support` `main/views/password_reset.py` ~130–136
- **Impact:** Token holder learns account email (often acceptable; still note for privacy review).

---

## Cross-service communication

| Path | Auth | Result |
|------|------|--------|
| Client → Crew booking/valet-blocks | `X-Client-Internal-Key` | Bad key rejected; good key works |
| Support → Client `support/bookings/get_bookings_list/` | `X-Support-Internal-Key` | 200 with bookings |
| Support BFF → Client (staff JWT) | Support JWT then proxy key | 200 |
| Crew → Support chat | Internal key | Bridge broken (H3) |
| Redis `job_events` | Shared Redis | Both subscribers connected |
| JWT isolation | Separate `SECRET_KEY`s per service | Customer JWT useless on crew payment; detailer JWT 401 on client payment |

**Detailer GEO:** Assignment requires Redis `detailers:geo`. Fresh DBs have no GEO members until login/`update_location`. Seed harness must call `update_detailer_location`.

---

## Booking and payment flow

**Successful path exercised**

1. Seed catalog, customer, detailer + GEO  
2. `POST /api/v1/payment/create_payment_sheet/` amount **8000** with complete float `detailer_booking_data`  
3. Stub webhook `payment_intent.succeeded` with `Stripe-Signature: t=1,v1=stub`  
4. Celery `fulfill_paid_booking_on_detailer` → crew `create_booking` **201**  
5. Client appointment **confirmed**; crew job **accepted** (`APTGOOD13C882`)  
6. Detailer `PATCH .../appointments/start_appointment/` with `{"id":"<job_uuid>"}` → **200**; other detailer → **404** (IDOR OK)

**Pricing checks**

- Quote near Spire: travel €0; ~30km: travel **€10**; VAT **13.5%** — OK  
- Tip out-of-range rejected — OK  

**Webhook**

- Missing signature → 400  
- Replay after success → idempotent handling (second fulfill `booking_already_cancelled` / already created paths observed)  
- Stub accepts `v1=stub` only in local overlay — must never ship stub to prod  

**Broken paths**

- Omit `detailer_booking_data` → C2 500  
- Negative/undercharge `amount` → C1 200  
- Incomplete detailer payload → refund as slot unavailable (H6)

---

## Logging gaps and sensitive data

| Observation | Suggestion |
|-------------|------------|
| `print` of full booking payload (crew) | Delete; log `booking_reference` + outcome only |
| Fulfill logs `refunded_slot_unavailable` for validation errors | Log crew response body/code; distinct `outcome=detailer_validation_failed` |
| Webhook success before async fulfill finishes | Log correlation `request_id` end-to-end; alert on fulfill ≠ assigned |
| DEBUG HTML 500s | Never in prod; JSON 500 with opaque id |
| Push “no notification token” at INFO | OK; avoid logging tokens if present |
| Auth rate-limit as 403 | Emit explicit `rate_limited=true` JSON 429 |
| Missing audit for internal-key failures on bridge (500) | Fix H3 then audit `invalid_internal_key` |

**Suggested log lines**

1. `payment.amount_mismatch user=%s ref=%s amount=%s expected_cents=%s`  
2. `payment.sheet_created ref=%s pi=%s amount=%s`  
3. `detailer.create_booking ref=%s status=%s error=%s` (no PII)  
4. `valet_block.invalid_detailer_id value_hash=%s`  
5. `support.bridge.auth_failed reason=missing|invalid`

---

## Test-suite results

| Repo | Command | Result |
|------|---------|--------|
| prisma-crew | `python server/run_tests.py` | **OK — 26 tests** |
| prisma-client | `python server/scripts/run_tests.py` (clean env, no inherited `DATABASE_URL`) | **OK — 34 tests** |
| prisma-support | `python scripts/run_tests.py` | **OK — 17 tests** |

Note: running client tests with a leftover `DATABASE_URL` pointing at Postgres caused interactive test-DB prompts / failure. Always use the script’s `PRISMA_TESTING=1` path with a clean env.

Deep harness JSON: `tests/e2e/results/deep_test_results.json`.

---

## What was not fully stressed

- Real Stripe test-mode keys / signed webhooks (stub only)  
- Real Google Places / SMS / FCM / Expo push  
- Photo upload binary limits end-to-end (complete requires 4 images/segment)  
- DST slot edges beyond timezone-aware parsing  
- High concurrency double-booking races (valet double-open → 409 observed)  
- Mobile Expo apps UI  
- Full support proxy matrix / WS blacklist matrix (mapped; spot-checked)

Surface maps from exploration agents informed follow-up probes: [Map client API surface](bc-662ac887-2e3a-57b7-8d42-2f4939ad29dd), [Map crew API surface](bc-074480d0-96dc-56da-9cdf-38e6e3b7e8b9), [Map support API surface](bc-b572d88a-92ae-5d15-ae40-7871fc1076cd).

---

## Harness / PR contents

This PR adds **only**:

- `REPORT.md` (this file)  
- `tests/e2e/**` (local settings overlays, Stripe stub, start/stop, seed, deep test runner, README, results sample)

No application behaviour changes.
