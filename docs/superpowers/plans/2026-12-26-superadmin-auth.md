# Superadmin Auth Implementation Plan (group 2 of 8)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A superadmin created on the server's command line can sign in with a password and a TOTP code, and every step is audited.

**Architecture:** A new `app/modules/admins` module (router, service, repository) with its own tables, token prefixes and access dependency; nothing is shared with visitor sessions except the pure helpers in `app/core`. A new `app/modules/audit` module owns the append-only log; other modules call its service. Emails go through the outbox.

**Tech Stack:** FastAPI, SQLAlchemy 2.1 async, Redis limits (fail closed), Argon2id, Typer. One new dependency: `cryptography` (51.0.1 on PyPI, 2026-12-26) for Fernet, which `MFA_ENCRYPTION_KEY` is already checked for. TOTP (RFC 6238) is about ten lines of standard library `hmac`, tested with the RFC's vectors, so no library is added for it.

**Spec:** `docs/api/frontend-security-requirements.md` §2–§9 (F§n, wins on conflict), `docs/api/backend-security-requirements.md` (SS, SA, RL, AU), `docs/api/openapi.yaml` `/admin/auth/*`.

## Decisions needed before work starts

| # | Question | Recommendation |
|---|---|---|
| Q1 | **CAPTCHA.** F§4 says every failure after the third must set `captchaRequired`. Our D4 says never, until a provider exists. | Keep D4. With no provider, the flag would ask people for something they cannot do. The growing waits still apply. |
| Q2 | **Command names.** Your brief says `admin:create`; the README says `superadmin create`. | Your brief: `chautari admin:create`, `admin:reset-password`, `admin:reset-mfa`, plus `admin:disable`, which F§2 requires. The README changes. |
| Q3 | **Audit log order.** Logins and commands must be audited, but the audit log is group 3. | Build its table and writer here (Task 1). Group 3 keeps the read endpoints, filters and one-year clean-up. |
| Q4 | **Append only.** Table permissions do not stop the test role (a superuser), and may not stop the application role either. | A database trigger refuses every update and truncate, and every delete of an entry younger than one year. Separate database roles stay a deployment step. |
| Q5 | **What counts as activity** for the 15-minute idle limit? | Any request with a valid access token, as F§6 says. Refreshing a token does not count by itself, so a forgotten tab that only refreshes still times out. |

Not in this group: changing the password, new recovery codes, the sessions list and moving to a new authenticator (group 7), and `GET /admin/audit-logs` (group 3).

## Proposed contract changes

None. Two facts for the frontend: admin sign-in answers 503 `server` when Redis is down (SA-11), and `/admin/auth/mfa/verify` answers 403 when the account has not enrolled, as its mock does today.

## Global Constraints

- One commit per task on `feat/admin-auth`; `make check` passes before each commit. Push only when asked. Never print or commit a `.env` value.
- No HTTP endpoint creates a superadmin, grants the role, or resets a password or MFA.
- PostgreSQL 16 locally: no 18-only feature. IDs from `app.core.ids.new_id()`.
- Lifetimes: challenge 5 min; access 5 min; idle 15 min; absolute 8 h; re-auth 5 min; refresh grace 30 s; enrolment window 24 h.
- Token prefixes: `hst_aa_` access, `hst_ar_` refresh, `hst_am_` challenge. Only SHA-256 hashes are stored.
- Limits, all failing closed (503): 20 per IP and 100 per network per 15 min and per hour as for visitors; progressive wait per account and IP (5 in 15 min); 5 codes per challenge.
- Every admin login, code, enrolment, re-auth, refresh-reuse and logout writes an audit entry, failures included. The entry of a failure is committed before the error is raised.
- Audit entries never hold an email, password, code, token or full IP.

## Review Focus

1. The same TOTP code used for login and then at once for re-auth → refused; the next code works. (Tasks 4, 5)
2. An admin leaves a tab open that only refreshes → signed out after 15 minutes. (Task 5)
3. Two browsers send the same recovery code at the same moment → one gets in. (Task 4)
4. A failed login → the audit entry is there although the request ended in an error. (Task 3)
5. `admin:create` for an email that already exists → a clear message, exit code 1, nothing changed. (Task 2)

## File map

| File | Responsibility |
|---|---|
| `app/core/totp.py` | Secrets, codes, the matching time step |
| `app/core/crypto.py` | Encrypting the TOTP secret with `MFA_ENCRYPTION_KEY` |
| `app/modules/audit/{models,repository,service}.py` | The log's table and its writer |
| `app/modules/admins/models.py` | `admin_users`, `admin_sessions`, `admin_session_tokens`, `admin_mfa_challenges`, `admin_recovery_codes` |
| `app/modules/admins/{schemas,repository,service,sessions,router,emails,limits}.py` | As in `visitors` |
| `app/modules/admins/commands.py` | The `admin:*` commands, registered by `app/cli.py` |
| `migrations/versions/20261226_0005_audit_log.py`, `…_0006_admins.py` | Schema |

---

### Task 1: Audit log table and writer

Covers AU-01, AU-03 (F§9).

**Files:** Create `app/modules/audit/*`, migration 0005, `tests/integration/test_audit.py`. Modify `app/models.py`, `tests/integration/conftest.py`, `app/core/bff.py`.

**Interfaces — Produces:**
- `Actor(type: Literal["admin", "visitor", "system"], id: UUID | None, label: str)` and `SYSTEM = Actor("system", None, "System")`
- `Change(path: str, old: Any = None, new: Any = None)`
- `AuditService(session, clock).record(actor, action: str, outcome: Literal["success", "failure"], *, meta: RequestMeta | None, entity: tuple[str, str] | None = None, changes: Sequence[Change] = ()) -> None`: adds to the caller's transaction and never commits.
- `RequestMeta.request_id: str | None`.
- A `Change` whose path names a password, code, token, secret, email, phone, passport, note or address is stored as `{path, redacted: true}` without its values.

- [ ] **Step 1: Write the failing tests**
  - `test_entry_stores_every_contract_field`: values as given, `ip_prefix == "203.0.113.0/24"`, never the full IP.
  - `test_sensitive_changes_are_stored_without_values`, parametrised over the nine names above, nested paths included (`contact.phone`).
  - `test_entry_disappears_with_a_rolled_back_transaction`.
  - `test_update_truncate_and_recent_delete_are_refused_by_the_database`: raw SQL, each raises.
  - `test_delete_after_one_year_is_allowed`: an entry 366 days old.
- [ ] **Step 2: Run them.** Expected: FAIL, module missing.
- [ ] **Step 3: Implement.** The `db` fixture turns the trigger off while it empties this table, on the test database only.
- [ ] **Step 4: Run `make check`, then commit** `"Add the append-only audit log and its writer"`

---

### Task 2: Accounts and commands

Covers SA-01, SA-07, SA-12 (F§2, F§3).

**Files:** Create `app/core/{totp,crypto}.py`, `app/modules/admins/{models,repository,commands}.py`, migration 0006, `tests/unit/test_totp.py`, `tests/integration/test_admin_commands.py`. Modify `app/cli.py`, `pyproject.toml`, `uv.lock`, `README.md`.

**Interfaces — Consumes:** `AuditService.record`. **Produces:**
- `totp.new_secret() -> str` (160 bits, Base32), `totp.matching_step(secret: str, code: str, now: datetime) -> int | None` (±1 step), `totp.uri(secret: str, email: str) -> str` in the mock's format (issuer `himalayanstoriestrek`).
- `crypto.encrypt(key: SecretStr, value: str) -> bytes`, `crypto.decrypt(key: SecretStr, value: bytes) -> str`.
- `AdminUser`: `email`, `name`, `password_hash`, `status`, `totp_secret` (encrypted), `totp_last_step`, `mfa_enrolled_at`, `enrolment_expires_at`, `last_login_at`.
- Commands: `admin:create --email --name`, `admin:reset-password --email`, `admin:reset-mfa --email`, `admin:disable --email [--force]`.

- [ ] **Step 1: Write the failing tests**
  - `test_totp_matches_the_rfc_6238_vectors` (SHA-1 rows, last six digits); `test_one_step_of_drift_is_accepted_and_two_are_not`.
  - `test_create_asks_twice_and_stores_only_a_hash`: the password is not in the output; `enrolment_expires_at` is 24 h ahead.
  - `test_no_command_has_a_password_option`: walks every command's parameters.
  - `test_create_refuses`: mismatched passwords, 11 characters, a breached password, an existing email. Each exits 1 and writes no row.
  - `test_reset_password_ends_every_session`; `test_reset_mfa_clears_secret_and_codes_ends_sessions_and_reopens_24h`.
  - `test_disabling_the_last_active_admin_needs_force`.
  - `test_every_command_is_audited`: actor `System`, target the account's id, no email.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Hidden prompt with confirmation; passwords go through the same rules, breach check and Argon2 hasher as visitors.
- [ ] **Step 4: Run `make check` and `make audit`, then commit** `"Add superadmin accounts and the commands that manage them"`

---

### Task 3: Password step

Covers SA-02, SA-03, SA-10, SA-11, RL-01, RL-02 (F§4).

**Files:** Create `app/modules/admins/{schemas,limits,service,router,emails}.py`, `tests/integration/test_admin_login.py`. Modify `app/main.py`, `app/worker.py`, `app/core/ratelimit.py`, `app/core/security.py`.

**Interfaces — Produces:**
- `admin_limiter(request) -> RateLimiter` with `fail_open=False`.
- `AdminAuthService.login(email, password, meta) -> tuple[str, AdminMfaChallenge]`; `_challenge(token) -> tuple[AdminMfaChallenge, AdminUser]`, both rows locked, 401 `unauthorized` when unknown, used or expired.
- `POST /admin/auth/login` → 200 `{mfaToken, expiresAt, enrolmentRequired}`.

- [ ] **Step 1: Write the failing tests**
  - `test_login_returns_only_a_challenge`: body keys exactly those three; no session row exists.
  - `test_wrong_unknown_disabled_and_visitor_accounts_answer_alike`: same status and body, and Argon2 ran each time.
  - `test_failed_login_is_audited_although_the_request_failed`; `test_unknown_email_is_audited_as_system_without_the_email`.
  - `test_wait_after_three_failures_does_not_block_another_ip`; `test_parallel_guesses_get_no_extra_tries`.
  - `test_login_answers_503_when_redis_is_down`.
  - `test_fifth_failure_emails_the_owner_once`.
- [ ] **Step 2: Run them.** Expected: FAIL with 404.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `make check`, then commit** `"Add the superadmin password step"`

---

### Task 4: Enrolment, codes and recovery codes

Covers SA-02, SA-04, SA-05, SA-06, SA-07, SS-01 (F§5).

**Files:** Create `app/modules/admins/sessions.py`, `tests/integration/test_admin_mfa.py`. Modify the module's `service`, `router`, `repository`, `schemas`, `emails`.

**Interfaces — Consumes:** `_challenge`, `totp`, `crypto`. **Produces:**
- `_accept_code(admin, secret: str, code: str) -> bool`: true only for a step newer than `totp_last_step`, which it then stores under the row lock.
- `AdminSessionService.create(admin, meta) -> tuple[AdminSession, IssuedTokens]`.
- Recovery codes: ten, `XXXXX-XXXXX` from `A-Z2-9`, stored as HMAC-SHA-256 with `SESSION_TOKEN_KEY` (50 bits is too little for a plain hash), deleted when used.
- Routes `mfa/verify`, `mfa/enrol`, `mfa/enrol/confirm` as in the contract. The secret waiting for confirmation is kept, encrypted, on the challenge.

- [ ] **Step 1: Write the failing tests**
  - `test_enrol_confirm_signs_in_and_returns_ten_codes_once`; `test_secret_and_codes_are_not_readable_in_the_database`.
  - `test_enrol_is_403_after_24_hours_and_when_already_enrolled`.
  - `test_code_signs_in_with_a_new_session`; `test_used_code_is_refused_even_on_a_new_challenge`.
  - `test_two_simultaneous_uses_of_one_code_give_one_session`, for a TOTP code and for a recovery code.
  - `test_fifth_wrong_code_voids_the_challenge`: the right code then gets 401 `unauthorized`.
  - `test_challenge_works_once_and_expires_after_5_minutes`; `test_challenge_token_opens_nothing_else`: every other route in the app, 401.
  - `test_recovery_code_is_case_insensitive_single_use_audited_and_emailed`.
  - `test_exactly_one_of_code_and_recovery_code`: none and both → 422.
  - `test_new_device_login_emails_the_owner`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Lock order: admin, then challenge, then session.
- [ ] **Step 4: Run `make check`, then commit** `"Add TOTP enrolment, verification and recovery codes"`

---

### Task 5: Sessions and re-auth

Covers SS-03 to SS-09, SS-11, SA-08 (F§6, F§7).

**Files:** Create `tests/integration/test_admin_sessions.py`. Modify the module's `sessions`, `service`, `router`, and `tests/unit/test_access_levels.py`.

**Interfaces — Produces, used by every later admin module:**
- `CurrentAdmin(admin: AdminUser, session: AdminSession)`, dependency `CurrentAdminDep` (`Access.SUPERADMIN`).
- `RecentReauthDep`: `CurrentAdminDep` plus 403 `reauth_required` unless `reauth_until` is in the future. `AdminSession.reauth_method` is `password` or `code`, for group 7.
- Routes `refresh`, `logout`, `me`, `reauth`.

- [ ] **Step 1: Write the failing tests**
  - `test_visitor_token_is_403_on_every_admin_route`: walks the route table. `test_no_token_is_401`.
  - `test_idle_15_minutes_ends_the_session`; `test_activity_extends_idle_but_never_past_8_hours`; `test_refreshing_alone_does_not_count_as_activity`.
  - `test_refresh_rotates_and_reuse_after_30_seconds_ends_the_session_and_is_audited`; `test_retry_within_30_seconds_returns_the_same_pair`.
  - `test_me_returns_the_contract_fields`: `recoveryCodesLeft` 10, then 9 after one is used.
  - `test_logout_works_without_an_access_token`.
  - `test_reauth_lasts_5_minutes_on_this_session_only`, by password and by code; `test_code_from_login_cannot_reauth`; `test_wrong_reauth_is_audited_and_limited`; `test_exactly_one_of_password_and_code`.
  - `test_disabled_admin_is_signed_out_at_once`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** `RecentReauthDep` is tested through a route that exists only in the test.
- [ ] **Step 4: Run `make check`, then commit** `"Add superadmin sessions and re-authentication"`

---

### Task 6: Contract check, live run, merge

**Files:** Rename `tests/unit/test_contract_auth.py` to `test_contract_operations.py`. Modify requirement statuses, `README.md`, `docs/api/openapi.generated.json`.

- [ ] **Step 1: Extend the contract test** to these 8 `/admin/auth/*` operations, with the group 7 ones listed by name as not built yet, so that list must shrink.
- [ ] **Step 2: Refresh** statuses, README and the exported document.
- [ ] **Step 3: Run `make check`, `make audit` and `make secrets`** at the same time.
- [ ] **Step 4: Live run** with real processes: `admin:create`, log in, enrol, refresh, re-auth, log out, log in with a recovery code, `admin:reset-mfa`. Expected: contract statuses; no email, password, code, secret or token in either log.
- [ ] **Step 5: Commit** `"Check superadmin auth against the contract and update the docs"`
- [ ] **Step 6: Review the whole branch with one fresh reviewer, fix what it finds, then merge** into `master` locally. No push.
