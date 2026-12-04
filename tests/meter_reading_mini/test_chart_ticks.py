from __future__ import annotations

from decimal import Decimal

import pytest

from meter_reading_mini.ui.chart_ticks import calculate_chart_ticks


@pytest.mark.parametrize(
    ("minimum", "maximum", "interval"),
    [
        ("0", "5", "1"),
        ("0", "10", "2"),
        ("0", "25", "5"),
        ("-3", "7", "2"),
        ("0.001", "0.009", "0.002"),
        ("1000000", "1080000", "20000"),
    ],
)
def test_chart_ticks_use_nice_intervals_and_cover_data(
    minimum: str, maximum: str, interval: str
) -> None:
    ticks = calculate_chart_ticks(Decimal(minimum), Decimal(maximum))

    assert ticks is not None
    assert ticks.interval == Decimal(interval)
    assert ticks.minimum <= Decimal(minimum)
    assert ticks.maximum >= Decimal(maximum)
    exponent = Decimal(interval).as_tuple().exponent
    assert isinstance(exponent, int)
    assert ticks.decimal_places == max(0, -exponent)
    assert (ticks.maximum - ticks.minimum) % ticks.interval == 0


def test_chart_ticks_expand_equal_values_around_the_value() -> None:
    ticks = calculate_chart_ticks(Decimal("100"), Decimal("100"))

    assert ticks is not None
    assert ticks.minimum == Decimal("60")
    assert ticks.maximum == Decimal("140")
    assert ticks.interval == Decimal("20")


def test_chart_ticks_expand_zero_around_zero() -> None:
    ticks = calculate_chart_ticks(Decimal(0), Decimal(0))

    assert ticks is not None
    assert ticks.minimum == Decimal("-2")
    assert ticks.maximum == Decimal("2")
    assert ticks.interval == Decimal("1")


@pytest.mark.parametrize(
    ("minimum", "maximum"),
    [
        (Decimal("NaN"), Decimal("1")),
        (Decimal("0"), Decimal("Infinity")),
        (Decimal("2"), Decimal("1")),
        (Decimal("1e16"), Decimal("10000000000000002")),
    ],
)
def test_chart_ticks_reject_invalid_or_indistinguishable_values(
    minimum: Decimal, maximum: Decimal
) -> None:
    assert calculate_chart_ticks(minimum, maximum) is None


def test_chart_ticks_keep_decimal_arithmetic_exact() -> None:
    ticks = calculate_chart_ticks(Decimal("0.1"), Decimal("0.3"))

    assert ticks is not None
    assert ticks.interval == Decimal("0.05")
    assert ticks.minimum == Decimal("0.10")
    assert ticks.maximum == Decimal("0.30")
