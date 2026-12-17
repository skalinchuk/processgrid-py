"""What a skill of ``weighing.py`` uses."""

from decimal import Decimal


def grams(kilograms: Decimal) -> int:
    """Return kilograms in grams."""
    return int(kilograms * 1000)
