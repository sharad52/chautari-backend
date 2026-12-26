# My Security Implementation Plan (group 7 of 8)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A signed-in superadmin can change the password, replace the recovery codes, move to a new authenticator app, and see and end sessions.

**Architecture:** A new service `app/modules/admins/security.py` beside the sign-in service, using the same repository, session service, limits and audit writer. Its router shares the prefix `/admin/auth`. The only new state is the authenticator that waits to be confirmed, kept encrypted on the admin's row.

**Tech Stack:** As before; no new dependency.

**Spec:** `docs/api/frontend-security-requirements.md` §13 and §3 (wins on conflict), `docs/api/openapi.yaml` (`/admin/auth/password`, `/mfa/recovery-codes`, `/mfa/rotate`, `/mfa/rotate/confirm`, `/sessions*`), `docs/api/backend-security-requirements.md` SS-09, SS-10, SS-12, SA-06, SA-09.

## Decisions needed before work starts

| # | Question | Recommendation |
|---|---|---|
| Q1 | **A lost phone.** The page says: "Sign in with a recovery code, then set up a new app here." Moving to a new app needs a re-auth made with a code, and the re-auth form takes only a password or an app code. Someone without the phone is stuck. F§13 itself allows a recovery code as proof. | Signing in with a recovery code counts as that proof for the first 5 minutes of the session: the password and a one-time code were just given. The page then does what it says, with no change to the contract or the frontend. After 5 minutes: sign in with another recovery code, or `admin:reset-mfa` on the server. |
| Q2 | **After moving to a new app**, do the other sessions end? The contract does not say. | No. The page does not announce it, and "Sign out all other sessions" is on the same screen. |
| Q3 | **Recovery codes after moving to a new app?** | They stay valid. They belong to the account, not to the app. |
| Q4 | **Emails.** F§13 asks for one after a password change. | Also after new recovery codes and after moving to a new app. Whoever takes over a session would do exactly these. |

## Proposed contract changes

Found by the review, to agree with the frontend:

- `POST /admin/auth/mfa/recovery-codes`: the summary should say "re-auth made with a code; a password re-auth gives 403 `reauth_required`", as for `/mfa/rotate`. Otherwise a stolen session and the password could make new codes, sign in with one, and replace the app. **Frontend:** `runNewRecoveryCodes` answers `method: 'code'`, and `RecoveryCodes.tsx` opens the dialog with `isCodeOnly`. Until then the dialog opens again after a password; "Use a code from the app instead" works.
- `POST /admin/auth/mfa/rotate/confirm`: add 429 (wrong codes are limited). The frontend handles it already.

One fact for the frontend: with Redis down, changing the password and confirming a new app answer 503 `server`, like the other admin steps that check a secret (SA-11).

## Global Constraints

- One commit per task on `feat/my-security`; all checks pass before a task is called done. Push only when asked. Never print or commit a `.env` value.
- `treking_site_test_db` holds data to keep: only `alembic upgrade head` may run on it. Tests use throwaway containers.
- PostgreSQL 16 must be enough. Lock order: admin, challenge, session.
- Every action writes an audit entry, failures included, and the entry of a failure is committed before the error is raised. No entry, log line or outbox payload holds a password, code, secret, email or full IP.
- A secret or recovery code appears only in the one answer that creates it. The waiting secret is encrypted with `MFA_ENCRYPTION_KEY`.
- Another admin's session id gets the same 404 as an unknown one.

## Review Focus

1. The password is changed in two browsers at once, or while `admin:reset-password` runs → one wins; the other gets 401 or 422, never a mix of both. (Task 1)
2. A code of the old app is used right after the move → refused; the new app's confirming code cannot be used again to sign in. (Task 3)
3. A wrong code is typed many times while confirming the new app → limited like every other code. (Task 3)
4. A session ends (idle, 8 hours) without anyone logging out → it is not in the list and cannot be ended: 404. (Task 2)
5. New recovery codes are made while someone signs in with an old one → the old code works before or not at all, and exactly ten codes are left. (Task 2)

## File map

| File | Responsibility |
|---|---|
| `app/modules/admins/security.py` | `AdminSecurityService`: password, recovery codes, sessions, new authenticator |
| `app/modules/admins/security_router.py` | The seven endpoints |
| `app/modules/admins/{schemas,repository,sessions,service,emails,limits,models}.py` | Additions named in the tasks |
| `migrations/versions/20261226_0020_admin_new_authenticator.py` | Two columns on `admin_users` |
| `tests/integration/test_admin_security.py`, `test_admin_new_authenticator.py` | Tests on real PostgreSQL and Redis |

---

### Task 1: Change the password

**Files:** create `security.py`, `security_router.py`; modify `schemas.py`, `repository.py`, `limits.py`, `emails.py`, `app/main.py`; test `test_admin_security.py`.

**Produces:** `AdminSecurityService.change_password(current: CurrentAdmin, current_password: str, new_password: str, meta: RequestMeta) -> None`; `AdminRepository.revoke_sessions(admin_id, *, reason, now, keep: UUID | None = None) -> int` (how many ended).

- [ ] Tests first; each fails because the route does not exist:
  - `test_change_password`: 204; the old password no longer signs in, the new one does; this session still works, another one gets 401 `session_expired`; one email; audit `admin.password.change` success.
  - `test_wrong_current_password`: 422, field `currentPassword`, code `incorrect`; audit failure; nothing changed; other sessions still work.
  - `test_wrong_passwords_are_limited_per_account`: the sixth wrong one, from another session and address, gets 429 with `retryAfter`; the right one after the wait works and clears the count.
  - `test_the_new_password_has_rules`: the current one → `newPassword` `reused`; 11 characters, 129 characters and a breached one → 422 on `newPassword`, as for visitors.
  - `test_changed_twice_at_once` and `test_reset_on_the_server_meanwhile` (Review Focus 1).
  - `test_nothing_secret_is_logged`; a visitor's token gets 403, no token 401.
- [ ] Implement: Argon2 and the breach check before any lock; then lock the admin and compare the stored hash with the one that was checked, as `reauth` does. The limit is `reserve_attempt("admin_password", str(admin.id))`. The notice text of `PASSWORD_CHANGED` becomes "every other session was ended" for this case, with a message kind of its own.
- [ ] Focused tests, lint and types pass. Commit "Let superadmins change their password".

### Task 2: Sessions and recovery codes

**Files:** modify `security.py`, `security_router.py`, `schemas.py` (`SessionInfoOut`, `RecoveryCodesOut`), `repository.py`, `sessions.py`, `emails.py`, `service.py` (the code that makes ten codes moves to one shared function); test `test_admin_security.py`.

**Produces:** `sessions(current) -> list[SessionInfoOut]`; `end_session(current, session_id, meta)`; `end_other_sessions(current, meta)`; `new_recovery_codes(current, meta) -> list[str]`; `AdminRepository.open_sessions(admin_id, *, now, idle_since) -> list[AdminSession]`.

- [ ] Tests first:
  - `test_sessions`: newest activity first; exactly one `current`; `ipPrefix` is the /24 or /48 and the full address is nowhere in the answer; ended, idle and 8-hour-old sessions and those of another admin are missing.
  - `test_end_one`: 204, that browser gets 401 on its next call and on refresh; audit `admin.session.revoke` with the session's id; again → 404; another admin's → 404; the current one → 409 `invalid_state`.
  - `test_end_the_others`: only this session is left; audit `admin.session.revoke_others` with their number; with no others still 204.
  - `test_new_recovery_codes`: without a recent re-auth 403 `reauth_required`; then ten codes of the form `XXXXX-XXXXX`; an old code no longer signs in, a new one does once; `/me` says 10 left; one email; audit `admin.recovery_codes.new`.
  - `test_new_codes_while_an_old_one_is_used` (Review Focus 5), with the lock on the admin held.
- [ ] Implement; both changes take the lock on the admin first. Commit "Let superadmins see and end sessions and renew recovery codes".

### Task 3: Move to a new authenticator app

**Files:** migration 0020 (`admin_users.new_totp_secret bytea null`, `new_totp_expires_at timestamptz null`, check: both or neither); modify `models.py`, `security.py`, `security_router.py`, `schemas.py` (`MfaRotateConfirmIn`), `service.py` (Q1), `accounts.py` (reset-mfa and disable clear the waiting secret), `emails.py`; test `test_admin_new_authenticator.py`.

**Produces:** `start_new_authenticator(current, meta) -> tuple[str, str]`; `confirm_new_authenticator(current, code, meta) -> None`.

- [ ] Tests first:
  - `test_needs_a_code_not_a_password`: no re-auth → 403; re-auth by password → 403 `reauth_required`; by code → 200 with `otpauthUri` and `secret`.
  - `test_moves`: until confirmed the old app signs in and the new one does not; after a right code 204, the old app is refused, the next code of the new app signs in; recovery codes unchanged; other sessions stay; one email; audit `admin.mfa.rotate` success.
  - `test_wrong_code`: 422 field `code`, code `incorrect`, audit failure; repeated → 429 (Review Focus 3); the move still waits.
  - `test_nothing_waits`: 409 `invalid_state` without a start, after 10 minutes, after a success, and after `admin:reset-mfa`; starting again replaces the waiting secret.
  - `test_a_code_counts_once` (Review Focus 2).
  - `test_signed_in_with_a_recovery_code` (Q1): start works at once, is refused after 5 minutes; an ordinary sign-in gives no re-auth.
  - The waiting secret is not readable in the database; migration up, down, up.
- [ ] Implement. A right code sets `totp_last_step` to its step. Commit "Let superadmins move to a new authenticator".

### Task 4: Live run and documents

- [ ] Live run on throwaway containers: the frontend's own client for the seven operations, then `/admin/security` in a real browser: change the password, new codes, end a session, move to a new app, and the lost-phone path of Q1. Logs hold no secret.
- [ ] `BUILT_PATHS` and the operation count; statuses of SS-09, SS-10, SS-12, SA-06, SA-08, SA-09, AC-03, RL-06, AU-02; README. Commit "Record the my security group".
- [ ] One fresh review of the whole group, one round of fixes, all checks, local fast-forward of `master`. Nothing is pushed.

## What stays for group 8

The contract test over every operation, and the frontend's end-to-end tests against this backend.
