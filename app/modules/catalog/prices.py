"""The "from" price of a destination."""

from collections import Counter
from collections.abc import Sequence
from typing import NamedTuple

CURRENCIES = ("USD", "NPR")


class Price(NamedTuple):
    amount: int
    currency: str


def from_price(prices: Sequence[Price]) -> Price | None:
    """The cheapest in the currency most packages use. Nothing is ever converted, so prices
    in the other currency are left out of the comparison."""
    if not prices:
        return None
    counts = Counter(price.currency for price in prices)
    main = min(counts, key=lambda currency: (-counts[currency], CURRENCIES.index(currency)))
    return min(price for price in prices if price.currency == main)
