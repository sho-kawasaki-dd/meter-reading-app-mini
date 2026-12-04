"""集計グラフの縦軸に使う切りのよい目盛りを計算する。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext


@dataclass(frozen=True, slots=True)
class ChartTicks:
    minimum: Decimal
    maximum: Decimal
    interval: Decimal
    decimal_places: int


def _working_precision(*values: Decimal) -> int:
    return max(50, *(len(value.as_tuple().digits) + 20 for value in values))


def _interval_candidates(span: Decimal) -> tuple[Decimal, ...]:
    exponent = span.adjusted()
    return tuple(
        Decimal((0, (digit,), power))
        for power in range(exponent - 2, exponent + 2)
        for digit in (1, 2, 5)
    )


def _select_interval(span: Decimal) -> Decimal:
    candidates = _interval_candidates(span)
    usable = [
        (abs(span / interval - Decimal(5)), interval)
        for interval in candidates
        if Decimal(4) <= span / interval <= Decimal(10)
    ]
    if usable:
        return min(usable)[1]
    return min(
        candidates,
        key=lambda interval: (abs(span / interval - Decimal(5)), interval),
    )


def calculate_chart_ticks(minimum: Decimal, maximum: Decimal) -> ChartTicks | None:
    if not minimum.is_finite() or not maximum.is_finite() or minimum > maximum:
        return None

    with localcontext() as context:
        context.prec = _working_precision(minimum, maximum)
        span = maximum - minimum
        if span:
            interval = _select_interval(span)
            axis_minimum = (minimum / interval).to_integral_value(rounding=ROUND_FLOOR) * interval
            axis_maximum = (maximum / interval).to_integral_value(rounding=ROUND_CEILING) * interval
        else:
            interval = _select_interval(abs(minimum)) if minimum else Decimal(1)
            position = minimum / interval
            axis_minimum = (position.to_integral_value(rounding=ROUND_FLOOR) - 2) * interval
            axis_maximum = (position.to_integral_value(rounding=ROUND_CEILING) + 2) * interval

        interval_float = float(interval)
        if (
            not axis_minimum.is_finite()
            or not axis_maximum.is_finite()
            or axis_minimum >= axis_maximum
            or not math.isfinite(interval_float)
            or interval_float <= 0
        ):
            return None

        steps = int((axis_maximum - axis_minimum) / interval)
        if not 1 <= steps <= 12:
            return None
        exponent = interval.as_tuple().exponent
        if not isinstance(exponent, int):
            return None
        decimal_places = max(0, -exponent)
        previous: float | None = None
        labels: set[str] = set()
        for step in range(steps + 1):
            tick = axis_minimum + interval * step
            rendered = float(tick)
            if not math.isfinite(rendered) or (previous is not None and rendered <= previous):
                return None
            label = format(rendered, f".{decimal_places}f")
            if label in labels:
                return None
            labels.add(label)
            previous = rendered

        return ChartTicks(axis_minimum, axis_maximum, interval, decimal_places)
