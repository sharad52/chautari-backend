# Contract test and frontend end-to-end run Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task (native build, as for groups 2 to 7). Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Prove that every answer of this backend matches the agreed contract, and that the finished frontend works against it with only its settings changed.

**Architecture:** Two independent proofs. (1) The integration tests already call the API thousands of times: a hook in their shared HTTP client checks every answer against `docs/api/openapi.yaml`. (2) The frontend's own Playwright tests run against a production build of the frontend in `API_MODE=http` and this backend, on throwaway containers.

**Tech Stack:** pytest, httpx, jsonschema 4.26.0 (new, development only), Playwright from the frontend's own `node_modules`.

**Spec:** `../chautari-frontend/docs/handoff/backend-handoff.md` section 5 (switch-over steps); `docs/api/openapi.yaml`; `docs/api/frontend-security-requirements.md` sections 1 to 13.

## What exists

- `tests/unit/test_contract_operations.py` compares all 120 operations by name: success codes, body and answer fields, query parameters. It does not see types, enums, nulls or error answers, and compares schemas, not real answers.
- `tests/helpers.py` `running_client`: the client almost every integration test uses.
- For groups 1 to 7 parts of the frontend were run live with scripts outside the repository. The frontend's own suite, 111 tests at two screen sizes, has only run against its mock.

## Decisions to approve

| # | Question | Recommendation |
|---|---|---|
| Q1 | Checking types and nulls needs a JSON Schema library. | Add `jsonschema` 4.26.0 (MIT) and `types-jsonschema`, development only. The app itself gets no new dependency. |
| Q2 | Keep the end-to-end run in this repository? | Yes: `tests/e2e/` and `make e2e`, so it can be repeated after any change. It copies the frontend to a temporary folder and never writes to it. It is not part of `make check` or of GitHub's checks: those have no access to the frontend's repository. |
| Q3 | Section 7 of the frontend's security requirements asks for a re-auth before ending other sessions. Section 13, the contract and the finished page do not. | Leave it without, and record the exception. Ending sessions only takes access away, and the page cannot show the question today: the button would only fail. |
| Q4 | Two contract changes from the group 7 review (below). | Make them in our copy, and hand them to the frontend with the earlier ones. |

## Proposed contract changes

- `POST /admin/auth/mfa/recovery-codes`: the summary says the re-auth must be made with a code. **Frontend:** `runNewRecoveryCodes` answers `method: 'code'`; `RecoveryCodes.tsx` opens its dialog with `isCodeOnly`. Until then choosing the password opens the dialog again, and "Use a code from the app instead" works.
- `POST /admin/auth/mfa/rotate/confirm`: add 429. **Frontend:** nothing, it handles it.
- Found by Task 1, in the document only; the frontend handles all of it already. Waiting for the owner, and until then listed in `tests/contract.py`:
  - `PublicGuide`: remove `additionalProperties: false`. `PublicGuideDetail` extends it, so as written no guide page can match.
  - `HomepageSection.data`: give each of the five `oneOf` parts `additionalProperties: false`. As written most sections match several parts, which `oneOf` forbids.
  - `PublicSiteSettings`: name the fields of `contact`, `social` and `emergencyNumbers` as `SiteSettingsUpdate` does. As written they are open objects, so a private field there would be allowed.
  - Add 409 to `DELETE /admin/faqs/{id}` and `DELETE /admin/testimonials/{id}` (`in_use`: the homepage shows it) and to `DELETE /admin/auth/sessions/{id}` (its summary already says so).
  - Add 404 to `GET` and `PUT /admin/site-settings` and `GET /public/site-settings` (no settings saved yet).

## Global Constraints

- The frontend is read only: never edit it.
- Never test against `treking_site_test_db` or the development database. Both proofs use throwaway containers only.
- Never print or commit a password, token or `.env` value. Test accounts use the test-only values in the frontend's `playwright.config.ts`, and the script that makes them refuses any database but its own throwaway one.
- No HTTP endpoint may create a superadmin: test admins are made through the models.
- Limits, re-auth and TOTP replay protection stay as in production during the run. Nothing is loosened to make a test pass.
- One commit per task; `make check` before a step is called done.

## Review Focus

- An answer with a status the contract does not list for that operation: must fail the check, not be skipped.
- A field that is `null` where the contract says it is absent or a string: the frontend's Zod schemas refuse it.
- Real, awkward data: a visitor without a phone, a package without photos, an empty list, a date with no seats.
- A frontend test that passes against the mock but fails here: decide by the contract which side is wrong, never by changing the test to pass.
- A run that dies halfway must stop its own processes and containers and touch nothing else.

---

### Task 1: Every answer is checked against the contract

**Files:** Create `tests/contract.py`, `tests/unit/test_contract_checker.py`; modify `tests/helpers.py`, `pyproject.toml`, `uv.lock`, `docs/api/openapi.yaml` (Q4).

**Interfaces:** Produces `tests.contract.check(response: httpx.Response) -> None` (raises `ContractError` naming the operation, status and JSON path, never the value) and `tests.contract.seen: set[tuple[str, str]]`, the operations that gave a checked success.

- [x] **Step 1: Failing unit tests of the checker**, each on a hand-made `httpx.Response`:
  - `test_a_right_answer_passes`
  - `test_a_wrong_type_is_named`, `test_a_missing_field_is_named`, `test_a_null_where_none_is_allowed_is_named`
  - `test_a_field_the_contract_does_not_know_is_named` (the contract rarely says `additionalProperties: false`, so the checker adds this itself, through `allOf`)
  - `test_a_status_the_contract_does_not_list_is_named`; allowed without a listing: 401 and 403 (every guarded route), 405, 422, 429, 503
  - `test_an_error_must_be_a_problem_document`
  - `test_the_message_holds_no_values`
- [x] **Step 2: Run them.** `uv run pytest tests/unit/test_contract_checker.py`. Expected: FAIL, no module `tests.contract`.
- [x] **Step 3: Write `tests/contract.py`**, `Draft202012Validator` (the contract is OpenAPI 3.1), validators cached per operation and status. Formats `date-time` and `uuid` are checked with the standard library. Unknown paths, health checks and the webhook are ignored.
- [x] **Step 4: Connect it** as a response hook in `running_client`. Run all integration tests in two halves. Expected: failures wherever an answer differs.
- [x] **Step 5: Settle each difference.** Ours is wrong: a named test, then the fix. The contract is wrong or silent: add it to "Proposed contract changes" and list it as a known difference in `tests/contract.py` until approved.
- [x] **Step 6: Cover all operations.** Each half writes `seen` to a file; a script in `make check` fails if one of the 120 never gave a checked success. Expected: 120 of 120.
- [x] **Step 7: Commit** "Check every answer against the contract".

### Task 2: The frontend's end-to-end tests against this backend

**Files:** Create `tests/e2e/run.py`, `tests/e2e/accounts.py`, `tests/e2e/playwright.config.ts`, `tests/e2e/adapt.py`, `tests/unit/test_e2e_accounts.py`; modify `Makefile`.

- `run.py`: PostgreSQL, Redis, Mailpit and MinIO in Testcontainers; migrations, bucket, `chautari seed`, accounts; the API, the worker and the test checkout; a copy of the frontend in a temporary folder, built with `API_MODE=http`; then Playwright. `--part 1/2` and `--part 2/2` run half each. Always stops what it started.
- `accounts.py`: the accounts of the frontend's `playwright.config.ts`: `visitor@e2e.test`, 60 more visitors, `owner@e2e.test`, 80 more superadmins with the shared test secret, and two superadmins that still have to set up their authenticator. First name "Mock", as the tests expect.
- `adapt.py`: the only changes to the copied tests, each with its reason, and it fails if a text it replaces is no longer there. Known now: the payment tests expect the address `/mock-checkout/...`, which here is `https://checkout.localhost/...`.

- [x] **Step 1: Failing tests:** `test_the_accounts_can_sign_in` (a visitor, and an admin with a code of the shared secret), `test_it_refuses_another_database`.
- [x] **Step 2: Write `accounts.py`**; tests pass.
- [x] **Step 3: Write the rest; first run.** Keep the list of failing tests.
- [x] **Step 4: Settle each failure:** a backend fault gets an integration test and a fix; a frontend fault is written up with the change it needs, and the test stays marked with that reason; behaviour only the mock has goes in `adapt.py`.
- [x] **Step 5: Both parts again.** Expected: every test passes or is in the written list, and the API, worker and frontend logs hold no password, token or code.
- [x] **Step 6: Commit** "Run the frontend's end-to-end tests against the backend".

### Task 3: Switch-over checklist and documents

**Files:** Create `docs/switch-over.md`; modify `README.md`, `docs/api/backend-security-requirements.md`.

- [x] **Step 1: Walk step 4 of the handoff in a live run:** no token reaches the browser (cookies are HttpOnly, page sources and answers hold none); a visitor's token on admin endpoints gives 403; another visitor's booking 404; a forged payment return changes nothing; re-auth is asked for each action of sections 7 and 13 (except Q3).
- [x] **Step 2: Write `docs/switch-over.md`:** the settings of both sides by name, the order of steps, creating the first superadmin, all frontend changes still open since group 1, and what is still missing for production: a real payment provider, separate database roles, CAPTCHA, the revalidate route.
- [x] **Step 3: Check every line of the requirements that is not "Done"**, and give each a reason.
- [x] **Step 4: Commit** "Record the switch-over". Then one fresh review, one round of fixes, all checks.
