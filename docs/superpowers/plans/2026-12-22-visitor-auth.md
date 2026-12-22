# Visitor Auth Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Visitors can sign up, verify their email, log in, refresh, log out,
reset and change their password, and read, update and delete their profile,
through the `/api/v1/auth/*` endpoints of the approved contract, with every
visitor-side control in the security requirements enforced.

**Architecture:** A `visitors` module (router → service → repository) on top
of new core pieces: a BFF-key guard middleware, access-level declarations,
token and password primitives, a Redis rate limiter, and a PostgreSQL outbox
whose worker jobs send email. Sessions live in PostgreSQL. Refresh rotation
derives the next token pair with HMAC from the previous refresh token, so a
retry inside the 30 s grace window recomputes the same pair without storing
any raw token.

**Tech Stack:** FastAPI, SQLAlchemy 2.1 async + asyncpg, Alembic, redis-py,
SAQ, argon2-cffi 25.1.0, aiosmtplib 5.1.3, httpx 0.29.0 (runtime),
email-validator 2.4.0, pytest + Testcontainers.

**Spec:** `docs/api/backend-security-requirements.md` (IDs TB, SS, VA, RL,
AC, EL, DS and decisions D1–D9), `docs/api/openapi.yaml` (`/auth/*`,
`VisitorSession`, `TokenPair`, `Visitor`, request schemas),
`docs/architecture/auth-and-admin.md` §5, §6.1, §6.3, §6.4, §10.

## Global Constraints

- Branch `feat/visitor-auth`. One commit per task. `make check` green before each commit.
- Router → service → repository. Services own transactions (`await session.commit()` only in services). Only repositories build queries.
- Every request schema: `model_config = ConfigDict(extra="forbid")`. Response schemas are separate classes.
- Field limits copied from the contract: password 12–128 (login/confirm fields 1–128), fullName 2–80, email ≤254 `format: email`, phone `^\+[1-9]\d{6,14}$`, country `^[A-Z]{2}$`, termsVersion ≤20, tokens 32–512, captchaToken ≤2048 (accepted, ignored: D4).
- Emails stored lowercase and stripped. Passwords are never stripped or normalised.
- Token prefixes (D9): `hst_va_` visitor access, `hst_vr_` visitor refresh; this plan adds `hst_ve_` email verification and `hst_vp_` password reset.
- Lifetimes: access 15 min; refresh sliding `VISITOR_SESSION_DAYS` capped at absolute `VISITOR_SESSION_ABSOLUTE_DAYS` (90); verification 24 h; reset 30 min (D2); refresh grace 30 s.
- Rate limits (D1): login 5 failures per account+IP per 15 min with progressive delay, 20 per IP per 15 min, 100 per network per hour; signup, resend, forgot-password 3 per email per hour and 10 per IP per hour. Visitor limits fail open (RL-07).
- Limits not in D1, **proposed here** (see handoff): verify-email and reset-password 20 per IP per 15 min; refresh 60 per IP per minute; change-password and delete-account 5 wrong passwords per visitor per 15 min with progressive delay.
- Error codes: wrong login → 401 `invalid_credentials`; unknown or malformed token → 401 `unauthorized`; known but expired or revoked session → 401 `session_expired`; breached password → 422 `validation` with field code `breached`.
- No password, token, email or BFF key in logs. Jobs carry ids only (DS-06).
- Integration tests use real PostgreSQL and Redis (Testcontainers). Fakes are allowed only for the clock, the mailer and the breach checker.

## Review Focus

1. Two tabs refresh with the same token at the same moment → both get the identical new pair, and the family is not revoked. (Task 7)
2. Email case and spaces: signup `" Asha@Example.COM "`, then login `asha@example.com` → works; a second signup in other case → no second row, "account exists" email. (Task 8)
3. Redis stopped → visitor login and signup still succeed (limits fail open, relay kick swallowed), with a warning logged. (Tasks 4, 9)
4. Two concurrent signups with one email → one visitor row, both 202. (Task 8)
5. A visitor disabled or deleted while holding a valid access token → the next call gets 401 `session_expired`. (Task 7)

---

## File map

| File | Responsibility |
|---|---|
| `app/core/bff.py` | BFF-key guard middleware, client IP, `RequestMeta` dependency |
| `app/core/limits.py` | JSON body size limit middleware |
| `app/core/middleware.py` | (modify) security headers on every response |
| `app/core/logging.py` | (modify) `bff` keys and email addresses redacted |
| `app/core/access.py` | `Access` levels, `declare()`, `route_access()` |
| `app/core/clock.py` | `Clock` protocol, `SystemClock` |
| `app/core/security.py` | token generation, hashing, HMAC derivation, constant-time compare, IP prefixes |
| `app/core/passwords.py` | Argon2id hasher (off the loop), breach checkers |
| `app/core/ratelimit.py` | Redis limiter: fixed windows, progressive blocks |
| `app/core/mail.py` | `EmailMessage`, `Mailer` protocol, `SmtpMailer` |
| `app/core/outbox.py` | outbox model, repository, handler registry, relay and process jobs |
| `app/core/services.py` | `Services` bundle built from settings, overridable in tests |
| `app/modules/visitors/{models,schemas,repository,sessions,service,emails,limits,router}.py` | the module |
| `migrations/versions/20261222_0002_outbox.py`, `..._0003_visitors.py` | schema |

---

### Task 1: BFF guard, security headers, body limit, log redaction

Covers TB-01, TB-02, TB-05, TB-06, TB-10, AC-11 (D7), EL-04.

**Files:**
- Create: `app/core/bff.py`, `app/core/limits.py`
- Modify: `app/core/middleware.py`, `app/core/logging.py`, `app/main.py`, `pyproject.toml` (add `argon2-cffi>=25.1.0`, `aiosmtplib>=5.1.3`, `httpx>=0.29.0`, `email-validator>=2.4.0` to runtime; remove httpx from dev), `uv.lock`
- Test: `tests/unit/test_bff.py`, `tests/unit/test_http.py`, `tests/unit/test_logging.py`

**Interfaces:**
- Produces:
  - `class BffGuardMiddleware(app: ASGIApp, *, token: SecretStr, prefix: str = "/api/v1", exempt_prefixes: tuple[str, ...] = ("/api/v1/payments/webhooks/",))` — sets `scope["state"]["client_ip"]`.
  - `@dataclass(frozen=True) class RequestMeta: client_ip: str; user_agent: str | None` (user agent cut to 200 chars)
  - `def request_meta(request: Request) -> RequestMeta`; `RequestMetaDep = Annotated[RequestMeta, Depends(request_meta)]`
  - `class BodySizeLimitMiddleware(app: ASGIApp, *, max_bytes: int = 1_048_576)`
  - Middleware order in `create_app` (outermost first): `RequestContextMiddleware`, `BffGuardMiddleware`, `BodySizeLimitMiddleware`.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_bff.py`. Use an app built by `create_app(make_settings())` plus a throwaway route `GET /api/v1/_probe` returning `{"ip": meta.client_ip}`, added in the test.

```python
async def test_missing_bff_key_is_401_problem():
    ...
    # GET /api/v1/_probe without X-BFF-Key -> 401, code "unauthorized",
    # content-type application/problem+json, X-Request-ID present


async def test_wrong_bff_key_is_401(): ...  # wrong value of same length -> 401
async def test_unknown_api_path_without_key_is_401_not_404(): ...  # /api/v1/nope -> 401
async def test_health_needs_no_key(): ...  # /health/live -> 200
async def test_webhook_prefix_is_exempt(): ...  # POST /api/v1/payments/webhooks/x -> 404, not 401
async def test_client_ip_header_trusted_with_key(): ...  # X-Client-IP 203.0.113.9 -> ip == "203.0.113.9"
async def test_malformed_client_ip_falls_back_to_peer(): ...  # "not-an-ip" -> peer address
async def test_bff_key_compared_in_constant_time(monkeypatch):
    ...
    # spy on hmac.compare_digest in app.core.bff; assert it was called


async def test_body_over_1_mib_is_413(): ...  # POST 1_048_577 bytes -> 413 payload_too_large
async def test_chunked_body_over_limit_is_413(): ...  # no content-length, streamed chunks
```

In `tests/unit/test_http.py` add `test_security_headers_on_every_response` (health 200, a 404, a 500): `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Cache-Control: no-store`.

In `tests/unit/test_logging.py` add `test_bff_key_field_redacted` (`x_bff_key="abc"` → `[REDACTED]`) and `test_email_in_free_text_redacted` (`"login for asha@example.com failed"` contains no `asha@example.com`).

- [ ] **Step 2: Run them to make sure they fail**

Run: `uv run pytest tests/unit/test_bff.py tests/unit/test_http.py tests/unit/test_logging.py -q`
Expected: the new tests FAIL; the existing tests pass.

- [ ] **Step 3: Implement.** The guard checks a pure ASGI `http` scope whose path starts with `prefix` and not with an exempt prefix. It compares the key with `hmac.compare_digest` on UTF-8 bytes and answers with `problem_response(make_problem(ErrorCode.UNAUTHORIZED, ...), request_id=...)` before reading the body. It validates the client IP with `ipaddress.ip_address`; a malformed value logs `client_ip_invalid` without the value. The body limit returns 413 for a large `content-length`, and otherwise wraps `receive` and counts the bytes. Headers are added in `RequestContextMiddleware`'s `send` wrapper. Logging: add `bff` to `_SENSITIVE_KEY`, and add an email regex replaced by `[REDACTED]` in `_redact_string`.

- [ ] **Step 4: Run `make check`.** Expected: all pass.

- [ ] **Step 5: Commit** `git commit -m "Guard /api/v1 with the BFF key, add security headers, body limit and redaction fixes"`

---

### Task 2: Access-level declarations and the route table test

Covers TB-07.

**Files:**
- Create: `app/core/access.py`, `tests/unit/test_access_levels.py`

**Interfaces:**
- Produces:
  - `class Access(StrEnum): PUBLIC = "public"; VISITOR = "visitor"; SUPERADMIN = "superadmin"; WEBHOOK = "webhook"`
  - `def declare(level: Access) -> Any` — returns `Depends(marker)` for the level's marker function.
  - `def register_access(dependency: Callable[..., Any], level: Access) -> None` — marks an auth dependency (Task 7 registers `current_visitor` as `VISITOR`).
  - `def route_access(route: APIRoute) -> set[Access]` — walks `route.dependant` recursively.
  - `CONTRACT_SECURITY = {None: PUBLIC, "visitorBearer": VISITOR, "adminBearer": SUPERADMIN, "[]": WEBHOOK}` mapping logic lives in the test.

- [ ] **Step 1: Write the failing tests**

```python
def test_every_api_route_declares_exactly_one_access_level():
    app = create_app(make_settings())
    for route in api_routes(app):            # APIRoute with path under /api/v1
        assert len(route_access(route)) == 1, route.path

def test_declared_level_matches_contract_security():
    # for each implemented route+method, find the contract operation
    # (path minus /api/v1); expected level from its `security`
    # (absent -> PUBLIC, visitorBearer -> VISITOR, adminBearer -> SUPERADMIN, [] -> WEBHOOK)

def test_every_api_route_exists_in_the_contract():
    # no undocumented endpoint: (method, path) must be in openapi.yaml

def test_undeclared_route_is_detected():
    app = FastAPI(); app.add_api_route("/api/v1/x", lambda: None)
    assert route_access(only_route(app)) == set()
```

- [ ] **Step 2: Run them.** Expected: the import fails, so FAIL.
- [ ] **Step 3: Implement `app/core/access.py`.**
- [ ] **Step 4: Run `make check`.** Expected: pass. The first three tests pass trivially until Task 8 adds routes; the fourth proves the detector works.
- [ ] **Step 5: Commit** `git commit -m "Declare an access level on every endpoint, checked against the contract"`

---

### Task 3: Clock, tokens, passwords, breach check, settings

Covers SS-02, DS-01, VA-01 (D3), D8, D9.

**Files:**
- Create: `app/core/clock.py`, `app/core/security.py`, `app/core/passwords.py`, `app/core/services.py`
- Modify: `app/core/config.py`, `.env.example`, `README.md` (env table), `tests/helpers.py`, `app/main.py`
- Test: `tests/unit/test_security.py`, `tests/unit/test_passwords.py`, `tests/unit/test_config.py`

**Interfaces:**
- Produces:
  - `class Clock(Protocol): def now(self) -> datetime` (aware UTC); `class SystemClock`
  - `class TokenPrefix(StrEnum): VISITOR_ACCESS = "hst_va_"; VISITOR_REFRESH = "hst_vr_"; VERIFY_EMAIL = "hst_ve_"; RESET_PASSWORD = "hst_vp_"`
  - `def new_token(prefix: TokenPrefix) -> str` — `prefix + secrets.token_urlsafe(32)`
  - `def hash_token(token: str) -> bytes` — SHA-256 digest, 32 bytes
  - `def derive_token(key: SecretStr, parent: str, label: str, prefix: TokenPrefix) -> str` — `prefix + urlsafe_b64(HMAC-SHA256(key, f"{label}:{parent}"))`, no padding
  - `def secrets_equal(a: bytes | str, b: bytes | str) -> bool`
  - `def ip_prefix(ip: str) -> str` — IPv4 `/24`, IPv6 `/48`, e.g. `"203.0.113.0/24"`
  - `class PasswordHasher(time_cost: int, memory_kib: int)`: `async hash(password: str) -> str`; `async verify(stored: str | None, password: str) -> bool` (None → verify against a dummy hash, return False); `needs_rehash(stored: str) -> bool`. Uses `asyncio.to_thread`.
  - `class BreachChecker(Protocol): async def is_breached(self, password: str) -> bool`
  - `class HibpBreachChecker(client: httpx.AsyncClient)` — `GET https://api.pwnedpasswords.com/range/{sha1[:5]}` with header `Add-Padding: true`, timeout 2 s; any error → log `breach_check_unavailable`, return False.
  - `class DisabledBreachChecker` — always False.
  - `@dataclass class Services: clock: Clock; hasher: PasswordHasher; breach_checker: BreachChecker`; `def build_services(settings: Settings) -> Services`
  - `create_app(settings=None, *, services: Services | None = None)` stores `app.state.services`.
  - Changed setting: `visitor_session_days` default 14 → 30 (A§5: 30 days sliding), and `VISITOR_SESSION_DAYS=30` in `.env.example`. **Pending your approval.**
  - New settings: `session_token_key: SecretStr` (required, placeholder and ≥32-char checks like the other secrets), `visitor_session_absolute_days: int = 90 (ge=1, le=365)`, `password_hash_time_cost: int = 3`, `password_hash_memory_kib: int = 65536`, `breach_check_enabled: bool = True`, `smtp_security: Literal["none", "starttls", "tls"] = "none"` (production refuses `"none"`).
  - `tests/helpers.py`: `make_settings` sets `session_token_key`, `password_hash_time_cost=1`, `password_hash_memory_kib=8192`, `breach_check_enabled=False`; `class FakeClock(now: datetime)` with `advance(**timedelta_kwargs)`; `class StaticBreachChecker(breached: set[str])`.

- [ ] **Step 1: Write the failing tests**

```python
def test_new_token_has_prefix_and_256_bits(): ...  # startswith "hst_va_", len == 7 + 43
def test_hash_token_is_32_bytes_and_stable(): ...
def test_derive_token_is_deterministic_and_key_bound(): ...  # same inputs equal; other key or label differs
def test_ip_prefix_v4_and_v6(): ...  # "203.0.113.9" -> "203.0.113.0/24"; "2001:db8:1:2::1" -> "2001:db8:1::/48"
async def test_hasher_roundtrip_and_argon2id(): ...  # hash startswith "$argon2id$"; verify True; wrong False
async def test_verify_with_no_stored_hash_runs_argon2(
    monkeypatch,
): ...  # spy: argon2 verify called once, result False
async def test_hibp_detects_breached_password(): ...  # httpx.MockTransport returns suffix line for "password1234"
async def test_hibp_sends_only_five_char_prefix(): ...  # request path ends with the 5-char prefix, no password
async def test_hibp_fails_open_on_timeout(): ...  # transport raises httpx.ReadTimeout -> False
def test_session_token_key_placeholder_refused_outside_development(): ...
def test_production_refuses_plain_smtp(): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** the files above, and add `SESSION_TOKEN_KEY`, `VISITOR_SESSION_ABSOLUTE_DAYS`, `BREACH_CHECK_ENABLED` and `SMTP_SECURITY` to `.env.example` and the README.
- [ ] **Step 4: Run `make check`.** Expected: pass.
- [ ] **Step 5: Commit** `git commit -m "Add token, password and breach-check primitives and their settings"`

---

### Task 4: Redis rate limiter

Covers RL-01, RL-02, RL-03, RL-04, RL-07.

**Files:**
- Create: `app/core/ratelimit.py`, `tests/integration/test_ratelimit.py`
- Modify: `tests/integration/conftest.py`. The limiter is not in `Services`: it needs Redis, so it is built per request from `app.state.redis`.

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Limit: name: str; limit: int; window_s: int`
  - `class RateLimiter(redis: Redis, *, fail_open: bool)`:
    - `async hit(limit: Limit, subject: str) -> None` — atomic Lua `INCR` + `EXPIRE` on first hit; over the limit → `RateLimitedError(retry_after=ceil(ttl))`.
    - `async check_blocked(scope: str, subject: str) -> None` — a block key exists → `RateLimitedError(retry_after=ceil(pttl/1000))`.
    - `async record_failure(scope: str, subject: str, *, free: int = 2, max_failures: int = 5, window_s: int = 900, cap_s: int = 300) -> None` — failure *f* within the window; *f* > `free` → block `min(2 ** (f - free), cap_s)` s; *f* ≥ `max_failures` → block for the rest of the window. One Lua script.
    - `async reset(scope: str, subject: str) -> None`
  - Keys: `f"rl:{name}:{sha256(subject).hexdigest()[:32]}"`, so Redis never holds an email or IP.
  - Redis errors: with `fail_open=True`, log `rate_limit_unavailable` and allow; with `fail_open=False`, raise `AppError(status_code=503, code=ErrorCode.SERVER)`.
  - `def visitor_limiter(request: Request) -> RateLimiter` (fail open) dependency.
- Fixture added to `tests/integration/conftest.py`: `redis_client` (flushes the DB before each test).

- [ ] **Step 1: Write the failing tests**

```python
async def test_hit_allows_up_to_limit_then_429_with_retry_after(redis_client):
    ...
    # Limit("t", 3, 60): 3 hits ok, 4th raises RateLimitedError, 1 <= retry_after <= 60


async def test_parallel_hits_never_exceed_limit(redis_client):
    ...
    # 50 concurrent hits on Limit("p", 10, 60) -> exactly 10 succeed


async def test_progressive_block_grows_then_locks_for_window(redis_client):
    ...
    # failures 1-2 no block; 3 -> retry_after 2; 4 -> 4; 5 -> block ~ window remaining (>= 890)


async def test_reset_clears_failures_and_block(redis_client): ...
async def test_keys_hold_no_subject_text(redis_client): ...  # no key contains "asha@example.com"
async def test_fail_open_when_redis_is_down(): ...  # limiter on redis://127.0.0.1:1 -> no raise
async def test_fail_closed_when_redis_is_down(): ...  # fail_open=False -> AppError 503
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `make check`.** Expected: pass.
- [ ] **Step 5: Commit** `git commit -m "Add an atomic Redis rate limiter with progressive blocks"`

---

### Task 5: Outbox, mailer and worker wiring

Covers DS-06, VA-05.

**Files:**
- Create: `app/core/mail.py`, `app/core/outbox.py`, `migrations/versions/20261222_0002_outbox.py`, `tests/integration/test_outbox.py`, `tests/integration/test_mail.py`
- Modify: `app/worker.py` (startup builds `Database`, `SmtpMailer`, `SystemClock`; registers `relay_outbox`, `process_outbox`; `CronJob(relay_outbox, cron="* * * * *")`), `app/main.py` (lifespan creates `app.state.queue`), `migrations/env.py` (import models so metadata is complete), `tests/integration/conftest.py`, `tests/integration/test_services.py`

**Interfaces:**
- Produces:
  - Table `outbox_messages`: `id uuid pk`, `kind varchar(100) not null`, `payload jsonb not null`, `created_at timestamptz not null default now()`, `processed_at timestamptz null`, `attempts int not null default 0 check (attempts >= 0)`, `last_error varchar(200) null`; partial index on `created_at` where `processed_at is null`.
  - `@dataclass(frozen=True) class EmailMessage: to: str; subject: str; text: str`
  - `class Mailer(Protocol): async def send(self, message: EmailMessage) -> None`
  - `class SmtpMailer(settings: Settings)` — `aiosmtplib.send`; `smtp_security` maps to `start_tls`/`use_tls`; logs `email_sent` with `kind` only, never the address.
  - `async def add_outbox_message(session: AsyncSession, kind: str, payload: dict[str, str]) -> UUID` (repository function; the caller's service commits)
  - `@dataclass class OutboxContext: session: AsyncSession; mailer: Mailer; settings: Settings; clock: Clock`
  - `OutboxHandler = Callable[[OutboxContext, dict[str, str]], Awaitable[None]]`; `def register_handler(kind: str, handler: OutboxHandler) -> None`
  - `async def process_message(db: Database, deps: OutboxDeps, message_id: UUID) -> bool` — `SELECT ... FOR UPDATE SKIP LOCKED`; already processed or locked → False; runs the handler and sets `processed_at` in one transaction; on handler error rolls back, then increments `attempts` and stores `type(exc).__name__` in `last_error` in a new transaction and re-raises.
  - `async def drain_outbox(db: Database, deps: OutboxDeps, limit: int = 100) -> int` — processes pending messages in order, returns the count (tests and the relay use it).
  - SAQ jobs: `relay_outbox(ctx)` enqueues `process_outbox` with `key=f"outbox:{id}"` per pending id; `process_outbox(ctx, *, message_id: str)`.
  - `async def kick_relay(queue: Queue) -> None` — best effort `enqueue(queue, "relay_outbox")`; Redis errors are logged as `outbox_kick_failed` and swallowed.
  - `@dataclass class OutboxDeps: mailer: Mailer; settings: Settings; clock: Clock`
- Test helpers: `class RecordingMailer` in `tests/helpers.py` (keeps `sent: list[EmailMessage]`).
- Fixtures: `migrated_db` (session scope: `alembic upgrade head` once), and `db` (per test: `TRUNCATE` every table except `alembic_version`, `RESTART IDENTITY CASCADE`). `test_migrations_upgrade_downgrade_upgrade` moves to its own database `chautari_migrations`, created through the admin connection, and now expects head `"0003"` after Task 6 (here `"0002"`).

- [ ] **Step 1: Write the failing tests**

```python
async def test_message_processed_once(db):
    ...
    # register "test.kind" handler appending payload to a list; add + commit;
    # drain_outbox -> 1, handler called once; drain again -> 0


async def test_handler_failure_keeps_message_pending_and_counts_attempt(db):
    ...
    # handler raises RuntimeError -> processed_at null, attempts 1, last_error "RuntimeError"


async def test_concurrent_processing_runs_handler_once(db):
    ...
    # asyncio.gather(process_message x2 on one id) -> handler called once


async def test_message_added_in_rolled_back_transaction_never_runs(db): ...
async def test_kick_relay_swallows_redis_errors(): ...  # queue on redis://127.0.0.1:1
async def test_smtp_mailer_delivers_to_mailpit(mailpit):
    ...
    # testcontainers DockerContainer("axllent/mailpit:v1.35.1"); send; GET /api/v1/messages -> 1 with subject
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement**, including migration `0002`, with downgrade dropping the table.
- [ ] **Step 4: Run `make check`.** Expected: pass, including the migration test on its own database.
- [ ] **Step 5: Commit** `git commit -m "Add the outbox, SMTP mailer and worker relay"`

---

### Task 6: Visitor data model

Covers DS-02, VA-02, SS-01, SS-11.

**Files:**
- Create: `app/modules/visitors/__init__.py`, `models.py`, `repository.py`, `migrations/versions/20261222_0003_visitors.py`, `tests/integration/test_visitor_schema.py`
- Modify: `migrations/env.py`, `tests/integration/test_services.py` (head `"0003"`)

**Interfaces:**
- Produces tables (all ids `uuid` from `new_id()`, all times `timestamptz`):
  - `visitors`: `email varchar(254) not null unique` + `check (email = lower(email))`, `full_name varchar(80) not null`, `phone varchar(16) null`, `country char(2) not null`, `password_hash text null`, `status varchar(10) not null default 'active' check in ('active','disabled')`, `email_verified_at`, `terms_accepted_at not null`, `terms_version varchar(20) not null`, `created_at`, `updated_at`, `last_login_at`, `deleted_at`; `check (deleted_at is not null or (phone is not null and password_hash is not null))`.
  - `visitor_sessions`: `visitor_id fk restrict`, `created_at`, `last_seen_at`, `absolute_expires_at`, `revoked_at null`, `revoked_reason varchar(30) null`, `user_agent varchar(200) null`, `ip_prefix varchar(50) not null`; index `(visitor_id)`.
  - `visitor_session_tokens`: `session_id fk cascade`, `kind varchar(7) check in ('access','refresh')`, `token_hash bytea not null unique check (octet_length(token_hash) = 32)`, `parent_id fk self null`, `expires_at not null`, `created_at`, `rotated_at null`.
  - `visitor_action_tokens`: `visitor_id fk cascade`, `purpose varchar(20) check in ('verify_email','reset_password')`, `token_hash bytea unique check (octet_length = 32)`, `expires_at`, `created_at`, `used_at null`, `superseded_at null`.
- Repository `VisitorRepository(session: AsyncSession)` (only queries, no commits):
  - `insert_if_absent(**fields) -> UUID | None` (`INSERT ... ON CONFLICT (email) DO NOTHING RETURNING id`)
  - `by_email(email: str) -> Visitor | None`, `by_id(id: UUID) -> Visitor | None`
  - `add_session(...) -> VisitorSession`, `add_token(...) -> VisitorSessionToken`
  - `token_for_update(token_hash: bytes, kind: str) -> VisitorSessionToken | None` (`FOR UPDATE`)
  - `access_context(token_hash: bytes) -> tuple[VisitorSessionToken, VisitorSession, Visitor] | None`
  - `children_of(token_id: UUID) -> list[VisitorSessionToken]`
  - `revoke_sessions(visitor_id: UUID, *, reason: str, now: datetime, except_session: UUID | None = None) -> int`
  - `revoke_session(session_id: UUID, *, reason: str, now: datetime) -> None`
  - `has_seen_device(visitor_id: UUID, user_agent: str | None, ip_prefix: str, exclude: UUID) -> bool`
  - `supersede_action_tokens(visitor_id, purpose, now) -> None`, `add_action_token(...)`, `action_token_for_update(token_hash, purpose) -> VisitorActionToken | None`

- [ ] **Step 1: Write the failing tests**: database constraints, proven with raw inserts.

```python
async def test_uppercase_email_rejected_by_database(db): ...  # IntegrityError
async def test_duplicate_email_rejected(db): ...
async def test_active_visitor_needs_phone_and_password_hash(db): ...
async def test_unknown_status_rejected(db): ...
async def test_token_hash_must_be_32_bytes(db): ...
async def test_insert_if_absent_returns_none_for_existing_email(db): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement** the models, the repository and migration `0003`, with downgrade dropping the four tables in reverse order.
- [ ] **Step 4: Run `make check`.** Expected: pass, including up/down/up.
- [ ] **Step 5: Commit** `git commit -m "Add visitor, session and action-token tables"`

---

### Task 7: Sessions: issue, authenticate, rotate, revoke

Covers SS-02, SS-03, SS-05, SS-08, SS-09, SS-10, SS-11, plus Review Focus 1 and 5.

**Files:**
- Create: `app/modules/visitors/sessions.py`, `tests/integration/test_visitor_sessions.py`

**Interfaces:**
- Consumes: Task 3 primitives, Task 6 repository.
- Produces:
  - `@dataclass(frozen=True) class IssuedTokens: access_token: str; access_expires_at: datetime; refresh_token: str; refresh_expires_at: datetime`
  - `@dataclass(frozen=True) class CurrentVisitor: visitor: Visitor; session_id: UUID`
  - `class SessionService(repo: VisitorRepository, settings: Settings, clock: Clock)`:
    - `async create(visitor: Visitor, meta: RequestMeta) -> tuple[VisitorSession, IssuedTokens]` — random tokens (`new_token`); access +15 min; `absolute_expires_at = now + visitor_session_absolute_days`; refresh expiry = `min(now + visitor_session_days, absolute)`.
    - `async authenticate(access_token: str) -> CurrentVisitor` — unknown → `unauthorized`; expired token, revoked session, absolute passed, visitor disabled or deleted → `session_expired`. Updates `last_seen_at` at most once a minute.
    - `async rotate(refresh_token: str) -> IssuedTokens` — locks the row. Not yet rotated → children `derive_token(key, refresh_token, "access"|"refresh", prefix)`, inserted with `parent_id`; sets `rotated_at`. Rotated ≤30 s ago → recompute, check the children's hashes match, return them with their stored expiries. Rotated >30 s ago → `revoke_session(reason="refresh_reuse")`, raise `session_expired`.
    - `async revoke(session_id: UUID, reason: str) -> None`, `async revoke_all(visitor_id: UUID, reason: str, *, keep: UUID | None = None) -> None`
  - `async def current_visitor(request: Request, session: SessionDep) -> CurrentVisitor` — reads `Authorization: Bearer hst_va_...`; any other scheme or prefix → 401 `unauthorized`. Registered with `register_access(current_visitor, Access.VISITOR)`. `CurrentVisitorDep = Annotated[CurrentVisitor, Depends(current_visitor)]`.
  - Reasons: `"logout"`, `"logout_all"`, `"password_change"`, `"password_reset"`, `"refresh_reuse"`, `"account_deleted"`, `"disabled"`.

- [ ] **Step 1: Write the failing tests** (with `FakeClock`, real PostgreSQL)

```python
async def test_access_token_works_until_15_minutes(db): ...  # +14m59s ok; +15m01s session_expired
async def test_rotation_returns_new_pair_and_old_access_still_bounded(db): ...
async def test_retry_within_30s_returns_identical_pair(
    db,
): ...  # rotate twice at +10s -> equal IssuedTokens
async def test_reuse_after_30s_revokes_family(
    db,
): ...  # +31s -> session_expired; new access now fails
async def test_parallel_rotation_same_token_gives_same_pair(
    db,
): ...  # asyncio.gather on two sessions
async def test_refresh_expiry_slides_but_never_passes_absolute(db):
    ...
    # rotate every 29 days: expiry = now+30d until capped at created+90d; after 90d -> session_expired


async def test_disabled_visitor_token_is_session_expired(db): ...
async def test_deleted_visitor_token_is_session_expired(db): ...
async def test_revoke_all_keep_current(db): ...  # other sessions die, kept one works
async def test_unknown_token_is_unauthorized_not_expired(db): ...
async def test_database_holds_no_raw_token(db): ...  # raw token bytes absent from all token rows
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `make check`.** Expected: pass.
- [ ] **Step 5: Commit** `git commit -m "Add visitor sessions with rotation, grace window and reuse detection"`

---

### Task 8: Signup, email verification, resend

Covers VA-01, VA-02, VA-03, VA-05, VA-06, VA-07, VA-08, VA-12, plus Review Focus 2 and 4.

**Files:**
- Create: `app/modules/visitors/schemas.py`, `service.py`, `emails.py`, `limits.py`, `router.py`, `tests/integration/test_visitor_signup.py`
- Modify: `app/main.py` (`build_api_router` includes `visitors.router`), `app/worker.py` (imports `app.modules.visitors.emails` so its handlers register)

**Interfaces:**
- Produces:
  - Schemas (contract names): `SignupIn`, `TokenIn`, `EmailIn`, `LoginIn`, `RefreshIn`, `ResetPasswordIn`, `ChangePasswordIn`, `PasswordConfirmIn`, `ProfileUpdateIn` (all `extra="forbid"`; email fields `EmailStr` with `max_length=254`, lowercased and stripped by a validator); `VisitorOut`, `TokenPairOut`, `VisitorSessionOut` (camelCase aliases to match the contract: `fullName`, `emailVerifiedAt`, `accessTokenExpiresAt` and so on).
  - `limits.py` constants: `LOGIN_IP = Limit("login_ip", 20, 900)`, `LOGIN_NETWORK = Limit("login_net", 100, 3600)`, `EMAIL_SEND_PER_EMAIL = Limit("email_send", 3, 3600)`, `EMAIL_SEND_PER_IP = Limit("email_send_ip", 10, 3600)`, `TOKEN_IP = Limit("token_ip", 20, 900)`, `REFRESH_IP = Limit("refresh_ip", 60, 60)`; failure scopes `"login"` (subject `f"{email}|{ip}"`) and `"password_confirm"` (subject visitor id).
  - `class VisitorAuthService(session: AsyncSession, services: Services, settings: Settings, limiter: RateLimiter, queue: Queue)` with, in this task, `signup(data: SignupIn, meta: RequestMeta) -> None`, `verify_email(token: str, meta: RequestMeta) -> tuple[Visitor, IssuedTokens]`, `resend_verification(email: str, meta: RequestMeta) -> None`. Each commits, then calls `kick_relay(queue)`.
  - Outbox kinds and handlers in `emails.py`: `visitor.verify_email {visitor_id}`, `visitor.account_exists {visitor_id}`, `visitor.resend_verification {email}` (sends only if the visitor exists, is active, not deleted and unverified). Handlers supersede earlier tokens of the purpose, insert a new hashed `hst_ve_` token (24 h), and send a link `f"{settings.frontend_url}/verify-email#token={token}"`.
  - Router: `POST /auth/signup` → 202 empty; `POST /auth/verify-email` → 200 `VisitorSessionOut`; `POST /auth/resend-verification` → 202. All declare `Access.PUBLIC`.
  - Signup order, the same for new and known emails: limits → breach check (`fields=[FieldError(path="password", code="breached", ...)]`) → `hasher.hash` → `insert_if_absent` → outbox message (`verify_email` or `account_exists`) → commit.

- [ ] **Step 1: Write the failing tests** (API through `client` with the BFF key header; `drain_outbox` with `RecordingMailer` to deliver email)

```python
async def test_signup_then_verify_signs_in(client, db):
    ...
    # 202 with empty body; drain -> 1 email to the address; token from the link fragment;
    # POST verify-email -> 200 VisitorSession, visitor.emailVerifiedAt set


async def test_signup_known_email_same_response_and_sends_account_exists(client, db):
    ...
    # second signup (other case + spaces) -> 202 identical body; one visitor row; email subject "account exists"


async def test_concurrent_signups_one_row(client, db): ...  # gather 2 -> both 202, one row
async def test_breached_password_rejected(
    client, db
): ...  # StaticBreachChecker -> 422 field code "breached"
async def test_signup_rejects_unknown_fields(
    client,
): ...  # {"role": "superadmin", ...} -> 422 extra_forbidden
async def test_signup_requires_accept_terms_true(client): ...
async def test_verify_token_single_use_and_expires_after_24h(client, db): ...  # FakeClock
async def test_new_verification_token_supersedes_old(client, db): ...
async def test_resend_same_response_for_unknown_email(client, db): ...  # 202; drain sends nothing
async def test_signup_rate_limit_3_per_email_per_hour(client, db): ...  # 4th -> 429 Retry-After
async def test_no_email_or_token_in_logs(client, db, capsys): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `make check`.** The Task 2 route tests must now pass against the three real routes.
- [ ] **Step 5: Commit** `git commit -m "Add visitor signup and email verification"`

---

### Task 9: Login, refresh, logout, logout-all, new-device email

Covers VA-04, VA-11, RL-01, RL-02, RL-06, RL-07, SS-09, plus Review Focus 3.

**Files:**
- Modify: `service.py`, `router.py`, `emails.py`
- Create: `tests/integration/test_visitor_login.py`

**Interfaces:**
- Produces:
  - `VisitorAuthService.login(email: str, password: str, meta: RequestMeta) -> tuple[Visitor, IssuedTokens]`: `check_blocked("login", f"{email}|{ip}")` → `hit(LOGIN_IP, ip)` → `hit(LOGIN_NETWORK, ip_prefix(ip))` → `by_email` → `hasher.verify(visitor.password_hash if visitor else None, password)`. Success needs the password to match, `email_verified_at`, `status == "active"` and no `deleted_at`. On failure: `record_failure` and raise 401 `invalid_credentials`. On success: `reset`, rehash if `needs_rehash`, `SessionService.create`, `last_login_at = now`, and if the visitor has earlier sessions and `not has_seen_device(...)`, add outbox `visitor.new_device {visitor_id, session_id}`.
  - `refresh(refresh_token: str, meta: RequestMeta) -> IssuedTokens` (`hit(REFRESH_IP, ip)`), `logout(current: CurrentVisitor, refresh_token: str) -> None`, `logout_all(current: CurrentVisitor) -> None`.
  - Routes: `POST /auth/login` → 200 `VisitorSessionOut`; `POST /auth/refresh` → 200 `TokenPairOut`; `POST /auth/logout` → 204 (`CurrentVisitorDep`); `POST /auth/logout-all` → 204 (`CurrentVisitorDep`).
  - The new-device email names the time, the user agent and the IP prefix, never the full IP.

- [ ] **Step 1: Write the failing tests**

```python
async def test_login_success_returns_session(client, verified_visitor): ...
async def test_wrong_password_unknown_email_unverified_disabled_all_identical(client, db):
    ...
    # four cases -> 401, identical JSON except requestId


async def test_unknown_email_still_runs_argon2(
    client, db, monkeypatch
): ...  # spy on PasswordHasher.verify with None
async def test_progressive_delay_then_429(client, verified_visitor):
    ...
    # failures 1-2 -> 401; 3rd failure -> 401, then next attempt 429 Retry-After 2


async def test_failures_from_other_ip_do_not_block_owner(
    client, verified_visitor
): ...  # X-Client-IP differs
async def test_login_ip_limit_20_per_15_min(client, db): ...
async def test_login_works_with_redis_down(db, integration_settings): ...  # redis_url port 1 -> 200
async def test_new_device_email_on_second_device_only(client, verified_visitor, db): ...
async def test_refresh_endpoint_rotates(client, verified_visitor): ...
async def test_logout_revokes_family_and_logout_all_revokes_every_session(
    client, verified_visitor
): ...
async def test_admin_style_or_malformed_bearer_is_401(
    client,
): ...  # "Bearer hst_aa_x" -> 401 unauthorized
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement**, and add the fixture `verified_visitor` (signup, drain, verify; returns email, password, tokens) to the integration conftest.
- [ ] **Step 4: Run `make check`.** Expected: pass.
- [ ] **Step 5: Commit** `git commit -m "Add visitor login, refresh and logout with rate limits"`

---

### Task 10: Forgot, reset and change password

Covers VA-03, VA-06, VA-07, SS-10.

**Files:**
- Modify: `service.py`, `router.py`, `emails.py`
- Create: `tests/integration/test_visitor_passwords.py`

**Interfaces:**
- Produces:
  - `forgot_password(email: str, meta: RequestMeta) -> None` — limits, then outbox `visitor.forgot_password {email}` whether or not the account exists. The handler sends a `hst_vp_` token (30 min) only to an active, not-deleted visitor; link `f"{frontend_url}/reset-password#token={token}"`.
  - `reset_password(token: str, password: str, meta: RequestMeta) -> None` — `hit(TOKEN_IP, ip)`, locked token lookup (unused, not superseded, not expired, else 401 `unauthorized`), breach check, new hash, `email_verified_at` set if null, `used_at`, `revoke_all(reason="password_reset")`.
  - `change_password(current: CurrentVisitor, current_password: str, new_password: str) -> None` — `check_blocked("password_confirm", id)`; wrong password → `record_failure`, 401 `invalid_credentials`; breach check; new hash; `revoke_all(reason="password_change", keep=current.session_id)`.
  - Routes: `POST /auth/forgot-password` → 202; `POST /auth/reset-password` → 204; `POST /auth/change-password` → 204 (`CurrentVisitorDep`).

- [ ] **Step 1: Write the failing tests**

```python
async def test_forgot_password_identical_for_unknown_email(
    client, db
): ...  # 202 both; drain: 1 email only for known
async def test_reset_flow_revokes_all_sessions(client, verified_visitor): ...
async def test_reset_token_expires_after_30_minutes(client, verified_visitor, fake_clock): ...
async def test_reset_token_single_use(client, verified_visitor): ...
async def test_reset_verifies_unverified_email(client, db): ...
async def test_change_password_keeps_current_session_only(client, verified_visitor): ...
async def test_change_password_wrong_current_is_401_and_limited(client, verified_visitor): ...
async def test_new_password_breached_rejected(client, verified_visitor): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `make check`.** Expected: pass.
- [ ] **Step 5: Commit** `git commit -m "Add visitor password reset and change"`

---

### Task 11: Profile: read, update, delete

Covers VA-09, VA-10, AC-02, AC-03.

**Files:**
- Modify: `service.py`, `router.py`, `repository.py` (`anonymise(visitor_id, now)`)
- Create: `tests/integration/test_visitor_profile.py`

**Interfaces:**
- Produces:
  - `get_me(current) -> Visitor`; `update_me(current, data: ProfileUpdateIn) -> Visitor` (only `full_name`, `phone`, `country`; bumps `updated_at`); `delete_me(current, password: str) -> None` (password check like `change_password`, then `anonymise`: `email = f"deleted-{id}@deleted.invalid"`, `full_name = "Deleted visitor"`, `phone = NULL`, `password_hash = NULL`, `status = "disabled"`, `deleted_at = now`; then `revoke_all(reason="account_deleted")`).
  - Routes: `GET /auth/me` → 200 `VisitorOut`; `PATCH /auth/me` → 200 `VisitorOut`; `DELETE /auth/me` → 204. All `CurrentVisitorDep`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_me_returns_contract_fields_only(client, verified_visitor):
    ...
    # keys == {id,email,fullName,phone,country,emailVerifiedAt,status,createdAt,lastLoginAt}


async def test_update_rejects_email_status_and_unknown_fields(
    client, verified_visitor
): ...  # 422 extra_forbidden
async def test_update_changes_profile(client, verified_visitor): ...
async def test_delete_needs_password_anonymises_and_revokes(client, verified_visitor, db):
    ...
    # wrong password 401; right 204; row anonymised; old token 401; login with old email 401;
    # signup with the old email now works (new row)


async def test_me_without_token_is_401(client): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `make check`.** Expected: pass.
- [ ] **Step 5: Commit** `git commit -m "Add visitor profile read, update and anonymising delete"`

---

### Task 12: Contract check, docs, live run

**Files:**
- Create: `tests/unit/test_contract_auth.py`
- Modify: `docs/api/backend-security-requirements.md` (statuses of the covered IDs), `README.md`, `docs/api/openapi.generated.json` (`make openapi`), `.gitleaks.toml` (rule for `hst_(va|vr|ve|vp|aa|ar|am)_[A-Za-z0-9_-]{43}`)

- [ ] **Step 1: Write the failing test** `test_auth_operations_match_contract`. For every `/auth/*` operation in `openapi.yaml`: the generated schema has the same method, path and success status code, and request bodies have the same required properties.
- [ ] **Step 2: Run it.** Expected: FAIL until the generated file is refreshed.
- [ ] **Step 3: Refresh** with `make openapi`, update the statuses, README and gitleaks rule, and prove the rule catches a planted `hst_va_` token in a throwaway repo under `~/.cache` (then delete it).
- [ ] **Step 4: Run everything.** `make check`, `make audit`, `make secrets`. Then a live run: `make up && make migrate`, `make dev` and `make worker`. Use curl with `X-BFF-Key` to sign up, read the email in Mailpit (`http://localhost:8026`), verify, log in, refresh, `GET /auth/me`, and log out. Expected: each status as in the contract; no email or token in the API or worker logs.
- [ ] **Step 5: Commit** `git commit -m "Check visitor auth against the contract and update the docs"`
