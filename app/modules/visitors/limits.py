"""Visitor rate limits (D1 plus the limits approved with the visitor-auth plan).

Subjects are hashed before they reach Redis. Email-send limits are kept per
endpoint, so a signup does not use up the person's resend or reset allowance.
"""

from app.core.ratelimit import Limit

LOGIN_IP = Limit("login_ip", 20, 900)
LOGIN_NETWORK = Limit("login_net", 100, 3600)
EMAIL_SEND_PER_EMAIL = Limit("email_send", 3, 3600)
EMAIL_SEND_PER_IP = Limit("email_send_ip", 10, 3600)
EMAIL_SEND_NETWORK = Limit("email_send_net", 100, 3600)  # as for login; D1 sets no number
TOKEN_IP = Limit("token_ip", 20, 900)
REFRESH_IP = Limit("refresh_ip", 60, 60)

# Progressive delay after wrong passwords (RateLimiter.reserve_attempt).
LOGIN_FAILURES = "login"  # subject: _login_subject()
PASSWORD_CONFIRM_FAILURES = "password_confirm"  # noqa: S105  # a limit name; subject: visitor id
