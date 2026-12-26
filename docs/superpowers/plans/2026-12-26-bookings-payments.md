# Bookings and Payments Implementation Plan (group 5 of 8)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A signed-in visitor gets a price, books seats that are really held, pays on a hosted checkout, and sees the booking as paid only after the provider has proved it.

**Architecture:** One new module, `bookings`, holds quotes, bookings and payments, because they refer to each other (like `catalog`). It changes seat counts only through a new catalog service, in the same transaction and under the departure's row lock. The payment provider sits behind a small adapter; a test provider runs as its own development-only program and sends real signed webhooks. Built in three parts, each reviewed and merged by itself.

**Tech Stack:** FastAPI, SQLAlchemy 2.1 async, PostgreSQL, SAQ, httpx. No new dependency.

**Spec:** `docs/api/openapi.yaml` (`/bookings*`, `/payments*`); `docs/api/backend-security-requirements.md` BK, PY, AC-01, AC-03, AC-10, CI-10, RL-06, §14, §15; `docs/api/frontend-security-requirements.md` §11; `docs/architecture/auth-and-admin.md` §6.5, §7, §14.

## Decisions needed before work starts

| # | Question | Recommendation |
| --- | --- | --- |
| Q1 | **How long are seats held?** Our BK-03 says until the quote expires. The frontend's notes and test backend say 15 minutes longer. | **Quote expiry plus 15 minutes.** With BK-03 as written, someone who books in minute 14 has one minute to pay. I would correct BK-03. |
| Q2 | **Money arrives after the hold has ended** (or a second checkout for the same booking is paid too). | **The booking stays as it is; the money is recorded and must be refunded.** The payment becomes `succeeded`, and the superadmins and the visitor get an email. The alternative, reviving the booking if seats are still free, needs a new row in your approved status table. |
| Q3 | **One visitor blocks many seats without paying.** The approved limit (10 bookings an hour) still allows it. | **At most 3 unpaid bookings per visitor at a time.** The fourth gets 429 with the time until the first hold ends. The contract already allows 429 here. |
| Q4 | **A visitor deletes their account.** The approved rule keeps bookings for accounting. The contract has no "not now" answer, so deletion always succeeds. | **Unpaid bookings are cancelled and their seats released. Bookings that never received money lose the lead traveller's details and note. Paid ones keep them,** because the trip and the accounts need them. |
| Q5 | **Sample bookings.** You asked me to load the frontend's test bookings, but it has none: its test backend starts with an empty list. | **I write 8 sample bookings with payments and 2 invented visitors** (`@example.com`), one per status except `pending_payment`, which would expire within minutes. They use seats already counted as booked, so the seats left on the site do not change. The visitors have no known password; "forgot password" sets one through Mailpit. |
| Q6 | **Paying during local development.** With `API_MODE=http` the frontend follows only `https` addresses on a listed host name, without a port. Its own test page is switched off. | **A development-only test provider at `https://checkout.localhost`,** started by compose, refused in production. It uses a self-signed certificate, so the browser warns once. It needs port 443 free on your machine. |
| Q7 | **Refreshing seat counts on public pages** (CI-10, approved earlier). The frontend has no address that receives this call yet; its package, destination and guide pages can be up to an hour old. | **Build our side, switched off until its address is set.** The appendix describes what the frontend needs. Booking itself always uses live seats. |
| Q8 | **Emails.** The confirmation page promises "We will email you". | **Two now:** payment received (visitor), refund needed (visitor and superadmins). Confirmed, declined and cancelled emails come with group 6, where the owner takes those decisions. |

**Still yours, and not needed now:** which real provider to use. Until one is chosen and its adapter written, the backend refuses to start in production, as already agreed (PY-09).

**Left for group 6:** changing a booking's status as admin (BK-07), the admin lists of bookings, payments and visitors, `bookingCount`, and telling the admin which bookings of a cancelled date need a refund.

## Frontend impact

- **None in code.** Settings only: `PAYMENT_CHECKOUT_HOSTS=checkout.localhost` for development. The refresh in Q7 is optional.
- One proposed addition to the contract: `POST /bookings` answers **404** when the quote is unknown or someone else's, or the package is no longer published. The frontend already handles it. I add it to `openapi.yaml` only if you approve this plan.
- An invalid booking number in an address gets 404, like an unknown one. AC-10 says 422, but the contract lists no 422 on those paths.

## Global Constraints

- One commit per task; `make check`, `make audit` and `make secrets` pass before each, and the integration tests also on PostgreSQL 18. Push only when asked. The frontend repository is never edited.
- Test first, on real PostgreSQL and Redis. No test touches the development database.
- Requests never carry a price, total, amount, currency, status or visitor id: 422.
- Someone else's booking gets exactly the 404 of an unknown number, on every endpoint.
- Money is integer minor units plus currency, never converted. `total = price per person × people`, from the package at quote time.
- Quote: 15 minutes. Checkout: 15 minutes, never past the hold. Idempotency keys: 24 hours, per visitor and operation.
- Limits per visitor and hour: 30 quotes, 10 bookings, 10 payments. Payment returns: 60 per IP and hour (my number; D1 sets none).
- **Lock order everywhere: visitor, departure, booking, payment.** No database transaction stays open during a call to the provider.
- Only the statuses and moves of BK-06. Every status change writes one audit entry in the same transaction, without personal data.
- No card data. Logs and tables never hold a full provider payload or a signature.
- IDs are made by the application. Nothing needs PostgreSQL 18.

## Review Focus

1. Two visitors take the last seats at the same moment → one gets them, the other `sold_out` or `not_enough_seats`; the counts stay right. (Task 3)
2. Payment is confirmed in the same second as the hold ends → either paid with seats or expired with a refund notice, never something in between. (Task 6)
3. The provider is slow, down, or answers after we gave up → the visitor can try again and is not charged twice without a refund notice. (Task 5)
4. The worker was down for an hour → holds that have ended do not block seats, and nobody pays for an expired booking. (Tasks 3, 4)
5. The owner cancels the date, changes the price or unpublishes the package between quote, booking and payment. (Tasks 2, 3, 5)

---

## Part A: quotes and bookings (`feat/bookings`)

### Task 1: Seats and prices from the catalogue

**Files:** Create `app/modules/catalog/seats.py`, `tests/integration/test_seats.py`. Modify `app/modules/catalog/repository.py`.

**Produces:** `SeatService(session, clock)`, which never commits:
- `bookable(package_id) -> BookablePackage` (id, slug, title, price, currency, group minimum and maximum); 404 unless the package and its destination are published.
- `check(package, departure_id, people, *, lock: bool) -> Departure`.
- `lock(departure_id) -> Departure`; `move(departure, people, old: SeatState, new: SeatState)`, with `SeatState` = `held`, `booked`, `none`.

- [ ] **Step 1: Failing tests.** In this order, as the frontend's test backend does: date of another package 422 `not_found`; cancelled 409 `departure_cancelled`; today or earlier in Nepal 422 `past_departure`; closed or full 409 `sold_out`; more than the group maximum 422 `above_group_maximum` on `people`; more than the seats left 409 `not_enough_seats`; too few 422 `below_group_minimum`, unless others already fill the minimum. Every seat move, and one below zero is refused.
- [ ] **Step 2: Run (FAIL), implement, run (PASS), all checks, commit** `"Let bookings read prices and move seats"`

### Task 2: Quotes

**Files:** Create `app/modules/bookings/{models,schemas,repository,quotes,limits,router}.py`, migration `0013`, `tests/integration/test_quotes.py`. Modify `app/main.py`, `tests/integration/conftest.py`.

**Produces:** tables `quotes`, `bookings`, `idempotency_keys`; `QuoteService.create(visitor_id, body) -> QuoteOut`; `POST /bookings/quote`.

Database rules: people 1–30; total equals price times people; a booking number has the right form and is unique; one booking per quote; a hold time exactly while `pending_payment`; the known statuses; the cancellation reason and its time together or not at all.

- [ ] **Step 1: Failing tests.** Price comes from the package; expiry after exactly 15 minutes; a later price change does not alter a quote; extra `price`, `total`, `visitorId` 422; signed out 401; admin token refused; the 31st quote 429; the migration goes up, down and up.
- [ ] **Step 2: Run (FAIL), implement, run (PASS), all checks, commit** `"Add quotes"`

### Task 3: Booking with held seats

**Files:** Create `app/modules/bookings/{service,idempotency,numbers}.py`, `tests/integration/test_bookings.py`, `tests/integration/test_booking_races.py`.

**Produces:**
- `idempotent(session, visitor_id, operation, key, body) -> UUID | None`: the earlier result, or None if this call owns the key. Stored in the same transaction as the result, so a failed attempt can be repeated.
- `BookingService.create / list_mine / get_mine`; `release_ended_holds(departure_id | visitor_id)`, run before seats are counted and before a visitor reads their bookings.

- [ ] **Step 1: Failing tests.**
  - Snapshot, total, `amountPaid` 0, `holdExpiresAt` = quote expiry plus 15 minutes, version 1; seats held; answers match the contract.
  - Quote expired or used 409 `quote_expired`; another visitor's quote 404; package unpublished 404; date cancelled or full meanwhile 409. The stored price stays when the package price changed.
  - No key, or not a UUID, 422; same key and body gives the same booking, also ten at once; other body 409 `idempotency_mismatch`; two visitors may use the same key.
  - Ten visitors at once for the last seats: exactly as many succeed as fit.
  - The fourth unpaid booking 429 with the right `Retry-After`, also when sent at the same moment.
  - A taken booking number is replaced by a new one. The note is trimmed, at most 1000 characters.
  - A hold that has ended frees its seats for the next booking without the worker.
  - List: own bookings only, both sorts, pages, and a query count that does not grow with the page.
- [ ] **Step 2: Run (FAIL), implement, run (PASS), all checks, commit** `"Add bookings with held seats"`

### Task 4: Cancel, ask to cancel, expire, delete the account

**Files:** Create `app/modules/bookings/jobs.py`, `tests/integration/test_booking_changes.py`. Modify `app/worker.py`, `app/modules/visitors/service.py`.

**Produces:** `expire_bookings` and `clean_booking_records` (used keys after 24 hours, unused quotes after a day); `BookingService.visitor_deleted(visitor_id)`, called in the transaction that deletes the account.

- [ ] **Step 1: Failing tests.**
  - Every move of BK-06 that belongs to the visitor or the system works; every other combination gets 409 `invalid_state` and changes nothing.
  - Cancelling releases the seats, once, also with two calls at the same moment or together with expiry.
  - The expiry job run twice, or by two workers at once, gives back the seats once; one failing booking does not stop the others.
  - Account deletion follows Q4, also at the same moment as a new booking.
  - One audit entry per change (`booking.cancel`, `booking.request_cancellation`, `booking.expire`), without name, email or reason.
- [ ] **Step 2: Run (FAIL), implement, run (PASS), all checks, commit** `"Add cancelling, expiry and account deletion for bookings"`

**Review of Part A, fixes, all checks, local merge.**

---

## Part B: payments (`feat/payments`)

### Task 5: Starting a payment

**Files:** Create `app/modules/bookings/{payments,provider}.py`, migration `0014`, `tests/integration/test_payments.py`. Modify `app/core/config.py`, `.env.example`, the bookings router.

**Produces:**
- Table `payments`; at most one `initiated` or `pending` payment per booking, by a unique index.
- `PaymentProvider` (protocol): `name`; `start(checkout) -> Started(url, reference)`; `verify(headers, body) -> Event`; `lookup(reference) -> Event | None`. `Event`: id, payment id, reference, outcome, amount, currency.
- `MockProvider`; settings `PAYMENT_CHECKOUT_HOSTS` and `MOCK_CHECKOUT_URL`, with working defaults for development.

- [ ] **Step 1: Failing tests.**
  - Charges the stored total; `amount` in the body 422; someone else's booking 404.
  - Not `pending_payment`, or a payment is `pending`: 409 `invalid_state`. Date cancelled: 409 `departure_cancelled`.
  - The same key gives the same checkout; a new key cancels the abandoned one; checkout expiry never passes the hold; the return address is built from `FRONTEND_URL`.
  - A checkout address that is not `https` on a listed host is never returned.
  - Provider down or slower than 5 seconds: payment `failed` with `provider_unavailable`, a 5xx answer with code `server`, no lock held meanwhile, and the next attempt works.
- [ ] **Step 2: Run (FAIL), implement, run (PASS), all checks, commit** `"Start payments on a hosted checkout"`

### Task 6: Webhook, lookup and return

**Files:** Create `app/modules/bookings/{settle,emails}.py`, migration `0015`, `tests/integration/test_webhooks.py`. Modify the router, `jobs.py`, `app/worker.py`.

**Produces:** `settle(event)`, the only code that may mark a payment as paid, used by webhook and lookup; table `payment_events` (provider and event id unique, outcome, time, no payload); `POST /payments/webhooks/{provider}`; `POST /payments/{id}/return`; emails `booking.payment_received` and `booking.refund_needed`.

- [ ] **Step 1: Failing tests.**
  - Signature over the exact bytes, compared in constant time, checked before parsing. Missing, wrong, changed body, older than 5 minutes, or unknown provider: 401 and nothing stored. The service token is not needed, and does not help.
  - Paid: payment `succeeded`, booking `pending_confirmation`, `amountPaid` set, hold cleared, seats moved from held to booked, all in one transaction with the audit entry and email message.
  - Wrong amount, currency or reference: recorded, logged as an error, 204, no change. Unknown payment: the same.
  - The same event twice, or five at once: one change, always 204. A late "failed" after "paid" changes nothing.
  - Paid after expiry, after cancelling, or twice for one booking: as Q2.
  - A return with `status=paid` changes nothing, stores at most 20 fields of 500 characters, and starts a lookup. A lookup that says paid settles the payment; the expiry job also looks up once before it releases seats.
  - Webhook and expiry at the same moment, 50 rounds: seats and statuses always agree.
  - Logs and tables contain no payload, signature or secret.
- [ ] **Step 2: Run (FAIL), implement, run (PASS), all checks, commit** `"Settle payments from signed webhooks and lookups"`

### Task 7: The test provider

**Files:** Create `app/dev/checkout.py`, `tests/integration/test_dev_checkout.py`. Modify `app/cli.py`, `docker-compose.yml`, `README.md`.

**Produces:** `chautari dev:checkout`, a separate small program: a page marked "Test payment page, no money moves" with the buttons paid, failed, cancelled and pending. Each sends a signed webhook to the API and returns the browser to the frontend.

- [ ] **Step 1: Failing tests.** Refuses to start outside development; the payment details in its address are signed, so a changed amount or return address is refused; each button gives the right payment status through the real webhook; no field for card data.
- [ ] **Step 2: Run (FAIL), implement, run (PASS), all checks, commit** `"Add a test payment provider for development"`

**Review of Part B, fixes, all checks, local merge.**

---

## Part C: data and proof (`feat/bookings-data`)

### Task 8: Page refresh after a booking

**Files:** Create `app/modules/bookings/refresh.py`, `tests/integration/test_refresh.py`. Modify `app/core/config.py`, `.env.example`.

- [ ] **Step 1: Failing tests.** One outbox message whenever seats are held or released; the call is signed and carries only page addresses; without `REVALIDATE_URL` nothing is sent; a frontend that is down never affects a booking, and the call is repeated later; outside development a set address needs `https` and a secret of at least 32 characters.
- [ ] **Step 2: Run (FAIL), implement, run (PASS), all checks, commit** `"Ask the frontend to refresh pages after a booking"`

### Task 9: Sample bookings

**Files:** Create `seed/bookings.json`. Modify `app/seed.py`, `app/cli.py`, `tests/integration/test_seed.py`, `README.md`.

- [ ] **Step 1: Failing tests.** 2 visitors, 8 bookings and their payments as in Q5, loaded through the services; seat counts unchanged; a second run changes nothing; a database that already holds the content gets only the bookings; a date the owner removed or changed is skipped, not broken; refused outside development; no password printed or stored in the repository.
- [ ] **Step 2: Run (FAIL), implement, run (PASS), all checks, commit** `"Load sample bookings"`

### Task 10: Live run

- [ ] API, worker, test provider, PostgreSQL 18, Redis and MinIO in throwaway containers. Through the frontend's own client and strict schemas, from a temporary copy: quote, book, pay, failed then retry, forged return, cancel, ask to cancel, another visitor's booking.
- [ ] The same in the frontend's own booking pages in http mode, including the redirect to `https://checkout.localhost`.
- [ ] 50 visitors booking the same date at once: no seat sold twice, no error 500.
- [ ] Requirement statuses, README, the approved contract addition. Commit `"Record the bookings and payments group"`

**Review of Part C, fixes, all checks, local merge.**

## Appendix: what the frontend needs for the page refresh (Q7)

A route such as `POST /api/revalidate` that checks `X-Signature: t=<seconds>,v1=<hex>`, where `v1` is HMAC-SHA256 with a shared secret over `<t>.<raw body>`, refuses calls older than 5 minutes, and calls `revalidatePath` for each entry of `{"paths": ["/packages/<slug>", "/destinations/<slug>"]}`. It should accept only those two kinds of path. Until it exists these pages can show seat counts up to an hour old.
