from __future__ import annotations

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from work_log_mini.core.jma_daily_parser import (
    JmaDailyPage,
    JmaDailyPageError,
    JmaDayStatus,
    WeatherField,
    WeatherQuality,
    WeatherValueStatus,
    _parse_value,
    parse_jma_daily_page,
)
from work_log_mini.core.jma_station_url import JmaStationKind

FIXTURES = Path(__file__).parent / "fixtures" / "jma"
ALL_FIELDS = frozenset(WeatherField)
MEASUREMENT_FIELDS = frozenset(
    {
        WeatherField.PRECIPITATION_TOTAL,
        WeatherField.PRECIPITATION_MAX_1H,
        WeatherField.TEMPERATURE_MAX,
        WeatherField.TEMPERATURE_AVERAGE,
        WeatherField.TEMPERATURE_MIN,
        WeatherField.HUMIDITY_AVERAGE,
        WeatherField.HUMIDITY_MINIMUM,
    }
)


def _read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _minimal_page(
    headers: tuple[str, ...] | None = None,
    values: tuple[str, ...] | None = None,
) -> str:
    default_headers = (
        "降水量 (mm) 最大1時間",
        "降水量 (mm) 合計",
        "湿度（％） 最小",
        "年月日",
        "天気概況 夜",
        "気温（℃） 最低",
        "気温（℃） 平均",
        "天気概況 昼",
        "湿度 (%) 平均",
        "気温(℃) 最高",
    )
    default_values = ("3.5", "12.5", "40", "1", "曇（薄曇）", "-3.1", "5.2", "晴)", "70", "-1.2]")
    columns = headers or default_headers
    row_values = values or default_values
    header_html = "".join(f"<th>{label}</th>" for label in columns)
    data_html = "".join(f"<td>{value}</td>" for value in row_values)
    return (
        "<html><h3>京都（京都府）2026年11月（日ごとの値） 主な要素</h3>"
        f"<table id='tablefix1'><tr>{header_html}</tr><tr>{data_html}</tr></table></html>"
    )


def test_parse_kyoto_sample_finds_all_fields_from_grouped_headers() -> None:
    page = parse_jma_daily_page(
        _read("kyoto_2026-11.html"),
        station_kind=JmaStationKind.OBSERVATORY,
        year=2026,
        month=11,
        expected_station_name="京都",
        expected_observed_fields=(WeatherField.PRECIPITATION_MAX_1H,),
    )

    assert page.station_name == "京都"
    assert page.observed_fields == ALL_FIELDS
    assert len(page.records) == 30
    assert page.day_result(1).status is JmaDayStatus.PUBLISHED
    assert page.records[0].values[WeatherField.TEMPERATURE_MAX].status is WeatherValueStatus.VALUE
    assert (
        page.records[0].values[WeatherField.PRECIPITATION_TOTAL].status
        is WeatherValueStatus.SYMBOL_ONLY
    )
    assert page.records[0].values[WeatherField.TEMPERATURE_MIN].status is WeatherValueStatus.VALUE
    assert page.records[0].values[WeatherField.HUMIDITY_AVERAGE].status is WeatherValueStatus.VALUE
    assert (
        page.records[0].values[WeatherField.PRECIPITATION_MAX_1H].quality
        is WeatherQuality.NO_PHENOMENON
    )
    assert page.records[1].values[WeatherField.PRECIPITATION_MAX_1H].value == "1.5"
    assert page.records[14].values[WeatherField.PRECIPITATION_MAX_1H].value == "13.0"


@pytest.mark.parametrize(
    ("raw", "status", "value", "quality"),
    [
        ("6.0)", WeatherValueStatus.VALUE, "6.0", WeatherQuality.QUASI_NORMAL),
        ("", WeatherValueStatus.BLANK, None, None),
        ("*", WeatherValueStatus.UNRECOGNIZED, None, None),
    ],
)
def test_grouped_hourly_precipitation_keeps_value_status(
    raw: str,
    status: WeatherValueStatus,
    value: str | None,
    quality: WeatherQuality | None,
) -> None:
    soup = BeautifulSoup(_read("kyoto_2026-11.html"), "html.parser")
    table = soup.find("table", id="tablefix1")
    assert table is not None
    row = next(row for row in table.find_all("tr") if row.find("td") is not None)
    row.find_all("td")[4].string = raw

    page = parse_jma_daily_page(
        str(soup),
        station_kind=JmaStationKind.OBSERVATORY,
        year=2026,
        month=11,
    )
    parsed = page.records[0].values[WeatherField.PRECIPITATION_MAX_1H]

    assert (parsed.status, parsed.value, parsed.quality) == (status, value, quality)
    assert parsed.raw == raw


def test_parse_kyotanabe_sample_marks_weather_unobserved() -> None:
    page = parse_jma_daily_page(
        _read("kyotanabe_2026-11.html"),
        station_kind=JmaStationKind.AMEDAS,
        year=2026,
        month=11,
        expected_station_name="京田辺",
    )

    assert page.station_name == "京田辺"
    assert page.observed_fields == MEASUREMENT_FIELDS
    assert len(page.records) == 30
    assert page.records[0].values[WeatherField.PRECIPITATION_TOTAL].value == "0.0"
    assert page.records[0].values[WeatherField.PRECIPITATION_MAX_1H].value == "0.0"
    assert page.records[0].values[WeatherField.TEMPERATURE_AVERAGE].value == "14.7"
    assert all(
        page.records[0].values[field].status is WeatherValueStatus.NOT_OBSERVED
        for field in (WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT)
    )


def test_parser_does_not_depend_on_column_positions_and_normalizes_headers() -> None:
    page = parse_jma_daily_page(
        _minimal_page(),
        station_kind=JmaStationKind.OBSERVATORY,
        year=2026,
        month=11,
        expected_station_name="京都",
    )
    record = page.records[0]

    assert record.values[WeatherField.TEMPERATURE_MAX].value == "-1.2"
    assert record.values[WeatherField.TEMPERATURE_MAX].quality is WeatherQuality.INSUFFICIENT
    assert record.values[WeatherField.TEMPERATURE_MIN].value == "-3.1"
    assert record.values[WeatherField.PRECIPITATION_TOTAL].value == "12.5"
    assert record.values[WeatherField.PRECIPITATION_MAX_1H].value == "3.5"
    assert record.values[WeatherField.TEMPERATURE_AVERAGE].value == "5.2"
    assert record.values[WeatherField.HUMIDITY_AVERAGE].value == "70"
    assert record.values[WeatherField.HUMIDITY_MINIMUM].value == "40"
    assert record.values[WeatherField.WEATHER_DAY].quality is WeatherQuality.QUASI_NORMAL
    assert record.values[WeatherField.WEATHER_NIGHT].value == "曇(薄曇)"
    assert record.values[WeatherField.WEATHER_NIGHT].quality is None


@pytest.mark.parametrize(
    ("raw", "status", "value", "quality"),
    [
        ("12.3)", WeatherValueStatus.VALUE, "12.3", WeatherQuality.QUASI_NORMAL),
        ("12.3]", WeatherValueStatus.VALUE, "12.3", WeatherQuality.INSUFFICIENT),
        ("0.00000000001", WeatherValueStatus.VALUE, "0.00000000001", None),
        ("×", WeatherValueStatus.SYMBOL_ONLY, None, WeatherQuality.MISSING),
        (
            "///",
            WeatherValueStatus.SYMBOL_ONLY,
            None,
            WeatherQuality.MISSING_OR_NOT_OBSERVED,
        ),
        ("#", WeatherValueStatus.SYMBOL_ONLY, None, WeatherQuality.QUESTIONABLE),
        ("--", WeatherValueStatus.SYMBOL_ONLY, None, WeatherQuality.NO_PHENOMENON),
        ("  ", WeatherValueStatus.BLANK, None, None),
        ("*", WeatherValueStatus.UNRECOGNIZED, None, None),
        ("1e2", WeatherValueStatus.UNRECOGNIZED, None, None),
        ("NaN", WeatherValueStatus.UNRECOGNIZED, None, None),
    ],
)
def test_parse_numeric_weather_values_strictly(
    raw: str,
    status: WeatherValueStatus,
    value: str | None,
    quality: WeatherQuality | None,
) -> None:
    parsed = _parse_value(raw, WeatherField.TEMPERATURE_MAX)

    assert (parsed.status, parsed.value, parsed.quality) == (status, value, quality)
    assert parsed.raw == raw


def test_weather_text_keeps_balanced_parentheses_and_only_strips_unmatched_suffix() -> None:
    balanced = _parse_value("晴（にわか雨）", WeatherField.WEATHER_DAY)
    marked = _parse_value("晴)", WeatherField.WEATHER_DAY)
    insufficient = _parse_value("曇]", WeatherField.WEATHER_NIGHT)
    unknown = _parse_value("晴*", WeatherField.WEATHER_DAY)

    assert (balanced.status, balanced.value, balanced.quality) == (
        WeatherValueStatus.VALUE,
        "晴(にわか雨)",
        None,
    )
    assert (marked.status, marked.value, marked.quality) == (
        WeatherValueStatus.VALUE,
        "晴",
        WeatherQuality.QUASI_NORMAL,
    )
    assert (insufficient.status, insufficient.value, insufficient.quality) == (
        WeatherValueStatus.VALUE,
        "曇",
        WeatherQuality.INSUFFICIENT,
    )
    assert unknown.status is WeatherValueStatus.UNRECOGNIZED


def test_missing_day_is_reported_as_pending_unpublished() -> None:
    page = parse_jma_daily_page(
        _read("processed/kyoto_2026-11_missing-day-28.html"),
        station_kind=JmaStationKind.OBSERVATORY,
        year=2026,
        month=11,
    )

    assert page.day_result(28).status is JmaDayStatus.PENDING_UNPUBLISHED
    assert page.day_result(28).record is None
    assert page.day_result(27).status is JmaDayStatus.PUBLISHED


def test_missing_optional_columns_are_not_observed_but_blank_columns_warn() -> None:
    headers = ("年月日", "気温(℃) 最高", "気温(℃) 最低", "湿度(%) 平均")
    values = ("1", "10.0", "2.0", "")
    page = parse_jma_daily_page(
        _minimal_page(headers, values),
        station_kind=JmaStationKind.OBSERVATORY,
        year=2026,
        month=11,
    )

    assert page.observed_fields == {
        WeatherField.TEMPERATURE_MAX,
        WeatherField.TEMPERATURE_MIN,
        WeatherField.HUMIDITY_AVERAGE,
    }
    assert WeatherField.HUMIDITY_AVERAGE in page.all_blank_fields
    assert (
        page.records[0].values[WeatherField.WEATHER_DAY].status is WeatherValueStatus.NOT_OBSERVED
    )
    assert (
        page.records[0].values[WeatherField.HUMIDITY_MINIMUM].status
        is WeatherValueStatus.NOT_OBSERVED
    )
    assert page.records[0].values[WeatherField.HUMIDITY_AVERAGE].status is WeatherValueStatus.BLANK
    assert (
        page.records[0].values[WeatherField.PRECIPITATION_TOTAL].status
        is WeatherValueStatus.NOT_OBSERVED
    )
    assert (
        page.records[0].values[WeatherField.TEMPERATURE_AVERAGE].status
        is WeatherValueStatus.NOT_OBSERVED
    )


@pytest.mark.parametrize(
    ("replacement", "expected"),
    [
        ("×", WeatherQuality.MISSING),
        ("///", WeatherQuality.MISSING_OR_NOT_OBSERVED),
        ("--", WeatherQuality.NO_PHENOMENON),
        ("*", None),
    ],
)
def test_one_unrecognized_field_does_not_discard_other_fields(
    replacement: str, expected: WeatherQuality | None
) -> None:
    soup = BeautifulSoup(_minimal_page(), "html.parser")
    table = soup.find("table", id="tablefix1")
    assert table is not None
    cells = table.find_all("tr")[1].find_all("td")
    cells[9].string = replacement
    page = parse_jma_daily_page(
        str(soup),
        station_kind=JmaStationKind.OBSERVATORY,
        year=2026,
        month=11,
    )
    record = page.records[0]

    assert record.values[WeatherField.TEMPERATURE_MAX].status is (
        WeatherValueStatus.SYMBOL_ONLY if expected is not None else WeatherValueStatus.UNRECOGNIZED
    )
    assert record.values[WeatherField.TEMPERATURE_MAX].quality is expected
    assert record.values[WeatherField.TEMPERATURE_MIN].status is WeatherValueStatus.VALUE
    assert record.values[WeatherField.WEATHER_DAY].status is WeatherValueStatus.VALUE


def test_registered_observed_column_must_remain_present() -> None:
    with pytest.raises(JmaDailyPageError, match="登録済みの観測項目列"):
        parse_jma_daily_page(
            _minimal_page(
                ("年月日", "気温(℃) 最高", "気温(℃) 最低"),
                ("1", "10", "2"),
            ),
            station_kind=JmaStationKind.OBSERVATORY,
            year=2026,
            month=11,
            expected_observed_fields=(WeatherField.HUMIDITY_AVERAGE,),
        )


def test_amedas_without_humidity_columns_is_valid() -> None:
    page = parse_jma_daily_page(
        _minimal_page(
            ("年月日", "気温(℃) 最高", "気温(℃) 最低"),
            ("1", "10", "2"),
        ),
        station_kind=JmaStationKind.AMEDAS,
        year=2026,
        month=11,
    )

    assert page.observed_fields == {
        WeatherField.TEMPERATURE_MAX,
        WeatherField.TEMPERATURE_MIN,
    }
    assert page.records[0].values[WeatherField.HUMIDITY_AVERAGE].status is (
        WeatherValueStatus.NOT_OBSERVED
    )


def test_additional_unrelated_columns_are_ignored() -> None:
    headers = (
        "降水量(mm) 合計",
        "年月日",
        "天気概況 夜",
        "気温(℃) 最低",
        "天気概況 昼",
        "湿度(%) 平均",
        "気温(℃) 最高",
        "湿度(%) 最小",
    )
    values = ("0.0", "1", "曇", "-3.1", "晴", "70", "-1.2", "40")
    page = parse_jma_daily_page(
        _minimal_page(headers, values),
        station_kind=JmaStationKind.OBSERVATORY,
        year=2026,
        month=11,
    )

    assert page.observed_fields == ALL_FIELDS - {
        WeatherField.PRECIPITATION_MAX_1H,
        WeatherField.TEMPERATURE_AVERAGE,
    }


def test_rejects_wrong_heading_location_or_period() -> None:
    with pytest.raises(JmaDailyPageError, match="地点名"):
        parse_jma_daily_page(
            _minimal_page().replace("京都（京都府）", "大阪（大阪府）"),
            station_kind=JmaStationKind.OBSERVATORY,
            year=2026,
            month=11,
            expected_station_name="京都",
        )
    with pytest.raises(JmaDailyPageError, match="見出し"):
        parse_jma_daily_page(
            _minimal_page().replace("2026年11月", "2026年10月"),
            station_kind=JmaStationKind.OBSERVATORY,
            year=2026,
            month=11,
        )


def test_rejects_maintenance_page_and_missing_daily_table() -> None:
    for html in (
        "<html><h3>メンテナンス中</h3></html>",
        "<html><h3>京都（京都府）2026年11月（日ごとの値）</h3></html>",
    ):
        with pytest.raises(JmaDailyPageError):
            parse_jma_daily_page(
                html,
                station_kind=JmaStationKind.OBSERVATORY,
                year=2026,
                month=11,
            )


@pytest.mark.parametrize(("first_day", "second_day"), [("1", "1"), ("2", "1"), ("0", "2")])
def test_rejects_duplicate_reversed_or_out_of_range_dates(first_day: str, second_day: str) -> None:
    html = (
        "<h3>京都（京都府）2026年11月（日ごとの値）</h3>"
        "<table id='tablefix1'><tr><th>年月日</th><th>気温（℃）最高</th>"
        "<th>気温（℃）最低</th></tr>"
        f"<tr><td>{first_day}</td><td>10</td><td>1</td></tr>"
        f"<tr><td>{second_day}</td><td>11</td><td>2</td></tr></table>"
    )

    with pytest.raises(JmaDailyPageError):
        parse_jma_daily_page(
            html,
            station_kind=JmaStationKind.OBSERVATORY,
            year=2026,
            month=11,
        )


def test_rejects_wrong_measurement_unit() -> None:
    with pytest.raises(JmaDailyPageError, match="単位"):
        parse_jma_daily_page(
            _minimal_page(
                ("年月日", "気温(°F) 最高", "気温(°F) 最低"),
                ("1", "10", "2"),
            ),
            station_kind=JmaStationKind.OBSERVATORY,
            year=2026,
            month=11,
        )


def test_rejects_wrong_precipitation_unit() -> None:
    with pytest.raises(JmaDailyPageError, match="単位"):
        parse_jma_daily_page(
            _minimal_page(
                ("年月日", "降水量 (cm) 合計", "気温(℃) 最高", "気温(℃) 最低"),
                ("1", "10", "10", "2"),
            ),
            station_kind=JmaStationKind.OBSERVATORY,
            year=2026,
            month=11,
        )


def test_amedas_rejects_weather_observation_configuration() -> None:
    with pytest.raises(JmaDailyPageError, match="アメダス地点"):
        parse_jma_daily_page(
            _minimal_page(
                ("年月日", "気温(℃) 最高", "気温(℃) 最低"),
                ("1", "10", "2"),
            ),
            station_kind=JmaStationKind.AMEDAS,
            year=2026,
            month=11,
            expected_observed_fields=(WeatherField.WEATHER_DAY,),
        )


def test_parser_result_is_a_daily_page_contract() -> None:
    page = parse_jma_daily_page(
        _minimal_page(),
        station_kind=JmaStationKind.OBSERVATORY,
        year=2026,
        month=11,
    )

    assert isinstance(page, JmaDailyPage)
