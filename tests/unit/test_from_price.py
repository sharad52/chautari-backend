"""The "from" price of a destination, as src/lib/money.ts picks it."""

from app.modules.catalog.prices import Price, from_price


def test_no_packages_no_price() -> None:
    assert from_price([]) is None


def test_the_cheapest_in_the_most_used_currency() -> None:
    prices = [Price(900, "USD"), Price(120_000, "NPR"), Price(800, "USD")]
    assert from_price(prices) == Price(800, "USD")


def test_a_tie_goes_to_dollars() -> None:
    """The amounts are never compared across currencies."""
    assert from_price([Price(1, "NPR"), Price(900, "USD")]) == Price(900, "USD")
