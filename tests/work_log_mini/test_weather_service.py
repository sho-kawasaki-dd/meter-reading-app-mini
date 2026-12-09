from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from itertools import count
from pathlib import Path
from threading import Event

import pytest

from work_log_mini.core.contracts import ClientRecord
from work_log_mini.core.errors import WeatherFetchError, WorkLogError
from work_log_mini.core.jma_daily_parser import JmaDailyPage, JmaDailyPageError, WeatherField
from work_log_mini.core.jma_station_url import JmaStationKind, JmaStationReference
from work_log_mini.core.service import WorkLogService
from work_log_mini.core.weather_contracts import JournalWeatherFetchPlan, JournalWeatherFetchTarget
from work_log_mini.db.connection import connect
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository

CLIENT_ID = "00000000-0000-4000-8000-000000000001"
STATION_URL = "https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php?prec_no=61&block_no=47759"


class _Common:
    def __init__(self, *, active: bool = True, timezone: str = "Asia/Tokyo") -> None:
        self.active = active
        self.timezone = timezone

    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        del include_inactive
        return [ClientRecord(CLIENT_ID, "建物", 0, self.active)]

    def list_staff(self, *, include_inactive: bool = False):
        del include_inactive
        return []

    def get_timezone(self) -> str:
        return self.timezone


class _Fetcher:
    def __init__(
        self,
        *,
        fail: bool = False,
        malformed: bool = False,
        station_kind: JmaStationKind = JmaStationKind.OBSERVATORY,
    ):
        self.fail = fail
        self.malformed = malformed
        self.station_kind = station_kind
        self.calls: list[tuple[JmaStationReference, int, int, str | None]] = []

    def fetch_daily_page(
        self,
        station: JmaStationReference,
        year: int,
        month: int,
        *,
        expected_station_name: str | None = None,
        expected_observed_fields: tuple[WeatherField, ...] = (),
        cancel_event: Event | None = None,
    ) -> JmaDailyPage:
        del expected_observed_fields, cancel_event
        self.calls.append((station, year, month, expected_station_name))
        if self.malformed:
            raise JmaDailyPageError("試験用のページ構成異常")
        if self.fail:
            raise WeatherFetchError("試験用の通信失敗")
        observed_fields = frozenset(
            {
                WeatherField.PRECIPITATION_TOTAL,
                WeatherField.PRECIPITATION_MAX_1H,
                WeatherField.TEMPERATURE_MAX,
                WeatherField.TEMPERATURE_AVERAGE,
                WeatherField.TEMPERATURE_MIN,
            }
            if station.station_kind is JmaStationKind.AMEDAS
            else {
                WeatherField.WEATHER_DAY,
                WeatherField.PRECIPITATION_TOTAL,
                WeatherField.PRECIPITATION_MAX_1H,
                WeatherField.TEMPERATURE_MAX,
                WeatherField.TEMPERATURE_AVERAGE,
                WeatherField.TEMPERATURE_MIN,
            }
        )
        return JmaDailyPage(
            "京都",
            station.station_kind,
            year,
            month,
            observed_fields,
            frozenset({WeatherField.HUMIDITY_AVERAGE} & observed_fields),
            (),
        )


@pytest.fixture
def weather_environment(tmp_path: Path):
    database_path = tmp_path / "work_log.db"
    create_database(database_path)
    with closing(connect(database_path)) as connection:
        repository = SQLiteJournalRepository(connection)
        fetcher = _Fetcher()
        service = WorkLogService(
            _Common(),
            repository,
            weather_repository=repository,
            weather_fetcher=fetcher,
            clock=lambda: datetime(2026, 4, 15, 12, tzinfo=UTC),
        )
        yield connection, repository, fetcher, service


def _register(service: WorkLogService, url: str = STATION_URL):
    confirmation = service.preview_weather_station(url)
    return service.register_weather_station(
        confirmation,
        "京都",
        confirmation.all_blank_fields,
    )


@pytest.mark.parametrize("fail", [False, True])
def test_comparison_batch_reuses_station_page_even_after_cache_ttl(
    weather_environment, fail: bool
) -> None:
    connection, _repository, fetcher, service = weather_environment
    station = _register(service)
    fetcher.calls.clear()
    fetcher.fail = fail
    ticks = count(step=1000)
    service._weather_monotonic_clock = lambda: float(next(ticks))
    target = JournalWeatherFetchTarget(station, (WeatherField.TEMPERATURE_MAX,), ())
    first = JournalWeatherFetchPlan(
        "first", date(2026, 4, 1), datetime(2026, 4, 2, tzinfo=UTC), 0, (target,), False, True
    )
    second = replace(first, journal_id="second", business_date=date(2026, 4, 2))
    pending = replace(first, available_at=datetime(2026, 4, 16, tzinfo=UTC))
    deferred = replace(first, targets=(), comparison_deferred=True)
    changes = connection.total_changes

    results = service.fetch_journal_weather_comparisons((first, second, pending, deferred))

    assert len(fetcher.calls) == 1
    assert results[0] is not None and results[1] is not None
    assert (results[0][0].error is not None) is fail
    assert results[1][0].page == results[0][0].page
    assert results[1][0].error == results[0][0].error
    assert results[2] is None
    assert results[3] is None
    assert connection.total_changes == changes

    service.fetch_journal_weather_comparisons((first,))
    assert len(fetcher.calls) == 2


def test_preview_uses_previous_business_month_and_does_not_register(weather_environment) -> None:
    _connection, repository, fetcher, service = weather_environment

    confirmation = service.preview_weather_station(STATION_URL)

    assert (fetcher.calls[0][1], fetcher.calls[0][2]) == (2026, 3)
    assert confirmation.station_name == "京都"
    assert repository.list_weather_stations() == []


def test_register_station_persists_confirmed_fields_and_rejects_duplicate(
    weather_environment,
) -> None:
    _connection, repository, _fetcher, service = weather_environment

    station = _register(service)

    assert station.display_name == "京都"
    assert station.observed_fields == frozenset(
        {
            WeatherField.WEATHER_DAY,
            WeatherField.PRECIPITATION_TOTAL,
            WeatherField.PRECIPITATION_MAX_1H,
            WeatherField.TEMPERATURE_MAX,
            WeatherField.TEMPERATURE_AVERAGE,
            WeatherField.TEMPERATURE_MIN,
        }
    )
    assert repository.list_weather_stations() == [station]
    with pytest.raises(WorkLogError, match="すでに登録"):
        _register(service)


def test_failed_preview_and_invalid_url_leave_station_table_unchanged(weather_environment) -> None:
    _connection, repository, fetcher, service = weather_environment
    fetcher.fail = True

    with pytest.raises(WorkLogError, match="試験用の通信失敗"):
        service.preview_weather_station(STATION_URL)
    with pytest.raises(WorkLogError, match="HTTPS"):
        service.preview_weather_station(STATION_URL.replace("https:", "http:"))

    assert repository.list_weather_stations() == []


def test_malformed_page_does_not_register_a_station(weather_environment) -> None:
    _connection, repository, fetcher, service = weather_environment
    fetcher.malformed = True
    with pytest.raises(WorkLogError, match="ページ構成異常"):
        service.preview_weather_station(STATION_URL)

    assert repository.list_weather_stations() == []


def test_amedas_registration_never_enables_weather_summary_fields(weather_environment) -> None:
    _connection, repository, fetcher, service = weather_environment
    fetcher.station_kind = JmaStationKind.AMEDAS
    url = STATION_URL.replace("daily_s1.php", "daily_a1.php")

    station = _register(service, url)

    assert WeatherField.WEATHER_DAY not in station.observed_fields
    assert all(
        item.reference.station_kind is JmaStationKind.AMEDAS
        for item in repository.list_weather_stations()
    )


def test_assignments_validate_station_kind_activity_and_client_state(weather_environment) -> None:
    _connection, repository, _fetcher, service = weather_environment
    summary = _register(service)
    amedas_url = STATION_URL.replace("daily_s1.php", "daily_a1.php")
    amedas_confirmation = service.preview_weather_station(amedas_url)
    amedas = service.register_weather_station(amedas_confirmation, "アメダス")

    with pytest.raises(WorkLogError, match="官署"):
        service.save_client_weather_stations(CLIENT_ID, amedas.station_id, None)

    service.save_client_weather_stations(CLIENT_ID, summary.station_id, amedas.station_id)
    assignment = repository.get_client_weather_stations(CLIENT_ID)
    assert assignment.summary_station_id == summary.station_id
    assert assignment.measurement_station_id == amedas.station_id

    service.disable_weather_station(amedas.station_id)
    with pytest.raises(WorkLogError, match="有効な観測地点"):
        service.save_client_weather_stations(CLIENT_ID, summary.station_id, amedas.station_id)
    assert repository.get_weather_station(amedas.station_id).is_active is False

    inactive_service = WorkLogService(
        _Common(active=False),
        repository,
        weather_repository=repository,
    )
    with pytest.raises(WorkLogError, match="閲覧専用"):
        inactive_service.save_client_weather_stations(CLIENT_ID, None, None)


def test_changing_station_assignments_does_not_change_existing_journal_snapshots(
    weather_environment,
) -> None:
    connection, repository, _fetcher, service = weather_environment
    station = _register(service)
    journal_id = "00000000-0000-4000-8000-000000000099"
    connection.execute(
        "INSERT INTO journals "
        "(journal_id, client_id, business_date, revision, content_hash, content_hash_version, "
        "created_at, updated_at, updated_by_staff_id, updated_by_name) "
        "VALUES (?, ?, '2026-03-01', 2, ?, 1, '2026-03-01 00:00:00', "
        "'2026-03-02 00:00:00', 'staff', '担当')",
        (journal_id, CLIENT_ID, "a" * 64),
    )
    connection.execute(
        "INSERT INTO journal_weather_items "
        "(journal_id, item_id, source, value_json, station_id, station_kind, prec_no, block_no, "
        "jma_station_name, observed_date, retrieved_at, comparison_hash) "
        "VALUES (?, 'temperature_max', 'fetched', '{\"status\":\"value\"}', ?, 's1', ?, ?, "
        "'京都', '2026-03-01', '2026-03-02 00:00:00', ?)",
        (
            journal_id,
            station.station_id,
            station.reference.prec_no,
            station.reference.block_no,
            "b" * 64,
        ),
    )
    before_journal = connection.execute(
        "SELECT revision, content_hash, updated_at FROM journals WHERE journal_id = ?",
        (journal_id,),
    ).fetchone()
    before_snapshot = connection.execute(
        "SELECT item_id, value_json, station_id, comparison_hash FROM journal_weather_items "
        "WHERE journal_id = ?",
        (journal_id,),
    ).fetchone()

    service.save_client_weather_stations(CLIENT_ID, None, station.station_id)

    assert (
        connection.execute(
            "SELECT revision, content_hash, updated_at FROM journals WHERE journal_id = ?",
            (journal_id,),
        ).fetchone()
        == before_journal
    )
    assert (
        connection.execute(
            "SELECT item_id, value_json, station_id, comparison_hash FROM journal_weather_items "
            "WHERE journal_id = ?",
            (journal_id,),
        ).fetchone()
        == before_snapshot
    )


def test_unreferenced_station_is_deleted_but_assigned_station_is_soft_disabled(
    weather_environment,
) -> None:
    _connection, repository, _fetcher, service = weather_environment
    assigned = _register(service)
    unassigned_confirmation = service.preview_weather_station(
        STATION_URL.replace("block_no=47759", "block_no=47760")
    )
    unassigned = service.register_weather_station(unassigned_confirmation, "別地点")
    service.save_client_weather_stations(CLIENT_ID, assigned.station_id, None)

    service.disable_weather_station(assigned.station_id)
    service.disable_weather_station(unassigned.station_id)

    assert repository.get_weather_station(assigned.station_id) is not None
    assert repository.get_weather_station(assigned.station_id).is_active is False
    assert repository.get_weather_station(unassigned.station_id) is None


@pytest.mark.parametrize("value", ["6:00", "24:00", "06:60", ""])
def test_available_time_rejects_invalid_values(weather_environment, value: str) -> None:
    _connection, _repository, _fetcher, service = weather_environment

    with pytest.raises(WorkLogError, match="00:00〜23:59"):
        service.set_weather_available_time(value)


def test_available_time_is_stored_and_computed_for_next_local_day(weather_environment) -> None:
    _connection, _repository, _fetcher, service = weather_environment
    service.set_weather_available_time("06:30")

    assert service.get_weather_available_time() == "06:30"
    assert service.weather_available_at(datetime(2026, 4, 15).date()) == datetime(
        2026, 4, 15, 21, 30, tzinfo=UTC
    )


def test_invalid_persisted_available_time_is_rejected(weather_environment, monkeypatch) -> None:
    _connection, repository, _fetcher, service = weather_environment
    monkeypatch.setattr(repository, "get_weather_available_time", lambda: "6:30")

    with pytest.raises(WorkLogError, match="取得可能時刻設定が不正"):
        service.get_weather_available_time()


def test_weather_available_at_rejects_invalid_business_timezone(weather_environment) -> None:
    _connection, repository, _fetcher, _service = weather_environment
    service = WorkLogService(
        _Common(timezone="Invalid/Timezone"),
        repository,
        weather_repository=repository,
    )

    with pytest.raises(WorkLogError, match="業務タイムゾーンが不正"):
        service.weather_available_at(datetime(2026, 4, 15).date())


def test_weather_queries_reject_unknown_journal(weather_environment) -> None:
    _connection, _repository, _fetcher, service = weather_environment

    with pytest.raises(WorkLogError, match="日誌が見つかりません"):
        service.get_journal_weather_items("missing")
    with pytest.raises(WorkLogError, match="日誌が見つかりません"):
        service.get_journal_weather_hidden_items("missing")
    with pytest.raises(WorkLogError, match="日誌が見つかりません"):
        service.get_journal_weather_fetch_attempts("missing")


def test_available_time_uses_gap_and_fold_policy(weather_environment) -> None:
    _connection, repository, _fetcher, service = weather_environment
    new_york_service = WorkLogService(
        _Common(timezone="America/New_York"),
        repository,
        weather_repository=repository,
    )
    new_york_service.set_weather_available_time("02:30")

    assert new_york_service.weather_available_at(datetime(2026, 3, 7).date()) == datetime(
        2026, 3, 8, 7, tzinfo=UTC
    )
    new_york_service.set_weather_available_time("01:30")
    assert new_york_service.weather_available_at(datetime(2026, 10, 31).date()) == datetime(
        2026, 11, 1, 6, 30, tzinfo=UTC
    )


def test_station_display_name_and_observation_update_require_matching_confirmed_station(
    weather_environment,
) -> None:
    _connection, repository, fetcher, service = weather_environment
    station = _register(service)

    service.update_weather_station_name(station.station_id, "京都市")
    confirmation = service.reconfirm_weather_station(station.station_id)
    service.update_weather_station_observations(station.station_id, confirmation)
    updated = repository.get_weather_station(station.station_id)

    assert updated.display_name == "京都市"
    assert updated.jma_station_name == "京都"
    assert fetcher.calls[-1][3] == "京都"


def test_invalid_station_names_and_invalid_exclusion_request_are_rejected(
    weather_environment,
) -> None:
    _connection, repository, _fetcher, service = weather_environment
    confirmation = service.preview_weather_station(STATION_URL)

    with pytest.raises(WorkLogError, match="1〜100"):
        service.register_weather_station(confirmation, "  ")
    with pytest.raises(WorkLogError, match="確認内容が不正"):
        service.register_weather_station(
            confirmation, "京都", frozenset({WeatherField.TEMPERATURE_MAX})
        )
    assert repository.list_weather_stations() == []
