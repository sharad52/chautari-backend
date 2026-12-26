# Admin Sales Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The superadmin sees and decides bookings, reads payments, helps or disables visitors, and has a dashboard, so the frontend's sales screens work with `API_MODE=http`.

**Architecture:** The admin side of bookings and payments is added to `app/modules/bookings`, of visitors to `app/modules/visitors`; both go through the services that exist (`StatusChanger` stays the only code that changes a booking's status). A small `app/modules/dashboard` asks the other modules' services. Lists use the paging and word search the content lists use.

**Tech Stack:** what is there; no new dependency.

**Spec:** `docs/api/openapi.yaml` (Admin sales, `/admin/dashboard`), `docs/api/backend-security-requirements.md` (AC-07 to AC-10, BK-06, BK-07, PY-07, SA-08, AU-02), `docs/architecture/auth-and-admin.md`.

## Decisions to approve

| | Question | Recommendation |
|---|---|---|
| Q1 | **Emails to the traveller.** The frontend says a declined booking is "refunded and emailed" and labels the reason "the traveller may see it". | One email each when a booking is confirmed, declined, cancelled by you, or when you refuse a cancellation request. It holds the trip, your reason if you gave one, and for a paid booking that the refund follows. |
| Q2 | **Where the reason lives.** The contract's booking has no field for it. | Keep it on the booking in the database and send it in the email. It is personal data, so it never goes into the audit log, and the API does not return it. |
| Q3 | **Refunds.** Payments are read only and refunds happen at the provider. | When you decline or cancel a paid booking, every superadmin gets an email with amount and reference. The payment stays `succeeded`; it becomes `refunded` when a real provider can report it. |
| Q4 | **You cancel a date that people booked.** "Must start the refund and notification work." | Travellers with a paid booking get an email that the date is cancelled and that you will contact them. You get one email with the bookings to handle. Bookings keep their status: you decline or cancel each one, because you may offer another date. |
| Q5 | **Unpaid bookings on that date.** | They end when their time to pay is over, as now; paying is refused already. If money still arrives, it is recorded and appears under "to confirm", where you decline it. |
| Q6 | **Deleted accounts.** They have no phone, which the contract requires, and no status of their own. | Not in the visitor list, and 404 on the detail. Their paid bookings stay in the booking list. |
| Q7 | **Disabling a visitor.** | Needs your password again, signs them out everywhere, and stops login and password reset. Paid bookings go on; unpaid ones run out. No email. |
| Q8 | **Dashboard.** `/admin/dashboard` is in the contract, but the frontend builds its dashboard from the lists. | Build it, because the contract has it. `failedPayments` counts unpaid bookings whose last payment failed. `drafts` lists the 20 newest over the seven content types. |

No contract change.

## Global Constraints

- All of `CLAUDE.md`. Every endpoint is `superadmin`; a visitor token gets 403.
- Lock order: visitor, departure, booking, payment.
- `to` is a requested move (BK-07): 409 `invalid_state` outside the table; a stale `version` gives 409 `version_conflict` with `current`; `confirmed` to `cancelled` without a fresh password gives 403 `reauth_required`. Checked in this order: 404, version, move, re-auth.
- Phone numbers only on the visitor detail and in a booking's lead traveller (AC-07).
- Lists: `pageSize` at most 100, `q` 1 to 100 characters, unknown `sort` or `status` gives 422, a constant number of queries per page.
- Nothing here changes a payment.
- Ended holds are released, or shown as ended, before an admin reads bookings: the same rule visitors get.

## Review Focus

1. The admin confirms while the visitor asks to cancel, or two admins decide at once: one wins, the other gets 409, seats are right.
2. Money arrives while the admin declines or cancels.
3. Search text with `%`, `_`, quotes or 100 characters: matched as text, never an error.
4. A visitor is disabled while they are booking or refreshing a session.
5. A date is cancelled with many bookings, and one email address always fails: everyone else still gets theirs.

---

### Task 1: Read bookings

**Files:** Create `app/modules/bookings/admin.py`, `app/modules/bookings/admin_router.py`; modify `schemas.py`, `repository.py`, `app/main.py`, `tests/unit/test_contract_operations.py`; test `tests/integration/test_admin_bookings.py`; migration 0017 (search and sort indexes; `bookings.decision_reason` text, at most 500).

**Interfaces:** Produces `AdminBookingService.list(filters) -> tuple[list[AdminBookingOut], int]`, `.get(id) -> AdminBookingOut`, `allowed_moves(status) -> list[str]` (from the one table in `holds.py`).

- [ ] Tests: every filter alone and combined; both sorts with a stable second key; search by number, name and email in any letter case; `allowedTransitions` for all seven statuses; an ended hold is shown as `expired`; 404 for an unknown id; the same number of queries for 1 and 20 bookings.
- [ ] Implement. Commit `"Let superadmins read bookings"`.

### Task 2: Decide bookings

**Files:** modify `admin.py`, `admin_router.py`, `holds.py`, `emails.py`; test `tests/integration/test_admin_decisions.py`.

**Interfaces:** Produces `AdminBookingService.change(editor, id, body: BookingStatusChangeIn) -> AdminBookingOut`; outbox kind `booking.decided` with `{booking_id, status}`.

- [ ] Tests: all 49 pairs of statuses (only the five admin moves work); seats after each; refusing a request clears it; re-auth only for `confirmed` to `cancelled`; `version_conflict` with `current`; Review Focus 1 and 2 with both orders made certain by locks; the audit entry has the move and not the reason; each email once, refund emails only if paid (Q1, Q3).
- [ ] Implement. Commit `"Let superadmins decide bookings"`.

### Task 3: Read payments

**Files:** modify `admin.py`, `admin_router.py`, `repository.py`, `schemas.py`; test `tests/integration/test_admin_payments.py`.

- [ ] Tests: filter by each status; search by booking number and provider reference; a checkout whose time is over shows `cancelled`/`expired`; the answer never holds the checkout address or what the return address said; no other method exists on these paths.
- [ ] Implement. Commit `"Let superadmins read payments"`.

### Task 4: Visitors

**Files:** Create `app/modules/visitors/admin.py`, `admin_router.py`; modify `repository.py`, `app/modules/bookings/service.py` (`numbers_of(visitor_ids)`), `schemas.py`; test `tests/integration/test_admin_visitors.py`.

**Interfaces:** Consumes `BookingService.counts(visitor_ids) -> dict[UUID, int]` and `.numbers(visitor_id) -> list[str]`.

- [ ] Tests: the list has no phone; unverified visitors are listed, deleted ones are not (Q6); search and both sorts; disable needs re-auth, ends every session and access token, blocks login and reset without telling why; enable restores login; both again change nothing and are not logged twice; an unknown action gives 404; Review Focus 4; audit entries.
- [ ] Implement. Commit `"Let superadmins help and disable visitors"`.

### Task 5: Cancelled dates

**Files:** modify `app/modules/catalog/departures.py` (adds an outbox message in the same transaction), `app/modules/bookings/emails.py`; test `tests/integration/test_cancelled_dates.py`.

**Interfaces:** Consumes the outbox kind `catalog.date_cancelled` with `{departure_id}`; its handler adds one `booking.date_cancelled` message per paid booking and one for each superadmin.

- [ ] Tests: who gets what (Q4, Q5); a second change of the date sends nothing; handling the message twice sends nothing twice; Review Focus 5.
- [ ] Implement. Commit `"Tell people when their date is cancelled"`.

### Task 6: Dashboard and live run

**Files:** Create `app/modules/dashboard/{__init__,schemas,service,router}.py`; test `tests/integration/test_dashboard.py`.

- [ ] Tests: the three counts, 10 newest bookings, 20 newest drafts of all seven types, empty database.
- [ ] Implement. Commit `"Add the dashboard"`.
- [ ] Live run with throwaway containers: the frontend's own client for every operation above, and its admin pages in a real browser: confirm, decline with a reason, cancel with the password, disable a visitor.
- [ ] Requirement statuses and README. Commit `"Record the admin sales group"`.

**How it is built:** as group 5. I build it myself task by task; tasks 1 to 3 and 4 to 6 each end with one fresh reviewer, one round of fixes, all checks and a local merge into `master`. Nothing is pushed.
