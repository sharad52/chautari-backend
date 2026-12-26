"""Superadmin rate limits (D1, SA-05). They fail closed: without Redis nobody can guess
passwords or codes unlimited, and nobody can sign in (SA-11)."""

from app.core.ratelimit import Limit

LOGIN_IP = Limit("admin_login_ip", 20, 900)
LOGIN_NETWORK = Limit("admin_login_net", 100, 3600)

# Progressive delay after wrong passwords (RateLimiter.reserve_attempt).
LOGIN_FAILURES = "admin_login"  # subject: email and IP

# Wrong passwords and codes of one account, from every address together. The owner gets
# an email when the count reaches the limit; nobody is blocked by it.
FAILURE_ALERT = Limit("admin_failure_alert", 5, 900)
