"""Superadmin rate limits (D1, SA-05). They fail closed: without Redis nobody can guess
passwords or codes unlimited, and nobody can sign in (SA-11)."""

from app.core.ratelimit import Limit

LOGIN_IP = Limit("admin_login_ip", 20, 900)
LOGIN_NETWORK = Limit("admin_login_net", 100, 3600)

# Progressive delay after wrong passwords (RateLimiter.reserve_attempt).
LOGIN_FAILURES = "admin_login"  # subject: email and IP

REFRESH_IP = Limit("admin_refresh_ip", 60, 60)
# Every step that takes a challenge token.
MFA_IP = Limit("admin_mfa_ip", 30, 900)
# All authenticator codes tried for one account, right or wrong, from every address: a
# stolen password must not buy unlimited guesses. Recovery codes do not count.
CODES_PER_ACCOUNT = Limit("admin_codes", 30, 3600)
CODE_FAILURES = "admin_mfa"  # reserve_attempt; subject: admin id and IP
REAUTH_FAILURES = "admin_reauth"  # reserve_attempt; subject: session id
PASSWORD_FAILURES = "admin_password"  # noqa: S105  # reserve_attempt; subject: admin id
# The first challenge's five tries have no wait between them (SA-05).
CODE_FREE_FAILURES = 5
CODE_MAX_FAILURES = 10

# Wrong passwords and codes of one account, from every address together. The owner gets
# an email when the count reaches the limit; nobody is blocked by it.
FAILURE_ALERT = Limit("admin_failure_alert", 5, 900)
