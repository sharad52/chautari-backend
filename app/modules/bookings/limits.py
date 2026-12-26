"""Limits per visitor (D1). They fail open: without Redis people can still book, and the
seats are safe in PostgreSQL."""

from app.core.ratelimit import Limit

QUOTES = Limit("quote", 30, 3600)
BOOKINGS = Limit("booking", 10, 3600)
PAYMENTS = Limit("payment", 10, 3600)
# Per IP, not per visitor: the browser that comes back may be signed out.
RETURNS = Limit("payment-return", 60, 3600)
