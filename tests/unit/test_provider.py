"""Which payment provider the app starts with, and where it may send people."""

import pytest

from app.core.clock import SystemClock
from app.modules.bookings.payments import is_allowed
from app.modules.bookings.provider import build_provider
from tests.helpers import make_settings


def test_a_provider_without_an_adapter_stops_the_start() -> None:
    settings = make_settings(payment_provider="paypal")
    with pytest.raises(ValueError, match="no adapter"):
        build_provider(settings, SystemClock())


def test_the_list_of_hosts() -> None:
    hosts = make_settings(payment_checkout_hosts=" Pay.example.com, ,b.example.com").checkout_hosts
    assert hosts == {"pay.example.com", "b.example.com"}
    assert is_allowed("https://pay.example.com/x?y=1", hosts)
    for url in (
        "https://pay.example.com\\@evil.example/",
        "https://pay.example.com\n/",
        "https://pay.example.com/a b",
        "https://[pay.example.com/",
        "https:pay.example.com",
        "//pay.example.com/",
        "",
    ):
        assert not is_allowed(url, hosts), url
    assert not is_allowed("https:///x", make_settings(payment_checkout_hosts="").checkout_hosts)
