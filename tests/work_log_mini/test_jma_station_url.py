from __future__ import annotations

import pytest

from work_log_mini.core.jma_station_url import (
    JmaStationKind,
    JmaStationReference,
    JmaStationUrlError,
    build_jma_daily_url,
    parse_jma_station_url,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php"
            "?prec_no=61&block_no=47759&year=2026&month=11&day=&view=",
            JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47759"),
        ),
        (
            "https://www.data.jma.go.jp/stats/etrn/view/hourly_a1.php?prec_no=01&block_no=0598",
            JmaStationReference(JmaStationKind.AMEDAS, "01", "0598"),
        ),
    ],
)
def test_parse_jma_station_url(url: str, expected: JmaStationReference) -> None:
    assert parse_jma_station_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://www.data.jma.go.jp/stats/etrn/view/daily_s1.php?prec_no=61&block_no=47759",
        "https://example.com/stats/etrn/view/daily_s1.php?prec_no=61&block_no=47759",
        "https://user:password@www.data.jma.go.jp/stats/etrn/view/daily_s1.php"
        "?prec_no=61&block_no=47759",
        "https://www.data.jma.go.jp:443/stats/etrn/view/daily_s1.php?prec_no=61&block_no=47759",
        "https://www.data.jma.go.jp/stats/etrn/view/index.php?prec_no=61&block_no=47759",
        "https://www.data.jma.go.jp/stats/etrn/view/daily.php?prec_no=61&block_no=47759",
        "https://www.data.jma.go.jp/stats/etrn/view/daily_x1.php?prec_no=61&block_no=47759",
        "https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php?prec_no=1&block_no=47759",
        "https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php?prec_no=61&block_no=598",
        "https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php?prec_no=61&block_no=0598x",
        "https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php"
        "?prec_no=61&prec_no=62&block_no=47759",
        "https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php"
        "?prec_no=61&block_no=47759&token=secret",
        "https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php?prec_no=61&block_no=47759#page",
    ],
)
def test_reject_invalid_or_ambiguous_station_url(url: str) -> None:
    with pytest.raises(JmaStationUrlError):
        parse_jma_station_url(url)


def test_build_daily_url_keeps_station_numbers_as_strings() -> None:
    station = JmaStationReference(JmaStationKind.AMEDAS, "01", "0598")

    assert build_jma_daily_url(station, 2026, 11) == (
        "https://www.data.jma.go.jp/stats/etrn/view/daily_a1.php"
        "?prec_no=01&block_no=0598&year=2026&month=11&day=&view="
    )


@pytest.mark.parametrize(("year", "month"), [(0, 1), (10000, 1), (2026, 0), (2026, 13)])
def test_build_daily_url_rejects_invalid_period(year: int, month: int) -> None:
    station = JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47759")

    with pytest.raises(ValueError):
        build_jma_daily_url(station, year, month)
