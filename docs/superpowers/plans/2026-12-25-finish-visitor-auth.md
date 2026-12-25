# Finish Visitor Auth Implementation Plan (group 1 of 8)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every `/auth/*` endpoint works for the finished frontend, tested on
the real PostgreSQL 16 and Redis, and `feat/visitor-auth` is merged to `master`.

**Architecture:** The visitors module keeps its shape (router → service →
repository). This plan first moves the tests to the supplied database and
adopts the newer contract. It then fixes three places where the built code and
the frontend disagree, and finishes the password and profile endpoints.

**Tech Stack:** As in `2026-12-22-visitor-auth.md`. No new dependencies.

**Spec:** `chautari-frontend/docs/api/openapi.yaml`,
`chautari-frontend/docs/api/backend-security-requirements.md` (§n below),
`chautari-frontend/docs/handoff/backend-handoff.md`, and this repo's
`docs/api/backend-security-requirements.md` (IDs such as VA-03).

This plan **replaces Tasks 10–12** of `2026-12-22-visitor-auth.md`. The Global
Constraints of that plan still apply.

## Decisions needed before work starts

| # | Question | Recommendation (used below) |
|---|---|---|
| Q1 | **Logout.** The contract asks for a Bearer token on `POST /auth/logout`, but the frontend sends only the refresh token. Today that gets 401. The frontend ignores the error and clears its cookies, so the session stays alive on the server. | Change the contract: logout needs only the BFF key and the refresh token. This also works when the 15-minute access token has expired. Same for `/admin/auth/logout` in group 2. |
| Q2 | **Admin token on a visitor endpoint.** Our SS-08 says 401. Frontend §6 and its mock say 403. | 403 `forbidden`. The contract then needs a `403` response on the visitor operations. |
| Q3 | **`.env` now points `DATABASE_URL` at the test database.** `make dev`, `make worker` and `make migrate` use that variable too, so the app would run on a database that the tests truncate. | Tests read `TEST_DATABASE_URL` first, then `DATABASE_URL`. You move the test URL to `TEST_DATABASE_URL` and point `DATABASE_URL` back at the development database. If you leave `.env` alone, the tests still work. |

Q1 and Q2 change the contract. The patch for the frontend's `openapi.yaml` is
in the appendix; you apply it there, because this repo never edits the frontend.

## What adopting the frontend's contract changes

Compared as parsed YAML; everything else in the text diff is formatting.

| Change | Affects |
|---|---|
| New error code `idempotency_mismatch` (409) | Now: `ErrorCode`. Group 5 behaviour. **Replaces our D6 and BK-04**, which said 422. |
| New: `POST /admin/auth/sessions/revoke-others`, `mfa/rotate`, `mfa/rotate/confirm` | Group 7 |
| `POST /admin/auth/password`: the current password is the re-auth; 422 on `currentPassword` / `newPassword` | Group 7. Replaces that part of SA-09. |
| `DELETE /admin/auth/sessions/{id}`: 404 if not theirs, 409 for the current one | Group 7 |
| `AdminMe.recoveryCodesLeft` | Group 2 |
| Audit log: `outcome` filter, required `actor.label`, `changes[].redacted` | Group 3 |
| `PUT /admin/faqs/order` takes `{items: [{id, version}]}`; adds 404 and 409; `OrderRequest` removed | Group 4 |
| Homepage order items need `version` | Group 4 |

No visitor auth operation changes. The two security requirement files are
different documents, not versions of one: ours has IDs and statuses, theirs has
the newer rules. Both are kept, and theirs wins where they disagree.

## Global Constraints

- One commit per task on `feat/visitor-auth`. `make check` passes before each commit. Push only when asked.
- Never print a database URL, a password or any `.env` value. If a connection fails, stop and ask.
- Tests may touch only a database whose name has `test` as a whole word between `_` separators (`treking_site_test_db`, `chautari_test`).
- PostgreSQL 16 locally, 18 in CI and in the containers: no 18-only feature. IDs come from `app.core.ids.new_id()`. Nothing in this plan needs 18.
- Wrong password on a signed-in endpoint → 401 `invalid_credentials`. Bad reset token → 401 `unauthorized`. Breached password → 422 `validation`, field code `breached`.
- Reset tokens: `hst_vp_`, 30 minutes, single use; a newer one voids older ones.
- Limits: forgot-password 3 per email and 10 per IP per hour; reset-password 20 per IP per 15 min; change-password and delete share 5 wrong passwords per visitor per 15 min with progressive delay.

## Review Focus

1. The access token expired an hour ago and the person clicks Log out → the session is still ended on the server. (Task 3)
2. `DATABASE_URL` points at a development database → the tests refuse it or use containers; they never truncate it. (Task 1)
3. Two reset links requested, the older one clicked → 401, and the newer one still works. (Task 4)
4. A name made only of spaces, at signup or profile update → 422, not a blank name. (Task 5)
5. Account deleted → the old email address is left nowhere, including sent outbox messages. (Task 5)

## File map

| File | Change |
|---|---|
| `tests/backends.py` | New: chooses the test database and Redis, and guards them |
| `tests/integration/conftest.py`, `test_services.py` | Use it; run the migration test in the same database |
| `Makefile` | `check` runs its independent parts at the same time |
| `docs/api/openapi.yaml`, `docs/api/frontend-security-requirements.md`, `docs/architecture/auth-and-admin.md` | Copies from the frontend |
| `app/core/errors.py` | `IDEMPOTENCY_MISMATCH`, `ForbiddenError` |
| `app/core/bff.py` | Reads `X-Client-User-Agent` |
| `app/core/outbox.py` | Clears the payload of a sent message |
| `app/modules/visitors/{service,router,sessions,repository,emails,schemas}.py` | Logout fix, passwords, profile |

---

### Task 1: Tests on the supplied PostgreSQL and Redis

**Files:**
- Create: `tests/backends.py`, `tests/unit/test_backends.py`
- Modify: `tests/integration/conftest.py`, `tests/integration/test_services.py`, `Makefile`, `.env.example`, `README.md`, `pyproject.toml` (marker text)

**Interfaces:**
- Produces:
  - `class UnsafeTestDatabaseError(RuntimeError)`
  - `def is_test_database(url: str) -> bool`
  - `def choose_database_url(environ: Mapping[str, str], dotenv: Mapping[str, str | None]) -> str | None` (`None` means Testcontainers)
  - `def choose_redis_url(environ: Mapping[str, str], dotenv: Mapping[str, str | None]) -> str | None` (always logical database 15)

Rules for the choice:

| Source, in order | Safe name | Other name |
|---|---|---|
| Process environment: `TEST_DATABASE_URL`, then `DATABASE_URL` | use it | raise `UnsafeTestDatabaseError` |
| `.env`: `TEST_DATABASE_URL` | use it | raise |
| `.env`: `DATABASE_URL` | use it | Testcontainers (it is the development database) |
| Nothing set (CI) | Testcontainers | |

Redis uses `REDIS_URL` from the same places. Tests call `FLUSHDB`, and the
development worker uses database 0 of the same server, so tests always use
database 15.

- [ ] **Step 1: Write the failing unit tests**

```python
TEST = "postgresql+asyncpg://u:p@localhost:5433/treking_site_test_db"
DEV = "postgresql+asyncpg://u:p@localhost:5435/chautari"


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("treking_site_test_db", True),
        ("chautari_test", True),
        ("chautari", False),
        ("latest", False),
        ("contest_db", False),
    ],
)
def test_only_names_with_the_word_test_are_safe(name: str, safe: bool) -> None:
    assert is_test_database(f"postgresql+asyncpg://u:p@h/{name}") is safe


def test_choice() -> None:
    assert choose_database_url({"DATABASE_URL": TEST}, {}) == TEST
    assert choose_database_url({}, {"DATABASE_URL": TEST}) == TEST
    assert choose_database_url({}, {"DATABASE_URL": DEV, "TEST_DATABASE_URL": TEST}) == TEST
    assert choose_database_url({}, {"DATABASE_URL": DEV}) is None
    assert choose_database_url({}, {}) is None


def test_unsafe_database_is_refused_without_leaking_the_password() -> None:
    url = DEV.replace(":p@", ":hunter2hunter2@")
    with pytest.raises(UnsafeTestDatabaseError) as caught:
        choose_database_url({"DATABASE_URL": url}, {})
    assert "chautari" in str(caught.value)
    assert "hunter2" not in str(caught.value)


def test_redis_always_uses_database_15() -> None:
    env = {"REDIS_URL": "redis://localhost:6381/0"}
    assert choose_redis_url(env, {}) == "redis://localhost:6381/15"
    assert choose_redis_url({}, {}) is None
```

- [ ] **Step 2: Run them.** `uv run pytest tests/unit/test_backends.py -q`. Expected: FAIL, `tests.backends` does not exist.
- [ ] **Step 3: Implement `tests/backends.py`.** Read `.env` with `dotenv_values` (already installed with pydantic-settings). Parse URLs with SQLAlchemy's `make_url`.
- [ ] **Step 4: Switch the fixtures.**
  - `postgres_url` and `redis_url` yield the chosen URL, or start the container when it is `None`.
  - `postgres_url` holds `pg_try_advisory_lock(727201)` on its own connection for the whole run. If it is taken, `pytest.exit("another test run is using this database")`, because two runs would truncate each other's tables.
  - `migrated` runs `downgrade base` when `alembic_version` exists, then `upgrade head`. At the end of the run it goes back to `base` and drops `alembic_version`, so the database is empty again.
  - The report header prints the host, port and database name, or `Testcontainers`. Never the user or password.
- [ ] **Step 5: Rewrite `test_migrations_upgrade_downgrade_upgrade`** to run `downgrade base` → `upgrade head` → `downgrade base` → `upgrade head` in the test database itself, and delete `_fresh_database`. Today it drops and creates a second database called `chautari_migrations`, which must not happen on your own PostgreSQL server. It depends on `migrated` and keeps its existing assertions.
- [ ] **Step 6: Make `make check` run in parallel.** Split `test` into `test-unit` and `test-integration`, each with its own `COVERAGE_FILE`. `check` runs `lint`, `typecheck`, `test-unit` and `test-integration` through `$(MAKE) -j4 --output-sync=target`, then combines and prints the coverage. Every test that runs today still runs. Any failing part fails `check`.
- [ ] **Step 7: Prove it.**
  - `make check`: all 272 existing tests plus the new ones pass on PostgreSQL 16.
  - The database has 0 tables in `public` afterwards.
  - `DATABASE_URL` set to a `/chautari` URL on an unused port: refused before any connection.
  - Integration tests with `.env` hidden from the chooser (`CHAUTARI_TEST_DOTENV=/dev/null`, read by `conftest.py`): pass on Testcontainers.
- [ ] **Step 8: Commit** `git commit -m "Run integration tests on the configured PostgreSQL and Redis, with containers as the fallback"`

---

### Task 2: Adopt the newer contract

**Files:**
- Modify: `docs/api/openapi.yaml`, `docs/architecture/auth-and-admin.md` (byte-identical copies), `app/core/errors.py`, `docs/api/backend-security-requirements.md`, `README.md`
- Create: `docs/api/frontend-security-requirements.md` (byte-identical copy)
- Test: `tests/unit/test_contract.py`

**Interfaces:**
- Produces: `ErrorCode.IDEMPOTENCY_MISMATCH = "idempotency_mismatch"`, title `"This request was already used for something else."`; `class ForbiddenError(AppError)` with status 403 and code `FORBIDDEN`.

- [ ] **Step 1: Copy the three files.** Check each with `cmp`. Take the committed versions (`git show HEAD:...`), because the frontend's working tree has unrelated edits.
- [ ] **Step 2: Run the contract tests.** `uv run pytest tests/unit/test_contract.py -q`. Expected: `test_error_codes_match_the_contract` FAILS on `idempotency_mismatch`.
- [ ] **Step 3: Add the code, its title and `ForbiddenError`.** Expected: PASS.
- [ ] **Step 4: Update our requirements file.** D6 and BK-04 become 409 `idempotency_mismatch`; SS-08 becomes 403 (Q2); SA-09 drops the admin password change. Name `frontend-security-requirements.md` as the source that wins. In the README, replace commit `7218444` with the frontend commit copied.
- [ ] **Step 5: Run `make check`, then commit** `git commit -m "Adopt the frontend's newer API contract and security requirements"`

---

### Task 3: Fix what the frontend would trip over

**Files:**
- Modify: `app/core/bff.py`, `app/modules/visitors/{service,router,sessions,emails}.py`, `docs/api/openapi.yaml` (appendix patch)
- Test: `tests/unit/test_bff.py`, `tests/integration/test_visitor_login.py`

**Interfaces:**
- Produces: `VisitorAuthService.logout(refresh_token: str) -> None`; `RequestMeta.user_agent` now comes from `X-Client-User-Agent`.

What is wrong today:

| Problem | Effect | Fix |
|---|---|---|
| Logout requires a Bearer token | 401; the session stays alive | The refresh token alone ends its session (Q1). The route becomes `PUBLIC`. |
| The browser is read from `User-Agent` | Every visitor looks like the Next.js server, so new-device emails miss new browsers | Read only `X-Client-User-Agent`, printable ASCII, cut to 200 |
| Admin token on a visitor route gets 401 | Differs from §6 | 403 for any token starting `hst_aa_`, decided on the prefix with no database lookup (Q2) |
| The new-device email links to `/account/security` | That page does not exist in the frontend | Link to `/forgot-password`; a reset signs out every device |

- [ ] **Step 1: Write the failing tests**

```python
async def test_logout_needs_only_the_refresh_token(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    body = {"refreshToken": verified_visitor.refresh_token}
    assert (await api.client.post(LOGOUT, json=body)).status_code == 204
    assert (await api.client.post(REFRESH, json=body)).status_code == 401
    assert (await api.client.post(LOGOUT_ALL, headers=verified_visitor.auth)).status_code == 401


async def test_logout_works_after_the_access_token_expired(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    api.clock.advance(hours=1)
    body = {"refreshToken": verified_visitor.refresh_token}
    assert (await api.client.post(LOGOUT, json=body)).status_code == 204
    assert (await api.client.post(REFRESH, json=body)).status_code == 401


async def test_logout_twice_is_204(api: Api, verified_visitor: VerifiedVisitor) -> None: ...
async def test_logout_with_unknown_token_is_401(api: Api) -> None: ...  # "hst_vr_" + "A" * 43
async def test_logout_ends_only_that_session(api: Api, verified_visitor: VerifiedVisitor) -> None:
    ...
    # log in a second time, log the first out, the second still refreshes with 200


async def test_admin_token_on_visitor_route_is_403(api: Api) -> None:
    headers = {"Authorization": "Bearer hst_aa_" + "A" * 43}
    response = await api.client.post(LOGOUT_ALL, headers=headers)
    assert (response.status_code, response.json()["code"]) == (403, "forbidden")


async def test_new_device_email_names_the_visitors_browser(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    ...
    # log in with X-Client-User-Agent "Firefox/140" and User-Agent "node";
    # the email contains "Firefox/140" and "/forgot-password", and not "node"
```

  In `test_bff.py`: `X-Client-User-Agent: UA/1` gives `ua == "UA/1"`; `User-Agent` alone gives `None`; control and non-ASCII characters are removed; 500 characters are cut to 200.

  Remove the `hst_aa_` case from `test_admin_style_or_malformed_bearer_is_401`. Replace `test_logout_ignores_someone_elses_refresh_token`: holding the refresh token is now the proof.

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Look the token up by hash and kind `refresh`, including already rotated ones, and revoke its session. Apply the appendix patch to our `openapi.yaml`, so the access-level test keeps passing.
- [ ] **Step 4: Run `make check`, then commit** `git commit -m "Fix logout, browser detection and token kinds to match how the frontend calls"`

---

### Task 4: Forgot, reset and change password

Covers VA-03, VA-06, VA-07, SS-10, §3.

**Files:**
- Modify: `app/modules/visitors/{service,router,emails}.py`
- Create: `tests/integration/test_visitor_passwords.py`

**Interfaces:**
- Produces:
  - `forgot_password(email: str, meta: RequestMeta) -> None`: limits, then always one outbox message `visitor.forgot_password {email}`. The worker does the lookup, so timing is the same for unknown emails. It emails only active, not deleted visitors: `{frontend_url}/reset-password#token={token}`.
  - `reset_password(token: str, password: str, meta: RequestMeta) -> None`: `TOKEN_IP` limit, breach check, locked token row, new hash, sets `email_verified_at` if null, marks the token used, `revoke_all(reason="password_reset")`.
  - `change_password(current: CurrentVisitor, current_password: str, new_password: str) -> None`: keeps only the caller's session, `revoke_all(reason="password_change", keep=current.session_id)`.
  - `_confirm_password(visitor: Visitor, password: str) -> None`: `PASSWORD_CONFIRM_FAILURES` check, verify, record or reset; 401 `invalid_credentials`. Task 5 uses it.
  - `_reject_breached(password: str, path: str = "password") -> None`: the error names the field that was sent (`newPassword` for change-password).
  - Both a reset and a change queue `visitor.password_changed {visitor_id}`, an email telling the owner (§4).
  - Routes: `POST /auth/forgot-password` 202, `POST /auth/reset-password` 204, `POST /auth/change-password` 204.

- [ ] **Step 1: Write the failing tests**

```python
async def test_forgot_password_same_answer_for_known_and_unknown_email(api, verified_visitor):
    ...
    # both 202 with an empty body; deliver() sends exactly one email, to the known address


async def test_forgot_password_sends_nothing_to_a_disabled_visitor(api, verified_visitor): ...
async def test_forgot_password_fourth_request_in_an_hour_is_429(api): ...  # Retry-After present
async def test_reset_changes_password_and_ends_every_session(api, verified_visitor):
    ...
    # old password 401, new password 200, old refresh token 401


async def test_reset_link_expires_after_30_minutes(api, verified_visitor):
    ...
    # 29 min: 204; another link after 31 min: 401 unauthorized


async def test_reset_link_works_once(api, verified_visitor): ...  # second use 401
async def test_newer_reset_link_voids_the_older_one(api, verified_visitor):
    ...
    # older 401, newer 204


async def test_two_simultaneous_resets_with_one_link_give_one_success(api, verified_visitor):
    ...
    # asyncio.gather: sorted statuses == [204, 401]


async def test_reset_verifies_an_unverified_email(api): ...  # login works afterwards
async def test_verification_token_cannot_reset_a_password(api): ...  # 401
async def test_breached_password_keeps_the_reset_link_usable(api, verified_visitor):
    ...
    # 422 fields[0] == path "password", code "breached"; then 204 with a good password


async def test_change_password_keeps_only_this_session(api, verified_visitor): ...
async def test_change_password_wrong_current_is_401_then_429(api, verified_visitor):
    ...
    # invalid_credentials first; 429 with retryAfter once the delay starts


async def test_change_password_breached_names_new_password_field(api, verified_visitor): ...
async def test_password_change_and_reset_email_the_owner(api, verified_visitor): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL with 404.
- [ ] **Step 3: Implement.** In `reset_password` the breach check and hashing come before the row lock, so the lock is never held during a network call.
- [ ] **Step 4: Run `make check`, then commit** `git commit -m "Add visitor password reset and change"`

---

### Task 5: Profile: read, update, delete

Covers VA-09, VA-10, AC-02, AC-03.

**Files:**
- Modify: `app/modules/visitors/{service,router,repository,schemas}.py`, `app/core/outbox.py`
- Create: `tests/integration/test_visitor_profile.py`
- Test: `tests/integration/test_outbox.py`

**Interfaces:**
- Consumes: `_confirm_password` (Task 4).
- Produces:
  - `update_me(current: CurrentVisitor, data: ProfileUpdateIn) -> Visitor`
  - `delete_me(current: CurrentVisitor, password: str) -> None`
  - `VisitorRepository.anonymise(visitor_id: UUID, now: datetime) -> None`: email `deleted-{id}@deleted.invalid`, name `Deleted visitor`, phone and password hash `NULL`, status `disabled`, `deleted_at = now`; also deletes the visitor's action tokens.
  - Sent outbox messages have `payload = {}`. Resend and forgot-password messages hold an email address and are kept today.
  - `FullName` strips spaces before checking its length. This also applies to signup.
  - Routes: `GET /auth/me` 200, `PATCH /auth/me` 200, `DELETE /auth/me` 204.

- [ ] **Step 1: Write the failing tests**

```python
async def test_me_returns_exactly_the_contract_fields(api, verified_visitor):
    ...
    # {id, email, fullName, phone, country, emailVerifiedAt, status, createdAt, lastLoginAt}


async def test_me_without_a_token_is_401(api): ...
async def test_disabled_visitor_gets_401(api, verified_visitor): ...
async def test_update_changes_name_phone_and_country(api, verified_visitor): ...
@pytest.mark.parametrize("extra", ["email", "status", "role", "emailVerifiedAt", "id"])
async def test_update_refuses_other_fields(api, verified_visitor, extra):
    ...
    # 422, code extra_forbidden, nothing changed


async def test_name_of_only_spaces_is_422(api, verified_visitor): ...  # PATCH and signup
async def test_delete_with_wrong_password_is_401_and_changes_nothing(api, verified_visitor): ...
async def test_delete_anonymises_and_signs_out_everywhere(api, verified_visitor):
    ...
    # row as listed above; old access and refresh tokens 401; login with the old email 401


async def test_old_email_is_nowhere_after_delete(api, verified_visitor):
    ...
    # request a reset and deliver it, delete the account, then search visitors and
    # outbox_messages cast to text: no "asha@example.com"


async def test_deleted_email_can_sign_up_again(api, verified_visitor): ...  # a new id
```

  In `test_outbox.py`: a handled message has payload `{}`; a failed one keeps its payload for the retry.

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Delete also removes unsent outbox messages that hold the visitor's email.
- [ ] **Step 4: Run `make check`, then commit** `git commit -m "Add visitor profile read, update and anonymising delete"`

---

### Task 6: Contract check, live run, merge

**Files:**
- Create: `tests/unit/test_contract_auth.py`
- Modify: `docs/api/backend-security-requirements.md` (statuses), `README.md`, `docs/api/openapi.generated.json`, `.gitleaks.toml` (`hst_(va|vr|ve|vp|aa|ar|am)_[A-Za-z0-9_-]{43}`)

- [ ] **Step 1: Write the contract test.** For every `/auth/*` operation in `openapi.yaml`, the app's own schema has the same method, success status and required request fields, and the response model has every field the contract requires. Assert that all 13 operations were compared, so an empty parse cannot pass. It reads `create_app(...).openapi()`, not the exported file.
- [ ] **Step 2: Run it.** Expected: PASS. If it fails, fix the code, not the contract.
- [ ] **Step 3: Refresh** the exported document, statuses, README and gitleaks rule. Show that the rule catches a planted `hst_va_` token in a throwaway repository.
- [ ] **Step 4: Run `make check`, `make audit` and `make secrets`** at the same time.
- [ ] **Step 5: Live run against the development database** (port 5435), never the test one. Start the API and worker. With the headers the frontend sends: sign up, read the email in Mailpit, verify, log in, refresh, read the profile, reset the password, log out. Expected: contract statuses, and no email address or token in either log. The full frontend run is group 8.
- [ ] **Step 6: Commit** `git commit -m "Check visitor auth against the contract and update the docs"`
- [ ] **Step 7: Review the whole branch, fix what it finds, then merge** `feat/visitor-auth` into `master` locally. No push.

---

## Roadmap after this plan

Each group gets its own plan and its own approval.

| Group | Builds | To settle in its plan |
|---|---|---|
| 2 Superadmin auth | Login, TOTP, enrolment, recovery codes, re-auth, timeouts, CLI | **CAPTCHA:** §4 says to set `captchaRequired` after 3 failures, our D4 says never until a provider exists. **CLI names:** `admin:create` (your brief) or `superadmin create` (README). |
| 3 Audit log | Append-only log used by every later module | **Order:** §2 and §9 need the audit log for logins and CLI actions, so I suggest building its table and writer at the start of group 2. **Append only:** the test role is a superuser, which ignores table permissions, so a database trigger is needed as well. |
| 4 Content | Catalog, pages, media, settings, homepage, public reads | **Malware scan** of uploads, or a written reason not to (§10). The handoff table says `PUT` for homepage sections; the contract and frontend code use `PATCH`, so I follow those. |
| 5 Bookings and payments | Quotes, seat holds, payments, webhook | Hold length: quote expiry (BK-03) or quote time plus 15 minutes (frontend payment notes) |
| 6 Admin sales | Bookings, payments, visitors | Enabling a visitor: re-auth (our SA-09) or not (§11 names only disabling) |
| 7 My security | Password, codes, sessions, authenticator move | §13 allows a recovery code for the re-auth, but the contract's `ReauthRequest` has no field for one |
| 8 End to end | Contract test over everything, frontend with `API_MODE=http` | Needs `FRONTEND_SERVICE_TOKEN` and the frontend's `BFF_API_KEY` to match |

**Demo data (your request, 2026-12-25).** The frontend's test data stays where it
is. `make seed` will load the same records into our **development** database
through our models, with the same slugs, prices and dates, so the site looks the
same after the switch. You replace them with real data later.

- Group 4 loads regions, destinations, routes, guides, packages, departures, pages, FAQs, testimonials, media, site settings and the homepage.
- Group 5 loads the sample bookings and payments, and the sample visitors they belong to.
- Running it twice changes nothing, it never overwrites a record you have edited, and it refuses to run in production.
- Sample accounts get no password from the repository, and no superadmin is seeded: that stays CLI only.
- It never goes into the test database, because the tests empty it.

CI runs on pushes to `main`, but this repository's branch is `master`, so CI
would not run after a push. Rename the branch or change the trigger before the
first push.

## Appendix: proposed change to the frontend's `docs/api/openapi.yaml`

**Q1.** Under `/auth/logout` and `/admin/auth/logout`, remove the `security`
line, so the document default (`bffKey` only) applies. New summary for both:
`End the session this refresh token belongs to. Needs no access token, so it also works after that has expired.`

Frontend impact: none in code. It already calls both this way, and logout starts
working on the server.

**Q2.** Add `'403': { $ref: '#/components/responses/Forbidden' }` to the visitor
operations that use `visitorBearer`: `logout-all`, `me` (GET, PATCH, DELETE) and
`change-password`.

Frontend impact: none in code. It already treats 403 as a missing session.
