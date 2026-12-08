from __future__ import annotations

import calendar
import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum

from bs4 import BeautifulSoup
from bs4.element import Tag

from work_log_mini.core.errors import WeatherFetchError
from work_log_mini.core.jma_station_url import JmaStationKind


class JmaDailyPageError(ValueError, WeatherFetchError):
    """日別値ページの内容または構成が想定と異なる。"""


class WeatherField(StrEnum):
    WEATHER_DAY = "weather_day"
    WEATHER_NIGHT = "weather_night"
    PRECIPITATION_TOTAL = "precipitation_total"
    PRECIPITATION_MAX_1H = "precipitation_max_1h"
    TEMPERATURE_MAX = "temperature_max"
    TEMPERATURE_AVERAGE = "temperature_average"
    TEMPERATURE_MIN = "temperature_min"
    HUMIDITY_AVERAGE = "humidity_average"
    HUMIDITY_MINIMUM = "humidity_minimum"


class WeatherValueStatus(StrEnum):
    VALUE = "value"
    SYMBOL_ONLY = "symbol_only"
    BLANK = "blank"
    NOT_OBSERVED = "not_observed"
    UNRECOGNIZED = "unrecognized"


class WeatherQuality(StrEnum):
    QUASI_NORMAL = "quasi_normal"
    INSUFFICIENT = "insufficient"
    MISSING = "missing"
    MISSING_OR_NOT_OBSERVED = "missing_or_not_observed"
    QUESTIONABLE = "questionable"
    NO_PHENOMENON = "no_phenomenon"


class JmaDayStatus(StrEnum):
    PUBLISHED = "published"
    PENDING_UNPUBLISHED = "pending_unpublished"


@dataclass(frozen=True, slots=True)
class JmaWeatherValue:
    status: WeatherValueStatus
    value: str | None
    quality: WeatherQuality | None
    raw: str


@dataclass(frozen=True, slots=True)
class JmaDailyRecord:
    day: int
    values: dict[WeatherField, JmaWeatherValue]


@dataclass(frozen=True, slots=True)
class JmaDayResult:
    day: int
    status: JmaDayStatus
    record: JmaDailyRecord | None


@dataclass(frozen=True, slots=True)
class JmaDailyPage:
    station_name: str
    station_kind: JmaStationKind
    year: int
    month: int
    observed_fields: frozenset[WeatherField]
    all_blank_fields: frozenset[WeatherField]
    records: tuple[JmaDailyRecord, ...]

    def day_result(self, day: int) -> JmaDayResult:
        if not 1 <= day <= calendar.monthrange(self.year, self.month)[1]:
            raise ValueError("日が対象月の範囲外です。")
        record = next((item for item in self.records if item.day == day), None)
        if record is None:
            return JmaDayResult(day, JmaDayStatus.PENDING_UNPUBLISHED, None)
        return JmaDayResult(day, JmaDayStatus.PUBLISHED, record)


_QUALITY_ONLY: dict[str, WeatherQuality] = {
    "×": WeatherQuality.MISSING,
    "///": WeatherQuality.MISSING_OR_NOT_OBSERVED,
    "#": WeatherQuality.QUESTIONABLE,
    "--": WeatherQuality.NO_PHENOMENON,
}
_NUMERIC_VALUE = re.compile(r"(?P<number>[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))(?P<mark>[)\]]?)\Z")
_WEATHER_TEXT = re.compile(r"[\u3040-\u30ff\u3400-\u9fff々〆ヶー・、，。()（）\[\]［］]+")
_HEADING = re.compile(r"(?P<station>.+?)\([^)]*\)(?P<year>[0-9]{4})年(?P<month>[0-9]{1,2})月")
_SUMMARY_FIELDS = frozenset({WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT})
_NUMERIC_FIELDS = frozenset(WeatherField) - _SUMMARY_FIELDS
_FIELD_ORDER = tuple(WeatherField)


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def _normalized_header(text: str) -> str:
    return re.sub(r"\s+", "", _nfkc(text)).replace("\xa0", "")


def _cell_text(cell: Tag) -> str:
    return cell.get_text("", strip=True).replace("\xa0", " ").strip()


def _direct_cells(row: Tag) -> list[Tag]:
    return row.find_all(["th", "td"], recursive=False)


def _is_body_row(row: Tag) -> bool:
    cells = _direct_cells(row)
    return bool(cells) and all(cell.name == "td" for cell in cells)


def _span(cell: Tag, attribute: str) -> int:
    value = cell.get(attribute)
    if value is None:
        return 1
    if not isinstance(value, str):
        raise JmaDailyPageError("表見出しの結合セル指定が不正です。")
    try:
        return int(value)
    except ValueError as error:
        raise JmaDailyPageError("表見出しの結合セル指定が不正です。") from error


def _header_columns(header_rows: list[Tag]) -> dict[int, tuple[str, ...]]:
    active: dict[int, tuple[int, str]] = {}
    grid: list[dict[int, str]] = []
    for row_index, row in enumerate(header_rows):
        active = {column: entry for column, entry in active.items() if entry[0] >= row_index}
        current: dict[int, str] = {}
        column = 0
        for cell in _direct_cells(row):
            while column in active:
                current[column] = active[column][1]
                column += 1
            text = _normalized_header(_cell_text(cell))
            colspan = _span(cell, "colspan")
            rowspan = _span(cell, "rowspan")
            if colspan < 1 or rowspan < 1:
                raise JmaDailyPageError("表見出しの結合セル指定が不正です。")
            for offset in range(colspan):
                position = column + offset
                current[position] = text
                if rowspan > 1:
                    active[position] = (row_index + rowspan - 1, text)
            column += colspan
        for position, (_, text) in active.items():
            current.setdefault(position, text)
        grid.append(current)

    width = max((max(row, default=-1) for row in grid), default=-1) + 1
    result: dict[int, tuple[str, ...]] = {}
    for column in range(width):
        labels: list[str] = []
        for row in grid:
            label = row.get(column, "")
            if label and (not labels or labels[-1] != label):
                labels.append(label)
        result[column] = tuple(labels)
    return result


def _has_unit(labels: tuple[str, ...], unit: str) -> bool:
    joined = "".join(labels)
    if unit == "celsius":
        return "°C" in joined or "℃" in joined
    if unit == "mm":
        return "mm" in joined
    return "%" in joined or "％" in joined


def _field_candidates(headers: dict[int, tuple[str, ...]], group: str, label: str) -> list[int]:
    normalized_group = _normalized_header(group)
    normalized_label = _normalized_header(label)
    return [
        column
        for column, labels in headers.items()
        if normalized_group in "".join(labels) and any(normalized_label in part for part in labels)
    ]


def _find_field_column(
    headers: dict[int, tuple[str, ...]],
    field: WeatherField,
    group: str,
    label: str,
    unit: str | None = None,
    *,
    required: bool = False,
) -> int | None:
    candidates = _field_candidates(headers, group, label)
    if not candidates:
        if required:
            raise JmaDailyPageError(f"必須の表見出しがありません: {field.value}")
        return None
    if len(candidates) != 1:
        raise JmaDailyPageError(f"表見出しを一意に特定できません: {field.value}")
    column = candidates[0]
    if unit is not None and not _has_unit(headers[column], unit):
        raise JmaDailyPageError(f"表見出しの単位が想定と異なります: {field.value}")
    return column


def _date_column(headers: dict[int, tuple[str, ...]]) -> int:
    candidates = [
        column
        for column, labels in headers.items()
        if any("年月日" in label or "日付" in label or label == "日" for label in labels)
    ]
    if len(candidates) != 1:
        raise JmaDailyPageError("日付の見出しを一意に特定できません。")
    return candidates[0]


def _extract_heading(
    soup: BeautifulSoup,
    year: int,
    month: int,
    expected_station_name: str | None,
) -> str:
    matches: list[str] = []
    for heading in soup.find_all("h3"):
        text = _normalized_header(heading.get_text(" ", strip=True))
        if "日ごとの値" not in text:
            continue
        match = _HEADING.match(text)
        if match is None:
            continue
        if int(match.group("year")) != year or int(match.group("month")) != month:
            continue
        matches.append(match.group("station"))
    if len(matches) != 1:
        raise JmaDailyPageError("地点名・年月・「日ごとの値」の見出しを確認できません。")
    station_name = matches[0]
    if expected_station_name is not None and _normalized_header(station_name) != _normalized_header(
        expected_station_name
    ):
        raise JmaDailyPageError("ページの地点名が登録済みの地点名と一致しません。")
    return station_name


def _parse_value(raw: str, field: WeatherField) -> JmaWeatherValue:
    normalized = _nfkc(raw.strip())
    if not normalized:
        return JmaWeatherValue(WeatherValueStatus.BLANK, None, None, raw)
    quality_only = _QUALITY_ONLY.get(normalized)
    if quality_only is not None:
        return JmaWeatherValue(WeatherValueStatus.SYMBOL_ONLY, None, quality_only, raw)

    if field in _NUMERIC_FIELDS:
        match = _NUMERIC_VALUE.fullmatch(normalized)
        if match is None:
            return JmaWeatherValue(WeatherValueStatus.UNRECOGNIZED, None, None, raw)
        try:
            number = Decimal(match.group("number"))
        except InvalidOperation:
            return JmaWeatherValue(WeatherValueStatus.UNRECOGNIZED, None, None, raw)
        if not number.is_finite():
            return JmaWeatherValue(WeatherValueStatus.UNRECOGNIZED, None, None, raw)
        mark = match.group("mark")
        quality = (
            WeatherQuality.QUASI_NORMAL
            if mark == ")"
            else WeatherQuality.INSUFFICIENT
            if mark == "]"
            else None
        )
        return JmaWeatherValue(WeatherValueStatus.VALUE, format(number, "f"), quality, raw)

    if field not in _SUMMARY_FIELDS:
        return JmaWeatherValue(WeatherValueStatus.UNRECOGNIZED, None, None, raw)
    text = normalized
    quality: WeatherQuality | None = None
    if text.endswith(")") and text[:-1].count("(") <= text[:-1].count(")"):
        text = text[:-1]
        quality = WeatherQuality.QUASI_NORMAL
    elif text.endswith("]") and text[:-1].count("[") <= text[:-1].count("]"):
        text = text[:-1]
        quality = WeatherQuality.INSUFFICIENT
    if not text or _WEATHER_TEXT.fullmatch(text) is None:
        return JmaWeatherValue(WeatherValueStatus.UNRECOGNIZED, None, None, raw)
    return JmaWeatherValue(WeatherValueStatus.VALUE, text, quality, raw)


def normalize_weather_value(raw: str, field: WeatherField) -> JmaWeatherValue:
    """気象庁の生値を項目別の正規化結果へ変換する。"""
    return _parse_value(raw, field)


def parse_jma_daily_page(
    html: str | bytes,
    *,
    station_kind: JmaStationKind,
    year: int,
    month: int,
    expected_station_name: str | None = None,
    expected_observed_fields: Collection[WeatherField] = (),
    encoding: str | None = None,
) -> JmaDailyPage:
    """気象庁の日別値 HTML を見出し構造から解析する。"""
    if not 1 <= year <= 9999 or not 1 <= month <= 12:
        raise ValueError("対象年月が不正です。")
    try:
        soup = BeautifulSoup(html, "html.parser", from_encoding=encoding)
    except (LookupError, UnicodeError) as error:
        raise JmaDailyPageError("HTML の文字コードを解釈できません。") from error

    station_name = _extract_heading(soup, year, month, expected_station_name)
    tables = soup.find_all("table", id="tablefix1")
    if len(tables) != 1:
        raise JmaDailyPageError("日別値の表 table#tablefix1 を確認できません。")
    table = tables[0]
    rows = [row for row in table.find_all("tr") if row.find_parent("table") is table]
    body_start = next((index for index, row in enumerate(rows) if _is_body_row(row)), None)
    if body_start is None:
        raise JmaDailyPageError("日別値のデータ行がありません。")

    headers = _header_columns(rows[:body_start])
    day_column = _date_column(headers)
    columns: dict[WeatherField, int] = {}
    for field, group, label, unit in (
        (WeatherField.PRECIPITATION_TOTAL, "降水量", "合計", "mm"),
        (WeatherField.PRECIPITATION_MAX_1H, "降水量", "最大1時間", "mm"),
        (WeatherField.TEMPERATURE_MAX, "気温", "最高", "celsius"),
        (WeatherField.TEMPERATURE_AVERAGE, "気温", "平均", "celsius"),
        (WeatherField.TEMPERATURE_MIN, "気温", "最低", "celsius"),
        (WeatherField.HUMIDITY_AVERAGE, "湿度", "平均", "percent"),
        (WeatherField.HUMIDITY_MINIMUM, "湿度", "最小", "percent"),
    ):
        column = _find_field_column(
            headers,
            field,
            group,
            label,
            unit,
            required=field in {WeatherField.TEMPERATURE_MAX, WeatherField.TEMPERATURE_MIN},
        )
        if column is not None:
            columns[field] = column
    if station_kind is JmaStationKind.OBSERVATORY:
        for field, label in (
            (WeatherField.WEATHER_DAY, "昼"),
            (WeatherField.WEATHER_NIGHT, "夜"),
        ):
            column = _find_field_column(headers, field, "天気概況", label)
            if column is not None:
                columns[field] = column

    if station_kind is JmaStationKind.AMEDAS and any(
        field in expected_observed_fields
        for field in (WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT)
    ):
        raise JmaDailyPageError("アメダス地点に天気概況の観測項目は設定できません。")
    for field in expected_observed_fields:
        if field not in columns:
            raise JmaDailyPageError(f"登録済みの観測項目列がありません: {field.value}")

    max_day = calendar.monthrange(year, month)[1]
    records: list[JmaDailyRecord] = []
    for row in rows[body_start:]:
        if not _is_body_row(row):
            continue
        cells = _direct_cells(row)
        if day_column >= len(cells):
            raise JmaDailyPageError("日付セルが表見出しの列数に足りません。")
        day_text = _nfkc(_cell_text(cells[day_column]))
        if re.fullmatch(r"[0-9]{1,2}", day_text) is None:
            continue
        day = int(day_text)
        if not 1 <= day <= max_day:
            raise JmaDailyPageError(f"対象月の範囲外の日付があります: {day}")
        if records and day <= records[-1].day:
            raise JmaDailyPageError("日付が重複しているか昇順ではありません。")
        required_width = max((day_column, *columns.values()))
        if required_width >= len(cells):
            raise JmaDailyPageError(f"{day} 日のデータ列が見出しと一致しません。")

        values: dict[WeatherField, JmaWeatherValue] = {}
        for field in _FIELD_ORDER:
            column = columns.get(field)
            values[field] = (
                _parse_value(_cell_text(cells[column]), field)
                if column is not None
                else JmaWeatherValue(WeatherValueStatus.NOT_OBSERVED, None, None, "")
            )
        records.append(JmaDailyRecord(day, values))
    if not records:
        raise JmaDailyPageError("日別値のデータ行がありません。")

    observed_fields = frozenset(columns)
    all_blank_fields = frozenset(
        field
        for field in observed_fields
        if all(record.values[field].status is WeatherValueStatus.BLANK for record in records)
    )
    return JmaDailyPage(
        station_name=station_name,
        station_kind=station_kind,
        year=year,
        month=month,
        observed_fields=observed_fields,
        all_blank_fields=all_blank_fields,
        records=tuple(records),
    )
