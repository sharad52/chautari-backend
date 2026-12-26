# Backend security requirements

Status: **approved** (2026-12-22), with every recommendation in §15 accepted.

This file lists every security control chautari-backend must enforce. It is
derived from four sources and adds no new behaviour of its own:

- **API**: the approved contract, [`openapi.yaml`](openapi.yaml)
  (frontend `auth-admin`, commit 9ae20a6).
- **F§n**: section *n* of
  [`frontend-security-requirements.md`](frontend-security-requirements.md), the
  frontend's own list, copied unchanged. It is newer: **where the two disagree,
  F wins** (decided 2026-12-25).
- **A§n**: section *n* of
  [`docs/architecture/auth-and-admin.md`](../architecture/auth-and-admin.md),
  including the accepted answers to its open questions (Q1–Q11 in §14).
- **CLAUDE.md**: the project rules.

Where these sources left a value open (a limit, a lifetime), §15 records the
decision, and the decisions are requirements like the rest.

Each requirement has an ID so that tests and reviews can cite it. A test
named after the ID (for example `test_tb_01_missing_bff_key_is_401`) is the
evidence.

**Status** is one of:

- **Done**: built in the scaffold and covered by a test.
- **Partial**: some of it is built; the rest is noted.
- **To do**: not built yet. The step that builds it is named.

The build order is from A§15: foundation → visitor auth → admin login →
admin shell → Destinations (stop for review) → other modules → public pages →
booking and payment → security review.

## 1. Trust boundary and transport

Only the Next.js server calls the API. Browsers never do.

| ID | Requirement | Source | Status |
|---|---|---|---|
| TB-01 | Every endpoint except health checks and `POST /payments/webhooks/{provider}` requires the `X-BFF-Key` header. A missing or wrong key gets **401** `unauthorized` before any other work (no body parsing, no database query). | API `security: bffKey`, A§4, A§8, CLAUDE.md | **Done** (test) |
| TB-02 | Compare the BFF key in constant time (`hmac.compare_digest`) against `FRONTEND_SERVICE_TOKEN`. Never log it. | CLAUDE.md | **Done** (test) |
| TB-03 | `FRONTEND_SERVICE_TOKEN` must be set, not a placeholder, and at least 32 characters outside development, or the process refuses to start. | CLAUDE.md | **Done** (`app/core/config.py`) |
| TB-04 | CORS stays off: no `Access-Control-*` headers on any response. | API `info.description`, A§4 | **Done** (test: no CORS) |
| TB-05 | Read the client IP from `X-Client-IP` **only** when the request carries a valid BFF key. Otherwise use the socket peer address. Ignore `X-Forwarded-For` and `Forwarded`; uvicorn runs with `proxy_headers=False`. | A§4, CLAUDE.md | **Done** (test) |
| TB-06 | Validate `X-Client-IP` as one IPv4 or IPv6 address. A malformed value is treated as absent (use the peer address) and logged as a warning, without its value. | A§4 (implied by "uses it for rate limits") | **Done** (test) |
| TB-07 | Each endpoint declares its access level: `public`, `visitor`, `superadmin` or `webhook` (health is `public` without the BFF key). A test walks every route and fails if one has no declaration, or if its declaration does not match its contract `security` entry. | CLAUDE.md | **Done** (test) |
| TB-08 | Health endpoints (`/health/live`, `/health/ready`) sit outside `/api/v1`, need no BFF key, and return no version, host, dependency URL or error text. | CLAUDE.md | **Done** |
| TB-09 | API docs (`/docs`, `/redoc`, `/openapi.json`) are off in production. | CLAUDE.md | **Done** |
| TB-10 | Every API response carries `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Cache-Control: no-store`. Problem responses included. | A§10 (clickjacking row), A§7 Media | **Done** (test) |
| TB-11 | The API is served only over TLS in production. The `servers` URL in the contract is a placeholder; the real host is never published. | API `servers` | To do (deployment) |

**Tests:** a request to each route without the key gets 401 (TB-01). A
forged `X-Client-IP` without a key does not change the rate-limit bucket
(TB-05). A route table test checks the access levels (TB-07).

## 2. Two separate session systems

Visitor and superadmin sessions share no table, token format or dependency.

| ID | Requirement | Source | Status |
|---|---|---|---|
| SS-01 | Visitor and admin sessions live in separate tables, with separate token prefixes and separate FastAPI dependencies. No code path accepts either kind. | A§5, CLAUDE.md | **Done** (tests) |
| SS-02 | Tokens are opaque random values (at least 256 bits from `secrets`), 32–512 characters, never JWTs. The response carries the raw token; the database stores only its SHA-256 hash. Look up by hash. | API `TokenPair`, A§5, A§10, CLAUDE.md | **Done** (tests) |
| SS-03 | Lifetimes: visitor access 15 min; visitor session 30 days sliding, 90 days absolute. Admin access 5 min; admin session 15 min idle, 8 h absolute. The server enforces them on every request; client timers are a convenience. | A§5 | **Done** (tests) |
| SS-04 | `GET /admin/auth/me` returns `idleExpiresAt`, `absoluteExpiresAt` and `reauthUntil` so the client can warn. Calling `/admin/auth/me` itself counts as activity. | API `AdminMe`, A§5 | **Done** (test) |
| SS-05 | Refresh tokens rotate on every use. Reusing an old refresh token revokes the whole family, except within 30 s of rotation, when the previous token returns the same new pair (two tabs). | API `POST /auth/refresh`, `POST /admin/auth/refresh`, A§5 | **Done** (tests) |
| SS-06 | Admin refresh fails after 15 min idle or 8 h in total with **401** `session_expired`. | API `POST /admin/auth/refresh` | **Done** (test) |
| SS-07 | Every `/api/v1/admin/*` endpoint except the login, MFA and refresh steps needs an access token with audience `admin` and role `superadmin`. A visitor token gets **403** `forbidden`; no token or an unknown token gets **401** `unauthorized`. | API `adminBearer`, A§5 | **Done** (test that walks every admin route) |
| SS-08 | A visitor token is valid only on endpoints marked `visitorBearer`. An admin token on a visitor endpoint gets **403** `forbidden`, decided on its prefix alone. | A§5 (separate audiences), F§6 | **Done** (test) |
| SS-09 | Logout revokes the session family (`POST /auth/logout`, `/admin/auth/logout`). `POST /auth/logout-all` revokes every visitor session. `DELETE /admin/auth/sessions/{id}` revokes one admin session; another admin's session id gets 404. | API | Partial: logout and logout-all done (tests); ending one admin session from the list is to do (my security) |
| SS-10 | Changing a password revokes every **other** session of that account; resetting a password revokes **all** of them. Disabling a visitor or an admin revokes all of theirs. | API `/auth/change-password`, `/auth/reset-password`, `/admin/auth/password`, `/admin/visitors/{id}/disable`, A§5 | Partial: visitor passwords, admin reset and admin disable done (tests); the admin password change and disabling a visitor are to do |
| SS-11 | Sessions are stored in PostgreSQL, so losing Redis does not sign anyone out or lose a revocation. | CLAUDE.md | **Done** (tests) |
| SS-12 | `GET /admin/auth/sessions` shows `ipPrefix` and a `userAgent` of at most 200 characters, never the full IP. | API `SessionInfo` | To do (my security) |

**Tests:** a visitor token on every admin route gets 403 (SS-07). A refresh
token reused after 31 s revokes the family, and reuse within 30 s does not
(SS-05). An admin session dies after 15 min of no requests, using an
injected clock (SS-03).

## 3. Visitor accounts

| ID | Requirement | Source | Status |
|---|---|---|---|
| VA-01 | Passwords are 12–128 characters, any characters, with paste allowed. Reject passwords found in a breached-password list with **422** `validation`. Hash with Argon2id, off the event loop. | API `Password`, A§7 Visitor, CLAUDE.md | **Done** (test) |
| VA-02 | Emails are stored lowercase and unique, at most 254 characters. | A§7 Visitor | **Done** (test) |
| VA-03 | `POST /auth/signup`, `/auth/resend-verification` and `/auth/forgot-password` always return **202** with the same empty body, whether or not the account exists. Signup with a known email sends a "you already have an account" email instead. | API, A§10 | **Done** (test) |
| VA-04 | `POST /auth/login` returns **401** `invalid_credentials` for an unknown email, a wrong password, an unverified account and a disabled account alike. Status, body and timing are the same: an unknown email still runs Argon2id against a dummy hash. | API `POST /auth/login`, A§10, CLAUDE.md | **Done** (test) |
| VA-05 | Emails are sent through the outbox after commit, so the response time of signup and forgot-password does not depend on whether an email is sent. | A§10 (same timing), CLAUDE.md (outbox) | **Done** (test) |
| VA-06 | An email must be verified before login. Verification and reset tokens are single use, expire (verification 24 h, reset 30 min; a newer token invalidates older ones, §15 D2), and are stored only as hashes. A used, expired or unknown token gets **401** `unauthorized`. | API `/auth/verify-email`, `/auth/reset-password`, A§7, CLAUDE.md | **Done** (test) |
| VA-07 | Email links put the token in the URL fragment (`#token=`). The backend never logs these tokens or a URL that contains one. | A§10 | **Done** (test) |
| VA-08 | `POST /auth/verify-email` signs the visitor in (returns a `VisitorSession`). | API | **Done** (test) |
| VA-09 | `DELETE /auth/me` requires the current password. It anonymises the visitor, revokes all their sessions and keeps their bookings for accounting. | API, A§14 Q10 | **Done** (test) |
| VA-10 | `PATCH /auth/me` cannot change email, status, verification dates or terms fields. Unknown fields get 422. | API `VisitorProfileUpdate`, CLAUDE.md | **Done** (test) |
| VA-11 | Visitors get a login email from a new device (new user agent family or IP prefix). | A§10, A§14 Q5 | Partial: done (test), but it compares the full browser string, so a browser update can also send the email |
| VA-12 | `termsAcceptedAt` and `termsVersion` are set by the server at signup from `acceptTerms: true` and the submitted version. | API `SignupRequest`, A§7 | **Done** (test) |

## 4. Superadmin access

| ID | Requirement | Source | Status |
|---|---|---|---|
| SA-01 | No HTTP endpoint creates a superadmin, grants the role or resets an admin password or MFA. The CLI does these, with the password typed at a hidden prompt (never as an argument). | API `info.description`, A§3, A§7 AdminUser, CLAUDE.md | **Done** (tests) |
| SA-02 | `POST /admin/auth/login` checks the password and returns only a pending-MFA token (5 min). That token is valid only for `/admin/auth/mfa/verify`, `/mfa/enrol` and `/mfa/enrol/confirm`; it opens nothing else. | API, A§5 | **Done** (tests) |
| SA-03 | Admin login failures are as enumeration-safe as visitor ones: **401** `invalid_credentials`, with a dummy hash for unknown emails. | A§6.2, A§10 | **Done** (test) |
| SA-04 | TOTP: 6 digits, 30 s step, ±1 step of drift. A code already used is rejected (replay). The TOTP secret is stored encrypted with `MFA_ENCRYPTION_KEY` (Fernet). | A§6.2, CLAUDE.md, `.env.example` | **Done** (tests, RFC 6238 vectors) |
| SA-05 | Wrong-code attempts are limited per pending-MFA token. When the limit is reached, the token is revoked and the admin starts again at the password. Wrong codes get **401** `invalid_mfa_code`. | A§6.2 | **Done** (tests): 5 codes per token, and 10 per account and IP in 15 min and 30 per account per hour across tokens |
| SA-06 | Ten recovery codes, format `XXXXX-XXXXX` from `A-Z2-9`, single use, stored hashed, shown once. `POST /admin/auth/mfa/recovery-codes` replaces all ten and needs re-auth. | API `RecoveryCodes`, `MfaVerifyRequest`, A§7 | Partial: codes at enrolment done (tests); replacing all ten is to do (my security) |
| SA-07 | Enrolment in the browser is allowed only within 24 h of creation by the CLI. After that, `/mfa/enrol` and `/mfa/enrol/confirm` get **403** `forbidden` and the CLI's `reset-mfa` is needed. | API (403 on enrol), A§14 Q2 | **Done** (tests) |
| SA-08 | Re-auth: `POST /admin/auth/reauth` accepts the password or a TOTP code and sets `reauthUntil` to now + 5 min on that session only. The actions below get **403** `reauth_required` without it. | API `/admin/auth/reauth`, A§9 | **Done** (tests) |
| SA-09 | Actions that need re-auth: every `DELETE` on content, departures and media; admin cancellation of a confirmed booking; visitor disable and enable; new recovery codes; moving to a new authenticator (F§13). For the admin password change, the current password is the re-auth. | API summaries, A§7 Booking, A§9 | Partial: done (tests) for every `DELETE` on content, departures and media, for cancelling a departure, and for the authenticator and password; bookings and visitors add it with their modules |
| SA-10 | Repeated admin login failures trigger an alert email to the admin. Every new-device admin login sends an email. | A§10, A§14 Q5 | **Done** (tests): the alert counts wrong passwords and codes per account over all addresses |
| SA-11 | Admin login fails closed: if Redis (rate limiting) is unavailable, `/admin/auth/login`, `/mfa/verify` and `/reauth` return **503** `server` rather than skip the limit. | Your backend architecture request | **Done** (test, for login) |
| SA-12 | The CLI refuses to disable the last active superadmin unless forced. Every CLI action writes the audit log. | Your superadmin request | **Done** (tests) |

## 5. Rate limits and bot checks

The contract allows **429** `rate_limited` on every endpoint listed below
and says only that the client waits `Retry-After` seconds. The numbers are
not in the sources; they were decided in §15 D1.

| ID | Requirement | Source | Status |
|---|---|---|---|
| RL-01 | Limits apply per account and per client IP, and per network (/24, /48) for login and signup. | A§10 | **Done** for sign-in (tests), per IPv4 address or IPv6 /64, and 100 per network per hour for logins, signup, resend and forgot-password (D1 sets no number for the last three) |
| RL-02 | Progressive delays key on account **and** IP together, so an attacker elsewhere cannot lock the owner out. There is no hard account lockout. | A§10 | **Done** (tests). One exception: 30 authenticator codes per admin account per hour, which only someone with the password can use up; recovery codes still work |
| RL-03 | A **429** carries `Retry-After` (whole seconds, at least 1) and `retryAfter` in the body with the same value. | API `RateLimited`, `Problem` | **Done** (`RateLimitedError`, test) |
| RL-04 | Counters are atomic (one Redis script or transaction per check), so parallel requests cannot pass the limit. | Your visitor auth request | **Done** (parallel tests) |
| RL-05 | When patterns look automated, the backend answers **401** with `captchaRequired: true` and from then on needs a valid `captchaToken`. The provider is chosen with the frontend; until then the backend never sets `captchaRequired` (§15 D4). | API `Problem.captchaRequired`, `LoginRequest.captchaToken`, A§10 | To do |
| RL-06 | Endpoints with a 429 in the contract: all of `/auth/*` except `logout`, `logout-all` and `GET`/`PATCH /auth/me`; all of `/admin/auth/*` up to `password`; `POST /bookings/quote`, `POST /bookings`, `POST /payments`, `POST /payments/{id}/return`; `POST /admin/media`. | API | Partial: `/auth/*`, the built `/admin/auth/*`, media uploads, quotes, bookings, payments and returns done (tests); the rest is to do with its module. Returns: 60 per address per hour, a limit D1 does not set |
| RL-07 | Visitor limits fail open when Redis is down (log and alert); admin sign-in limits fail closed (SA-11). The admin upload limit protects the processor, not a password, and fails open. | Your architecture request, CLAUDE.md (Redis is not the source of truth) | **Done** (tests) |

## 6. Access control and input

| ID | Requirement | Source | Status |
|---|---|---|---|
| AC-01 | A visitor reaches only their own bookings and payments. Another visitor's booking number gets **404** `not_found`, the same as an unknown one. | API `GET /bookings/{bookingNumber}`, A§10, CLAUDE.md | **Done** (tests) |
| AC-02 | `visitorId`, owner ids, prices, totals, roles and statuses come from the session and the database, never from the request body. | A§7 Booking, CLAUDE.md | **Done** (tests) |
| AC-03 | Every request body uses its own request schema, separate from the response schema, and rejects unknown fields with **422** `validation` (`extra_forbidden`). This applies to all bodies, not only the four the contract marks `additionalProperties: false`. | CLAUDE.md, API | Partial: done (tests) for every endpoint built so far; the admin sales endpoints are to do |
| AC-04 | Validation errors list `fields` with `path`, `code` and `message`, and never echo the submitted value. | API `FieldError` | **Done** (test) |
| AC-05 | Public endpoints (`/public/*`) return `published` content only. Draft and archived items get **404**. | API `info.description`, A§7 | **Done** (tests): also inside other items, in counts and in the sitemap. A package is shown only while its destination and route are published too |
| AC-06 | Public guide responses never contain `licenceNumber` or `contact`; the public response schema does not have those fields. | A§7 Guide | **Done** (test walks every public endpoint) |
| AC-07 | The admin visitor list returns name, email, country, status, bookings count and dates only. Phone appears only on the detail. | A§7 Visitor, API `AdminVisitorSummary` | To do |
| AC-08 | Pagination is capped at `pageSize` 100; `q` is 1–100 characters; `sort` accepts only the values listed for that endpoint, otherwise **422**. | API parameters | Partial: done for the audit log, all content lists and a visitor's own bookings (tests); the admin lists of bookings, payments and visitors are to do. The contract and the frontend differ on some `sort` values: see the content plan |
| AC-09 | Parameterised queries only, through SQLAlchemy. No SQL built from strings, including `sort` and `q`. | CLAUDE.md | Partial: done for every module so far; the admin sales lists are to do |
| AC-10 | Path ids are UUIDs and booking numbers match `^HST-[A-HJ-NP-Z2-9]{6}$`; anything else gets 422 (or 404 for a well-formed id that does not exist). | API parameters | **Done** for everything built so far (tests). An impossible slug in a public address and an impossible booking number get **404**, like unknown ones |
| AC-11 | A JSON request body is limited in size; larger bodies get **413** `payload_too_large` (1 MB, enforced while reading the body, §15 D7). | API `payload_too_large` code | **Done** (tests) |

## 7. Content integrity

| ID | Requirement | Source | Status |
|---|---|---|---|
| CI-01 | Slugs match `^[a-z0-9]+(?:-[a-z0-9]+)*$`, 3–80 characters, unique per type (**409** `slug_taken`). | API `Slug`, A§7 | **Done** (tests). An address a published item had before still finds it |
| CI-02 | Page slugs reject the reserved list in A§3 with **422**. | A§3 | **Done** (test) |
| CI-03 | Every update sends `version`. A stale version gets **409** `version_conflict` with the current item in `current`. | API, A§7 | **Done** (tests) |
| CI-04 | Rich text is a restricted Markdown subset (paragraphs, `##` and `###`, bold, italic, lists, links). Anything else, including raw HTML, gets **422**. | API `RichText`, A§7, A§10 | **Done** (tests) |
| CI-05 | Links: external `https:` only; internal paths start with `/` but not `//` or `/\`; `mailto:` only inside rich text. `javascript:`, `data:`, `vbscript:` and every other scheme get **422**. | API `SafeUrl`, `InternalPath`, `HttpsUrl`, A§7 | **Done** (tests) |
| CI-06 | Plain-text fields reject HTML tags. | A§10 | **Done** (tests) |
| CI-07 | Publishing an item that points at a draft or archived item gets **422** `unpublished_dependency`. Archiving or deleting an item others depend on gets **409** `in_use`. | A§7 | **Done** (tests), with one exception: FAQs and testimonials may be published while their destination or package is not. Visitors then do not see the FAQs, and see the testimonial without its link |
| CI-08 | A testimonial cannot be published without `consent`. | A§7 Testimonial | **Done** (tests) |
| CI-09 | Status changes on content go through the `publish`, `unpublish` and `archive` action endpoints. `status` in a create or update body is rejected. | API `StatusAction`, CLAUDE.md | **Done** (tests) |
| CI-10 | After a successful booking, the backend calls a signed Next.js revalidation endpoint, through the outbox. Seat counts on public pages are only a guide. | A§4, A§14 Q6 | Partial: the signed call is done (tests) and switched off until `REVALIDATE_URL` is set; the frontend has no route for it yet |

## 8. Media uploads

| ID | Requirement | Source | Status |
|---|---|---|---|
| MU-01 | Accept JPEG, PNG, WebP and AVIF only, decided by magic bytes, not by the filename or `Content-Type`. No SVG, GIF or PDF. | API `MediaUpload`, A§7 Media, A§10 | **Done** (tests) |
| MU-02 | At most 10 MB, enforced while streaming (never trust `Content-Length`); larger gets **413** `payload_too_large`. | API (413), A§7 | **Done** (tests) |
| MU-03 | Width and height 400–8000 px each, at most 40 megapixels, checked before full decoding (decompression bombs). | A§7 Media | **Done** (tests) |
| MU-04 | Re-encode every image, off the event loop. This drops metadata (EXIF, GPS) and anything hidden in the file. | A§10, CLAUDE.md | **Done** (tests). No malware scan: the uploaded file is never stored, only a new image made from its pixels |
| MU-05 | Store under a random key, never the uploaded filename. Keep a sanitised filename (at most 120 characters) only as data. | A§7, A§10 | **Done** (tests) |
| MU-06 | Serve from a separate cookieless media host with `nosniff`. Admin-provided `credit` URLs are `https:` only. | A§4, A§7, A§10 | **Done** in the app (tests): own host (`S3_PUBLIC_URL`), https in production. MinIO sends `nosniff`; with another store the CDN must add it (deployment) |
| MU-07 | A duplicate upload returns the existing item instead of storing a second copy. | API `POST /admin/media` | **Done** (tests) |
| MU-08 | Media in use cannot be deleted (**409** `in_use`); deleting unused media needs re-auth. | API, A§7 | **Done** (tests) |

## 9. Bookings

| ID | Requirement | Source | Status |
|---|---|---|---|
| BK-01 | `POST /bookings/quote` takes package id, departure id and people only, and prices the trip from the package. The quote expires after 15 min. | API `QuoteRequest`, A§7 Quote | **Done** (tests) |
| BK-02 | `POST /bookings` takes a quote id, the lead traveller and a note, never a price. The booking uses the stored quote and keeps a snapshot (slug, title, date, price per person). | API `CreateBookingRequest`, A§7 Booking | **Done** (tests) |
| BK-03 | Creating a booking locks the departure row, checks the quote and seats again, and holds the seats until 15 minutes after the quote expires, so 15 to 30 minutes to pay (changed 2026-12-26). Errors: **409** `quote_expired`, `sold_out`, `not_enough_seats`, `departure_cancelled`. | A§6.5, API `Conflict` | **Done** (tests; live: 50 visitors at once for 12 seats made 12 bookings) |
| BK-04 | `POST /bookings` and `POST /payments` need an `Idempotency-Key` (UUID). Same key and same body return the same result; keys are scoped to the visitor. A reused key with a different body gets **409** `idempotency_mismatch`; keys are kept 24 h (§15 D6). | API `IdempotencyKey`, A§8 | **Done** (tests) |
| BK-05 | Booking numbers are `HST-` plus 6 characters from `A-HJ-NP-Z2-9`, generated with `secrets` and unique. | API `BookingNumber`, A§14 Q8 | **Done** (tests) |
| BK-06 | Only these status changes are allowed, by these actors. Anything else gets **409** `invalid_state`. | A§7 Booking | **Done** for the moves of the backend and the visitor (tests); those of the admin come with the admin sales endpoints |

| From | To | Who |
|---|---|---|
| `pending_payment` | `pending_confirmation` | backend, after a verified payment |
| `pending_payment` | `expired` | backend, when the hold lapses |
| `pending_payment` | `cancelled` | visitor (`POST /bookings/{n}/cancel`) |
| `pending_confirmation` | `confirmed` / `declined` | admin (declined → refund) |
| `confirmed` | `cancellation_requested` | visitor (`POST /bookings/{n}/cancellation-request`) |
| `cancellation_requested` | `cancelled` / `confirmed` | admin |
| `confirmed` | `cancelled` | admin, with re-auth |

| ID | Requirement | Source | Status |
|---|---|---|---|
| BK-07 | `POST /admin/bookings/{id}/status` treats `to` as a **requested** transition. The server checks it against the table above and `allowedTransitions`; it never writes a status it has not checked. The contract stays as it is (§15 D5). | API `BookingStatusChange`, CLAUDE.md | To do |
| BK-08 | Only the lead traveller's details are collected. Other travellers are a count. The note is at most 1000 characters; the UI warns against passport and card numbers. | A§7 Booking | **Done** (tests) |
| BK-09 | Hold expiry runs as an idempotent job that releases seats and moves the booking to `expired`, so a lost job run cannot leak seats. | A§7, CLAUDE.md | **Done** (tests). The job asks the provider first. Reading, quoting and booking also release ended holds, without asking first, so a stopped worker blocks no sale |

## 10. Payments

| ID | Requirement | Source | Status |
|---|---|---|---|
| PY-01 | `POST /payments` takes a booking number only and charges the booking's stored total. | API `CreatePaymentRequest` | **Done** (tests) |
| PY-02 | `redirectUrl` is a hosted checkout on an allowlisted provider host. Return and cancel URLs come from server config, never from the client. | API `PaymentStart`, A§10 | **Done** (tests) |
| PY-03 | A return redirect is never proof of payment. `POST /payments/{id}/return` stores the parameters (at most 20, each at most 500 characters) and may start a server-to-server lookup. | API, A§1 anti-goals, A§6.5 | **Done** (tests). The provider is asked at the return, when the job ends a hold, and then again and again for two days, at most six hours apart, while it has not said how a payment ended |
| PY-04 | `POST /payments/webhooks/{provider}` needs no BFF key. It verifies the provider signature over the **raw** body with `PAYMENT_WEBHOOK_SECRET` in constant time before parsing. A bad signature gets **401**. | API, A§6.5, CLAUDE.md | **Done** (tests) |
| PY-05 | A webhook marks a payment `succeeded` only when the amount, currency and provider reference match the stored payment. Duplicates return **204** and change nothing. | API, A§6.5, A§10 | **Done** (tests). Money for a booking that is no longer held is recorded as `succeeded`; the booking stays as it is, and the visitor and every superadmin get an email about the refund |
| PY-06 | Webhook handling is idempotent on the provider's event id, and the booking moves to `pending_confirmation` in the same transaction. | A§6.5, CLAUDE.md | **Done** (tests) |
| PY-07 | Payment statuses are `initiated`, `pending`, `succeeded`, `failed`, `cancelled` and `refunded`. Admin payment endpoints are read only. | A§7 Payment, API | Partial: the statuses are done (database constraint, tests); the admin endpoints are to do |
| PY-08 | No card data reaches the backend. Logs never contain full provider payloads. | A§7 Payment, CLAUDE.md | **Done** (tests): messages are never logged or stored, only their id, outcome and result |
| PY-09 | The mock provider is refused in production. | A§1 non-goals, CLAUDE.md | **Done** (`configuration_problems`, test) |
| PY-10 | A real provider is chosen only by you (Q1 is still open). The adapter is provider-neutral. | A§14 Q1 | To do: the port for it is there (`PaymentProvider`), and production refuses to start without a real adapter |

## 11. Audit log

| ID | Requirement | Source | Status |
|---|---|---|---|
| AU-01 | The audit log is append-only: the application's database role can insert and select but not update or delete. Migrations run as a separate role. | A§7 AuditLog, your data model request | Partial: a database trigger refuses updates, truncation and deleting entries younger than one year (tests); separate database roles are to do (deployment) |
| AU-02 | Logged: every admin login, MFA and re-auth attempt (success and failure); every content create, update, publish, unpublish, archive and delete; booking status changes; visitor disable and enable; CLI actions. | A§7 AuditLog | Partial: superadmin sign-in, codes, enrolment, re-auth, logout and commands done (tests); the rest is to do with its module |
| AU-03 | Entries record `actor`, `action`, entity, `changes` (with secrets and personal data redacted), `ipPrefix` (IPv4 /24, IPv6 /48), `userAgent` (at most 200), `requestId` and `outcome`. Never a full IP. | API `AuditLog`, A§7, A§14 Q7 | **Done** (tests) |
| AU-04 | Entries are kept one year, then deleted by a job that runs as the migration role. | A§14 Q7 | **Done** (tests): a daily worker job, and the trigger refuses to delete newer entries. A separate database role is to do (deployment) |
| AU-05 | Admin endpoints for the audit log are read only. | A§7, API | **Done** (tests) |

## 12. Errors and logging

| ID | Requirement | Source | Status |
|---|---|---|---|
| EL-01 | Every error is `application/problem+json` with `type`, `title`, `status`, `code` and `requestId`, and `code` comes from the contract's fixed list. Unknown routes and wrong methods use it too. | API `Problem` | **Done** (contract test) |
| EL-02 | A 500 says only "server" and a request id; no exception text, stack trace or SQL. | API `Problem` | **Done** (test) |
| EL-03 | Accept an incoming `X-Request-ID` only if it matches `^[A-Za-z0-9._-]{1,128}$`, otherwise make a new one; echo it on every response and in `requestId`. | A§4 | **Done** (test) |
| EL-04 | Logs never contain passwords, tokens, TOTP or recovery codes, authorization headers, the BFF key, emails, phone numbers, URLs with tokens or full payment payloads. Redaction covers keys and values, including tracebacks. | A§10, CLAUDE.md | Partial: sensitive keys, URL credentials, Bearer tokens, emails and database row details are redacted, tracebacks included, and failing statements log no values (tests). Payment payloads are to do with payments |
| EL-05 | Access logs record method, path, status, duration and request id, never the query string or headers. | A§10 | **Done** |
| EL-06 | Startup refuses placeholder or missing secrets outside development, and lists which ones without printing their values. | CLAUDE.md | **Done** (tests) |

## 13. Data and secrets

| ID | Requirement | Source | Status |
|---|---|---|---|
| DS-01 | Only hashes of session, refresh, pending-MFA, verification, reset and recovery tokens are stored. Compare secrets in constant time. | CLAUDE.md | **Done** (tests). Recovery codes are hashed with a server key, being too short for a plain hash |
| DS-02 | Business rules are enforced by database constraints too: unique emails and slugs, booking status values, non-negative seats, money as integer minor units with a currency. | CLAUDE.md, A§7 | Partial: visitor tables done (test); the rest is to do with its module |
| DS-03 | No real secret in code, tests, fixtures or commits. Gitleaks scans the tree and history in CI and pre-commit. | CLAUDE.md | **Done** (`make secrets`, CI) |
| DS-04 | Dependencies are audited in CI (`pip-audit --strict`); CI actions are pinned by commit SHA. | CLAUDE.md | **Done** |
| DS-05 | The API and worker run as a non-root user with a read-only filesystem and no Linux capabilities. | CLAUDE.md | **Done** (Dockerfile, compose) |
| DS-06 | Jobs carry ids, not personal data, and are enqueued only after commit, through the outbox. | CLAUDE.md | **Done** (test). Forgot-password and resend messages hold the email in PostgreSQL, never in Redis, until they are handled |

## 14. Required negative tests

These come from A§12 and are the backend side of the frontend's e2e list.
Each must exist before its step is called done.

- Missing or wrong BFF key on every route → 401 (TB-01).
- Visitor token on every admin route → 403 (SS-07).
- Pending-MFA token on any route but the MFA steps → 401 (SA-02).
- Skipped MFA: a password alone never yields an access token (SA-02).
- Expired admin session: idle 15 min and absolute 8 h → 401 (SS-03).
- Refresh reuse outside the grace window → family revoked (SS-05).
- Enumeration: login, signup, resend and forgot-password give the same status
  and body for known and unknown emails, and timing within a set tolerance
  (VA-03, VA-04).
- Rate limit reached → 429 with `Retry-After` (RL-03).
- Another visitor's booking → 404 (AC-01).
- Price tampering: a `total`, `price` or `amount` field in a booking or
  payment body → 422 (AC-03, BK-02, PY-01).
- Double submit: the same `Idempotency-Key` twice → one booking (BK-04).
- Webhook with a bad signature, a wrong amount or a wrong currency → no state
  change (PY-04, PY-05).
- A return redirect without a webhook → payment not `succeeded` (PY-03).
- Upload of SVG, a renamed file, an oversize file, a decompression bomb → rejected
  (MU-01 to MU-03).
- Rich text with HTML or a `javascript:` link → 422 (CI-04, CI-05).
- Destructive admin action without re-auth → 403 `reauth_required` (SA-08).

## 15. Decisions

The sources left these open. **Decided 2026-12-22: every recommendation was
accepted.** None of them changes the contract.

- **D1. Rate limits** (RL-01, RL-06):
  - Visitor login: 5 per account+IP per 15 min with progressive delay,
    20 per IP per 15 min, 100 per /24 per hour.
  - Signup, resend and forgot-password: 3 per email per hour and 10 per IP
    per hour.
  - Admin login: 5 per account+IP per 15 min, with CAPTCHA after 3.
  - 5 wrong TOTP codes per pending-MFA token.
  - Quotes: 30 per visitor per hour.
  - Booking and payment creation: 10 per visitor per hour.
  - Media uploads: 60 per hour.
- **D2. Token lifetimes** (VA-06). Verification tokens last 24 h and reset
  tokens 30 min. Issuing a new token invalidates the older ones.
- **D3. Breached-password check** (VA-01). Use the k-anonymity range API of
  Have I Been Pwned, which receives only a 5-character SHA-1 prefix, with a
  2 s timeout. If the check fails, signup goes ahead and the failure is
  logged. The check sits behind an interface so an offline list can replace
  it.
- **D4. CAPTCHA provider** (RL-05). Chosen later with the frontend. Until
  then the backend never sets `captchaRequired`.
- **D5. Admin booking status body** (BK-07). Keep the contract. `to` in
  `BookingStatusChange` is a requested transition, checked against the state
  machine. This is how BK-07 reconciles the contract with CLAUDE.md's rule
  against accepting status from the client.
- **D6. Idempotency key reused with a different body** (BK-04). **409**
  `idempotency_mismatch`. Keys are kept 24 h. (Was 422 until 2026-12-25; the
  newer contract has a code of its own for it, F§11.)
- **D7. Body size** (AC-11, MU-02). 1 MB for JSON and 10 MB for media
  uploads, rejected while reading the body.
- **D8. New settings**: media host, revalidation URL and signing secret,
  payment return URLs and provider host allowlist, CAPTCHA secret. Each is
  added to `.env.example` and `Settings` in the step that needs it, with the
  same fail-fast checks as today's secrets.
- **D9. Token prefixes** (SS-01). `hst_va_` and `hst_vr_` for visitor access
  and refresh tokens, `hst_aa_` and `hst_ar_` for admin, and `hst_am_` for
  the pending-MFA token. The contract allows any opaque string of 32–512
  characters. A gitleaks rule for these prefixes is added with visitor auth.
