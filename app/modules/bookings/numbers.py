"""Booking numbers people can read out: no I, O, 0 or 1 (BK-05)."""

import re
import secrets

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
WELL_FORMED = re.compile(r"HST-[A-HJ-NP-Z2-9]{6}")


def new_number() -> str:
    return "HST-" + "".join(secrets.choice(ALPHABET) for _ in range(6))
