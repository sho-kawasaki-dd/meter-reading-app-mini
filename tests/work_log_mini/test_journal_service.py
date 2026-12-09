from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from threading import Event
from zoneinfo import ZoneInfo

import pytest
from PIL import Image
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QMessageBox

from building_manager_mini.core.settings_contracts import Client, Staff
from building_manager_mini.db.migrations import open_database as open_common_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from work_log_mini.core.content_hash import calculate_content_hash, calculate_meter_comparison_hash
from work_log_mini.core.contracts import (
    ClientRecord,
    IncidentInput,
    IncidentPhotoInput,
    IncidentPhotoRecord,
    IncidentStaffRecord,
    JournalFieldInput,
    JournalSearchQuery,
    ProcessedPhoto,
    StaffRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import IncidentConfirmationRequired, WeatherFetchError, WorkLogError
from work_log_mini.core.jma_daily_parser import (
    JmaDailyPage,
    JmaDailyRecord,
    WeatherField,
    normalize_weather_value,
)
from work_log_mini.core.jma_station_url import JmaStationKind, JmaStationReference
from work_log_mini.core.service import WorkLogService
from work_log_mini.core.weather_contracts import (
    JournalWeatherComparisonState,
    JournalWeatherItemReviewInput,
    WeatherStationRecord,
)
from work_log_mini.db.connection import connect
from work_log_mini.db.integrity import (
    _journal_content,
    validate_against_common,
    validate_database,
)
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository
from work_log_mini.ui.journal_editor_dialog import JournalEditorDialog

CLIENT_ID = "00000000-0000-4000-8000-000000000001"
INACTIVE_CLIENT_ID = "00000000-0000-4000-8000-000000000003"
STAFF_ID = "00000000-0000-4000-8000-000000000002"
SECOND_STAFF_ID = "00000000-0000-4000-8000-000000000004"
WEATHER_STATION_ID = "00000000-0000-4000-8000-000000000005"


class CommonSettings:
    def __init__(self, timezone: str = "Asia/Tokyo") -> None:
        self.timezone = timezone
        self.clients = [
            ClientRecord(CLIENT_ID, "建物", 0, True),
            ClientRecord(INACTIVE_CLIENT_ID, "旧建物", 1, False),
        ]
        self.staff = [StaffRecord(STAFF_ID, "担当", True)]

    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        return [client for client in self.clients if include_inactive or client.is_active]

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        return [staff for staff in self.staff if include_inactive or staff.is_active]

    def get_timezone(self) -> str:
        return self.timezone


class RecordingRepository(SQLiteJournalRepository):
    def __init__(self, connection: sqlite3.Connection) -> None:
        super().__init__(connection)
        self.incident_periods: list[tuple[str, str]] = []

    def list_content_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[dict[str, object]]:
        self.incident_periods.append((start_utc, end_utc))
        return super().list_content_incidents(client_id, start_utc, end_utc)


def _create_service(
    path: Path,
    common: CommonSettings | None = None,
    repository_type: type[SQLiteJournalRepository] = SQLiteJournalRepository,
) -> tuple[WorkLogService, sqlite3.Connection, CommonSettings]:
    create_database(path)
    connection = connect(path)
    common_settings = common or CommonSettings()
    service = WorkLogService(common_settings, repository_type(connection))
    return service, connection, common_settings


def test_photo_count_setting_validates_and_persists(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        assert service.get_max_photo_count() == 10
        service.set_max_photo_count(50)
        assert service.get_max_photo_count() == 50
        for invalid in (0, 51, True):
            with pytest.raises(WorkLogError, match="1〜50"):
                service.set_max_photo_count(invalid)
        assert service.get_max_photo_count() == 50
    finally:
        connection.close()


def test_weather_fetch_stages_and_saves_without_overwriting_manual_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)
        now = datetime(2026, 4, 1, 20, tzinfo=UTC)
        calls: list[JmaStationReference] = []

        class Fetcher:
            def fetch_daily_page(self, station, year, month, **_kwargs):
                calls.append(station)
                values = {
                    field: normalize_weather_value(
                        "晴"
                        if field in {WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT}
                        else "20",
                        field,
                    )
                    for field in WeatherField
                }
                return JmaDailyPage(
                    "京都",
                    station.station_kind,
                    year,
                    month,
                    frozenset(WeatherField),
                    frozenset(),
                    (JmaDailyRecord(1, values),),
                )

        common = CommonSettings()
        service = WorkLogService(
            common,
            repository,
            weather_repository=repository,
            weather_fetcher=Fetcher(),
            clock=lambda: now,
        )
        reference = JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772")
        station = WeatherStationRecord(
            WEATHER_STATION_ID,
            reference,
            "京都",
            "京都",
            frozenset(WeatherField),
            "2026-04-01 00:00:00",
            True,
        )
        repository.insert_weather_station(station)
        service.save_client_weather_stations(CLIENT_ID, WEATHER_STATION_ID, WEATHER_STATION_ID)
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        with pytest.raises(WorkLogError, match="取得可能時刻前"):
            service.prepare_journal_weather_fetch(journal.journal_id)
        assert calls == []
        now = datetime(2026, 4, 1, 21, tzinfo=UTC)
        common.clients[0] = ClientRecord(CLIENT_ID, "建物", 0, False)
        with pytest.raises(WorkLogError, match="閲覧専用"):
            service.prepare_journal_weather_fetch(journal.journal_id)
        common.clients[0] = ClientRecord(CLIENT_ID, "建物", 0, True)
        journal = service.save_journal(
            journal.journal_id,
            [],
            STAFF_ID,
            weather_inputs={WeatherField.WEATHER_DAY: "雨"},
        )
        connection.execute(
            "INSERT INTO journal_weather_item_reviews VALUES (?, 'weather_day', 1, 'kept', "
            "'changed', ?, ?, ?, '担当', '2026-04-02 00:00:00')",
            (journal.journal_id, "a" * 64, "b" * 64, STAFF_ID),
        )
        plan = service.prepare_journal_weather_fetch(journal.journal_id)
        assert len(plan.targets) == 1
        assert WeatherField.WEATHER_DAY not in plan.targets[0].fields
        service.set_weather_available_time("23:00")
        with pytest.raises(WorkLogError, match="取得可能時刻前"):
            service.prepare_journal_weather_fetch(journal.journal_id)
        with pytest.raises(WorkLogError, match="取得可能時刻が変更"):
            service.fetch_journal_weather(plan)
        assert calls == []
        service.set_weather_available_time("06:00")
        plan = service.prepare_journal_weather_fetch(journal.journal_id)
        staged = service.stage_journal_weather(plan, service.fetch_journal_weather(plan))
        assert len(calls) == 1 and len(staged) == len(WeatherField) - 1
        assert len(service.get_journal_weather_items(journal.journal_id)) == 1

        def deny_commit(action: int, arg1: str | None, *_args: object) -> int:
            if action == sqlite3.SQLITE_TRANSACTION and arg1 == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(deny_commit)
        with pytest.raises(sqlite3.DatabaseError):
            service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)
        connection.set_authorizer(None)
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal
        assert len(service.get_journal_weather_items(journal.journal_id)) == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM journal_weather_item_reviews"
        ).fetchone() == (1,)
        with monkeypatch.context() as patch:

            def fail_after_snapshot(*_args: object, **_kwargs: object) -> None:
                raise WorkLogError("写し保存後の失敗")

            patch.setattr(repository, "clear_weather_fetch_attempt", fail_after_snapshot)
            with pytest.raises(WorkLogError, match="写し保存後の失敗"):
                service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal
        assert len(service.get_journal_weather_items(journal.journal_id)) == 1
        with monkeypatch.context() as patch:
            original_update = repository.update_journal

            def fail_update(**kwargs) -> None:
                original_update(**kwargs)
                raise WorkLogError("版上げ失敗")

            patch.setattr(repository, "update_journal", fail_update)
            with pytest.raises(WorkLogError, match="版上げ失敗"):
                service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal
        assert len(service.get_journal_weather_items(journal.journal_id)) == 1
        assert connection.execute("SELECT COUNT(*) FROM journal_revisions").fetchone() == (2,)
        saved = service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)
        assert saved.revision == journal.revision + 1
        items = {
            item.item_id: item for item in service.get_journal_weather_items(journal.journal_id)
        }
        assert items[WeatherField.WEATHER_DAY].source == "manual"
        assert items[WeatherField.TEMPERATURE_MAX].source == "fetched"
        assert json.loads(items[WeatherField.TEMPERATURE_MAX].value_json)["value"] == "20"
        for field in (
            WeatherField.PRECIPITATION_TOTAL,
            WeatherField.PRECIPITATION_MAX_1H,
            WeatherField.TEMPERATURE_AVERAGE,
        ):
            assert items[field].source == "fetched"
            assert json.loads(items[field].value_json)["value"] == "20"
        validate_database(path)

        replacement = service.prepare_journal_weather_fetch(
            journal.journal_id, (WeatherField.WEATHER_DAY,)
        )
        staged = service.stage_journal_weather(
            replacement, service.fetch_journal_weather(replacement)
        )
        replaced = service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)
        assert replaced.revision == saved.revision + 1
        assert {
            item.item_id: item.source
            for item in service.get_journal_weather_items(journal.journal_id)
        }[WeatherField.WEATHER_DAY] == "fetched"
        assert connection.execute(
            "SELECT COUNT(*) FROM journal_weather_item_reviews"
        ).fetchone() == (1,)
        with pytest.raises(WorkLogError, match="保存前の状態"):
            service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)
        now = datetime(2026, 4, 1, 21, 1, tzinfo=UTC)
        plan = service.prepare_journal_weather_fetch(
            journal.journal_id, (WeatherField.WEATHER_DAY,)
        )
        same = service.stage_journal_weather(plan, service.fetch_journal_weather(plan))
        unchanged = service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=same)
        assert unchanged.revision == replaced.revision
        assert unchanged.updated_at == replaced.updated_at
        assert connection.execute(
            "SELECT retrieved_at FROM journal_weather_items WHERE journal_id = ? AND item_id = ?",
            (journal.journal_id, WeatherField.WEATHER_DAY.value),
        ).fetchone() == ("2026-04-01 21:01:00",)
        service.save_journal(
            journal.journal_id,
            [],
            STAFF_ID,
            weather_inputs={WeatherField.WEATHER_DAY: "雨"},
        )
        plan = service.prepare_journal_weather_fetch(
            journal.journal_id, (WeatherField.WEATHER_DAY,)
        )
        staged = service.stage_journal_weather(plan, service.fetch_journal_weather(plan))
        service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)
        assert connection.execute(
            "SELECT COUNT(*) FROM journal_weather_item_reviews"
        ).fetchone() == (1,)
        validate_database(path)


def test_weather_fetch_failure_is_recorded_without_revision(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)

        class Fetcher:
            mode = "failed"

            def fetch_daily_page(self, *_args, **_kwargs):
                if self.mode == "failed":
                    raise WeatherFetchError("通信失敗")
                records = (
                    ()
                    if self.mode == "pending"
                    else (
                        JmaDailyRecord(
                            1,
                            {
                                field: normalize_weather_value(
                                    "晴"
                                    if field
                                    in {WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT}
                                    else "20",
                                    field,
                                )
                                for field in WeatherField
                            },
                        ),
                    )
                )
                return JmaDailyPage(
                    "京都",
                    JmaStationKind.OBSERVATORY,
                    2026,
                    4,
                    frozenset(WeatherField),
                    frozenset(),
                    records,
                )

        fetcher = Fetcher()
        service = WorkLogService(
            CommonSettings(),
            repository,
            weather_repository=repository,
            weather_fetcher=fetcher,
            clock=lambda: datetime(2026, 4, 2, 1, tzinfo=UTC),
        )
        station = WeatherStationRecord(
            WEATHER_STATION_ID,
            JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
            "京都",
            "京都",
            frozenset(WeatherField),
            "2026-04-01 00:00:00",
            True,
        )
        repository.insert_weather_station(station)
        service.save_client_weather_stations(CLIENT_ID, WEATHER_STATION_ID, None)
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        plan = service.prepare_journal_weather_fetch(journal.journal_id)
        results = service.fetch_journal_weather(plan)
        assert results[0].error == "通信失敗"
        assert service.stage_journal_weather(plan, results) == ()
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal
        assert service.get_journal_weather_fetch_attempts(journal.journal_id)[0].result == "failed"
        fetcher.mode = "pending"
        assert service.stage_journal_weather(plan, service.fetch_journal_weather(plan)) == ()
        assert (
            service.get_journal_weather_fetch_attempts(journal.journal_id)[0].result
            == "pending_unpublished"
        )
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal
        fetcher.mode = "success"
        staged = service.stage_journal_weather(plan, service.fetch_journal_weather(plan))
        assert service.get_journal_weather_fetch_attempts(journal.journal_id)
        service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)
        assert service.get_journal_weather_fetch_attempts(journal.journal_id) == []
        validate_database(path)


def test_weather_hidden_items_are_snapshotted_and_excluded_from_journal_use(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)

        class Fetcher:
            def fetch_daily_page(self, station, year, month, **_kwargs):
                values = {
                    field: normalize_weather_value(
                        "晴"
                        if field in {WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT}
                        else "20",
                        field,
                    )
                    for field in WeatherField
                }
                return JmaDailyPage(
                    "京都",
                    station.station_kind,
                    year,
                    month,
                    frozenset(WeatherField),
                    frozenset(),
                    (JmaDailyRecord(1, values),),
                )

        service = WorkLogService(
            CommonSettings(),
            repository,
            weather_repository=repository,
            weather_fetcher=Fetcher(),
            clock=lambda: datetime(2026, 4, 2, 1, tzinfo=UTC),
        )
        repository.insert_weather_station(
            WeatherStationRecord(
                WEATHER_STATION_ID,
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
                "京都",
                "京都",
                frozenset(WeatherField),
                "2026-04-01 00:00:00",
                True,
            )
        )
        service.save_client_weather_stations(CLIENT_ID, WEATHER_STATION_ID, WEATHER_STATION_ID)
        hidden = frozenset({WeatherField.WEATHER_NIGHT, WeatherField.HUMIDITY_MINIMUM})

        assert service.get_client_weather_hidden_items(CLIENT_ID) == frozenset()
        with pytest.raises(WorkLogError, match="閲覧専用|無効"):
            service.save_client_weather_hidden_items(INACTIVE_CLIENT_ID, hidden)
        assert service.get_client_weather_hidden_items(INACTIVE_CLIENT_ID) == frozenset()
        with pytest.raises(WorkLogError, match="表示設定の項目が不正"):
            service.save_client_weather_hidden_items(
                CLIENT_ID,
                frozenset({"weather_night"}),  # type: ignore[arg-type]
            )
        service.save_client_weather_hidden_items(CLIENT_ID, hidden)
        assert service.get_client_weather_hidden_items(CLIENT_ID) == hidden

        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        service.save_client_weather_hidden_items(CLIENT_ID, frozenset())
        later = service.create_journal(CLIENT_ID, date(2026, 3, 31), STAFF_ID)
        assert service.get_journal_weather_hidden_items(journal.journal_id) == hidden
        assert service.get_journal_weather_hidden_items(later.journal_id) == frozenset()
        with pytest.raises(WorkLogError, match="日誌が見つかりません"):
            service.get_journal_weather_hidden_items("missing")

        plan = service.prepare_journal_weather_fetch(journal.journal_id)
        planned = {field for target in plan.targets for field in target.fields}
        assert planned == set(WeatherField) - hidden
        with pytest.raises(WorkLogError, match="表示しない天気の項目は取得できません"):
            service.prepare_journal_weather_fetch(journal.journal_id, (WeatherField.WEATHER_NIGHT,))
        staged = service.stage_journal_weather(plan, service.fetch_journal_weather(plan))
        assert {item.item_id for item in staged} == set(WeatherField) - hidden
        hidden_staged = replace(
            next(item for item in staged if item.item_id is WeatherField.WEATHER_DAY),
            item_id=WeatherField.WEATHER_NIGHT,
        )
        with pytest.raises(WorkLogError, match="取得結果または保存前の状態が不正"):
            service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=(hidden_staged,))
        journal = service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)
        with pytest.raises(WorkLogError, match="表示しない天気の項目は入力できません"):
            service.save_journal(
                journal.journal_id,
                [],
                STAFF_ID,
                weather_inputs={WeatherField.HUMIDITY_MINIMUM: "30"},
            )
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal

        # 表示設定前に保存された値は削除せず、比較・検索の対象から外す。
        connection.execute(
            "INSERT INTO journal_weather_items "
            "(journal_id, item_id, source, value_json, station_id, station_kind, prec_no, "
            "block_no, jma_station_name, observed_date, retrieved_at, comparison_hash) "
            "SELECT journal_id, 'weather_night', source, "
            '\'{"quality":null,"raw":"雷","status":"value","value":"雷"}\', '
            "station_id, station_kind, prec_no, block_no, jma_station_name, observed_date, "
            "retrieved_at, comparison_hash FROM journal_weather_items "
            "WHERE journal_id = ? AND item_id = 'weather_day'",
            (journal.journal_id,),
        )
        comparison_plan = service.prepare_journal_weather_comparison(journal.journal_id)
        compared = {field for target in comparison_plan.targets for field in target.fields}
        assert WeatherField.WEATHER_NIGHT not in compared
        assert WeatherField.WEATHER_DAY in compared
        assert not service.search_journals(JournalSearchQuery(CLIENT_ID, None, None, "雷"))
        assert service.search_journals(JournalSearchQuery(CLIENT_ID, None, None, "晴"))


def test_weather_recomparison_reviews_and_update_preserve_history(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)
        now = datetime(2026, 4, 2, 1, tzinfo=UTC)
        raw_value = ["20"]
        jma_name = ["京都"]

        class Fetcher:
            fail = False

            def fetch_daily_page(self, station, year, month, **_kwargs):
                if self.fail:
                    raise WeatherFetchError("通信失敗")
                field = WeatherField.TEMPERATURE_MAX
                return JmaDailyPage(
                    jma_name[0],
                    station.station_kind,
                    year,
                    month,
                    frozenset({field}),
                    frozenset(),
                    (JmaDailyRecord(1, {field: normalize_weather_value(raw_value[0], field)}),),
                )

        fetcher = Fetcher()
        service = WorkLogService(
            CommonSettings(),
            repository,
            weather_repository=repository,
            weather_fetcher=fetcher,
            clock=lambda: now,
        )
        repository.insert_weather_station(
            WeatherStationRecord(
                WEATHER_STATION_ID,
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
                "京都",
                "京都",
                frozenset({WeatherField.TEMPERATURE_MAX}),
                "2026-04-01 00:00:00",
                True,
            )
        )
        service.save_client_weather_stations(CLIENT_ID, None, WEATHER_STATION_ID)
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        initial_plan = service.prepare_journal_weather_fetch(journal.journal_id)
        initial = service.stage_journal_weather(
            initial_plan, service.fetch_journal_weather(initial_plan)
        )
        journal = service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=initial)
        snapshot = next(
            item
            for item in service.get_journal_weather_items(journal.journal_id)
            if item.item_id is WeatherField.TEMPERATURE_MAX
        )
        assert snapshot.comparison_hash is not None

        now = datetime(2026, 4, 1, 1, tzinfo=UTC)
        deferred = service.prepare_journal_weather_comparison(journal.journal_id)
        assert deferred.comparison_deferred
        assert service.fetch_journal_weather_comparisons((deferred,)) == (None,)
        now = datetime(2026, 4, 2, 1, tzinfo=UTC)
        assert service.fetch_journal_weather_comparisons((deferred,)) == (None,)
        with pytest.raises(WorkLogError, match="比較結果が要求と一致"):
            service.complete_journal_weather_comparison(deferred, ())

        jma_name[0] = "京都の新しい地点名"
        same_plan = service.prepare_journal_weather_comparison(journal.journal_id)
        same = next(
            item
            for item in service.complete_journal_weather_comparison(
                same_plan, service.fetch_journal_weather(same_plan, force_refresh=True)
            )
            if item.item.item_id is WeatherField.TEMPERATURE_MAX
        )
        assert same.state is JournalWeatherComparisonState.MATCH

        raw_value[0] = "21"
        compare_plan = service.prepare_journal_weather_comparison(journal.journal_id)
        fetched = service.fetch_journal_weather(compare_plan, force_refresh=True)
        comparison = next(
            item
            for item in service.complete_journal_weather_comparison(compare_plan, fetched)
            if item.item.item_id is WeatherField.TEMPERATURE_MAX
        )
        assert comparison.state is JournalWeatherComparisonState.CHANGED
        assert comparison.latest_comparison_hash != snapshot.comparison_hash
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal
        assert service.get_journal_weather_fetch_attempts(journal.journal_id) == []
        assert connection.execute(
            "SELECT COUNT(*) FROM journal_weather_item_reviews WHERE journal_id = ?",
            (journal.journal_id,),
        ).fetchone() == (0,)

        service.keep_journal_weather_item(journal.journal_id, comparison, STAFF_ID)
        same_plan = service.prepare_journal_weather_comparison(journal.journal_id)
        same = next(
            item
            for item in service.complete_journal_weather_comparison(
                same_plan, service.fetch_journal_weather(same_plan, force_refresh=False)
            )
            if item.item.item_id is WeatherField.TEMPERATURE_MAX
        )
        assert same.state is JournalWeatherComparisonState.CHANGED
        assert same.confirmed is True

        journal = service.save_journal(
            journal.journal_id,
            [],
            STAFF_ID,
            weather_inputs={WeatherField.TEMPERATURE_MAX: "19"},
        )
        jma_name[0] = "京都"
        replacement_plan = service.prepare_journal_weather_fetch(
            journal.journal_id, (WeatherField.TEMPERATURE_MAX,)
        )
        replacement = service.stage_journal_weather(
            replacement_plan,
            service.fetch_journal_weather(replacement_plan, force_refresh=True),
        )
        assert replacement and replacement[0].allow_replacement
        journal = service.save_journal(
            journal.journal_id, [], STAFF_ID, fetched_weather=replacement
        )
        assert any(
            item.item_id is WeatherField.TEMPERATURE_MAX and item.source == "fetched"
            for item in service.get_journal_weather_items(journal.journal_id)
        )
        reloaded_plan = service.prepare_journal_weather_comparison(journal.journal_id)
        assert reloaded_plan.targets
        reloaded = next(
            item
            for item in service.complete_journal_weather_comparison(
                reloaded_plan, service.fetch_journal_weather(reloaded_plan, force_refresh=False)
            )
            if item.item.item_id is WeatherField.TEMPERATURE_MAX
        )
        assert reloaded.state is JournalWeatherComparisonState.MATCH
        assert reloaded.confirmed is False

        raw_value[0] = "22"
        newer_plan = service.prepare_journal_weather_comparison(journal.journal_id)
        newer = next(
            item
            for item in service.complete_journal_weather_comparison(
                newer_plan, service.fetch_journal_weather(newer_plan, force_refresh=True)
            )
            if item.item.item_id is WeatherField.TEMPERATURE_MAX
        )
        assert newer.state is JournalWeatherComparisonState.CHANGED
        assert newer.confirmed is False
        assert newer.latest_item is not None
        assert newer.latest_comparison_hash is not None
        assert newer.item.comparison_hash is not None
        updated = service.save_journal(
            journal.journal_id,
            [],
            STAFF_ID,
            fetched_weather=(newer.latest_item,),
            weather_reviews=(
                JournalWeatherItemReviewInput(
                    newer.item.item_id,
                    "updated",
                    JournalWeatherComparisonState.CHANGED.value,
                    newer.item.comparison_hash,
                    newer.latest_comparison_hash,
                ),
            ),
        )
        assert updated.revision == journal.revision + 1
        updated_item = next(
            item
            for item in service.get_journal_weather_items(journal.journal_id)
            if item.item_id is WeatherField.TEMPERATURE_MAX
        )
        assert json.loads(updated_item.value_json)["value"] == "22"
        reviews = connection.execute(
            "SELECT review_number, selection FROM journal_weather_item_reviews "
            "WHERE journal_id = ? ORDER BY review_number",
            (journal.journal_id,),
        ).fetchall()
        assert reviews == [(1, "kept"), (2, "updated")]

        final_plan = service.prepare_journal_weather_comparison(journal.journal_id)
        final = next(
            item
            for item in service.complete_journal_weather_comparison(
                final_plan, service.fetch_journal_weather(final_plan, force_refresh=False)
            )
            if item.item.item_id is WeatherField.TEMPERATURE_MAX
        )
        assert final.state is JournalWeatherComparisonState.MATCH
        assert final.confirmed is False

        fetcher.fail = True
        failed_plan = service.prepare_journal_weather_comparison(journal.journal_id)
        failed = next(
            item
            for item in service.complete_journal_weather_comparison(
                failed_plan, service.fetch_journal_weather(failed_plan, force_refresh=True)
            )
            if item.item.item_id is WeatherField.TEMPERATURE_MAX
        )
        assert failed.state is JournalWeatherComparisonState.RETRIEVAL_FAILED
        assert service.get_journal_weather_fetch_attempts(journal.journal_id) == []
        validate_database(path)


def test_weather_editor_comparison_attention_and_update_action(tmp_path: Path, qtbot) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)
        raw_value = ["20"]

        class Fetcher:
            def fetch_daily_page(self, station, year, month, **_kwargs):
                field = WeatherField.TEMPERATURE_MAX
                return JmaDailyPage(
                    "京都",
                    station.station_kind,
                    year,
                    month,
                    frozenset({field}),
                    frozenset(),
                    (JmaDailyRecord(1, {field: normalize_weather_value(raw_value[0], field)}),),
                )

        service = WorkLogService(
            CommonSettings(),
            repository,
            weather_repository=repository,
            weather_fetcher=Fetcher(),
            clock=lambda: datetime(2026, 4, 2, 1, tzinfo=UTC),
        )
        repository.insert_weather_station(
            WeatherStationRecord(
                WEATHER_STATION_ID,
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
                "京都",
                "京都",
                frozenset({WeatherField.TEMPERATURE_MAX}),
                "2026-04-01 00:00:00",
                True,
            )
        )
        service.save_client_weather_stations(CLIENT_ID, None, WEATHER_STATION_ID)
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        plan = service.prepare_journal_weather_fetch(journal.journal_id)
        staged = service.stage_journal_weather(plan, service.fetch_journal_weather(plan))
        journal = service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)

        dialog = JournalEditorDialog(
            service,
            journal,
            client_name="建物",
            client_is_active=True,
            staff=service.list_staff(),
            selected_staff_id=STAFF_ID,
        )
        qtbot.addWidget(dialog)
        dialog.show()
        field = WeatherField.TEMPERATURE_MAX
        qtbot.waitUntil(lambda: field in dialog._weather_comparisons)
        assert dialog._weather_comparisons[field].state is JournalWeatherComparisonState.MATCH

        raw_value[0] = "21"
        dialog.weather_recompare_button.click()
        qtbot.waitUntil(
            lambda: (
                field in dialog._weather_comparisons
                and dialog._weather_comparisons[field].state
                is JournalWeatherComparisonState.CHANGED
            )
        )
        assert dialog.weather_attention_label.isVisible()
        assert " !" in dialog.tabs.tabText(dialog._weather_tab_index)
        dialog.tabs.setCurrentIndex(dialog._weather_tab_index)
        assert dialog.weather_update_buttons[field].isVisible()
        dialog.weather_update_buttons[field].click()
        assert dialog.has_unsaved_changes()
        assert dialog.save_changes()
        saved = service.get_journal(CLIENT_ID, journal.business_date)
        assert saved is not None
        assert saved.revision == journal.revision + 1
        assert connection.execute(
            "SELECT selection, comparison_state FROM journal_weather_item_reviews "
            "WHERE journal_id = ? ORDER BY review_number DESC LIMIT 1",
            (journal.journal_id,),
        ).fetchone() == ("updated", "changed")
        dialog.close()


def test_weather_manual_item_shows_latest_reference_and_replacement_is_pending(
    tmp_path: Path, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)

        class Fetcher:
            def fetch_daily_page(self, station, year, month, **_kwargs):
                field = WeatherField.TEMPERATURE_MAX
                return JmaDailyPage(
                    "京都",
                    station.station_kind,
                    year,
                    month,
                    frozenset({field}),
                    frozenset(),
                    (JmaDailyRecord(1, {field: normalize_weather_value("20", field)}),),
                )

        service = WorkLogService(
            CommonSettings(),
            repository,
            weather_repository=repository,
            weather_fetcher=Fetcher(),
            clock=lambda: datetime(2026, 4, 2, 1, tzinfo=UTC),
        )
        repository.insert_weather_station(
            WeatherStationRecord(
                WEATHER_STATION_ID,
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
                "京都",
                "京都",
                frozenset({WeatherField.TEMPERATURE_MAX}),
                "2026-04-01 00:00:00",
                True,
            )
        )
        service.save_client_weather_stations(CLIENT_ID, None, WEATHER_STATION_ID)
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        journal = service.save_journal(
            journal.journal_id,
            [],
            STAFF_ID,
            weather_inputs={WeatherField.TEMPERATURE_MAX: "18"},
        )
        dialog = JournalEditorDialog(
            service,
            journal,
            client_name="建物",
            client_is_active=True,
            staff=service.list_staff(),
            selected_staff_id=STAFF_ID,
        )
        errors: list[tuple[object, ...]] = []
        monkeypatch.setattr(QMessageBox, "critical", lambda *args, **_kwargs: errors.append(args))
        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.Discard,
        )

        qtbot.addWidget(dialog)
        dialog.show()
        field = WeatherField.TEMPERATURE_MAX
        qtbot.waitUntil(lambda: field in dialog._weather_references)
        assert field not in dialog._weather_inputs
        assert "気象庁の最新値" in dialog.weather_status_labels[field].text()
        assert dialog.weather_edits[field].text() == "18"
        assert dialog.weather_replace_buttons[field].isEnabled()

        dialog.weather_replace_buttons[field].click()
        qtbot.waitUntil(lambda: field in dialog._weather_staged)
        assert dialog.has_unsaved_changes()
        assert dialog.weather_edits[field].text() == "18"
        assert dialog.save_changes()
        item = next(
            item
            for item in service.get_journal_weather_items(journal.journal_id)
            if item.item_id is field
        )
        assert item.source == "fetched"
        assert json.loads(item.value_json)["value"] == "20"
        assert not errors
        dialog.close()


def test_weather_page_cache_ttl_force_refresh_and_shared_station(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)
        monotonic_now = [0.0]
        calls = 0

        class Fetcher:
            fail = True

            def fetch_daily_page(self, station, year, month, **_kwargs):
                nonlocal calls
                calls += 1
                if self.fail:
                    raise WeatherFetchError("通信失敗")
                field = WeatherField.TEMPERATURE_MAX
                return JmaDailyPage(
                    "京都",
                    station.station_kind,
                    year,
                    month,
                    frozenset({field}),
                    frozenset(),
                    (
                        JmaDailyRecord(
                            1,
                            {field: normalize_weather_value("20", field)},
                        ),
                    ),
                )

        fetcher = Fetcher()
        common = CommonSettings()
        common.clients.append(ClientRecord("second-client", "別建物", 2, True))
        service = WorkLogService(
            common,
            repository,
            weather_repository=repository,
            weather_fetcher=fetcher,
            clock=lambda: datetime(2026, 4, 2, 1, tzinfo=UTC),
            weather_monotonic_clock=lambda: monotonic_now[0],
        )
        repository.insert_weather_station(
            WeatherStationRecord(
                WEATHER_STATION_ID,
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
                "京都",
                "京都",
                frozenset({WeatherField.TEMPERATURE_MAX}),
                "2026-04-01 00:00:00",
                True,
            )
        )
        service.save_client_weather_stations(CLIENT_ID, None, WEATHER_STATION_ID)
        service.save_client_weather_stations("second-client", None, WEATHER_STATION_ID)
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        plan = service.prepare_journal_weather_fetch(journal.journal_id)
        assert service.fetch_journal_weather(plan, force_refresh=False)[0].error == "通信失敗"
        assert service.fetch_journal_weather(plan, force_refresh=False)[0].error == "通信失敗"
        assert calls == 1
        monotonic_now[0] = 60.0
        assert service.fetch_journal_weather(plan, force_refresh=False)[0].error == "通信失敗"
        assert calls == 2

        fetcher.fail = False
        assert service.fetch_journal_weather(plan, force_refresh=True)[0].page is not None
        assert calls == 3
        second_journal = service.create_journal("second-client", date(2026, 4, 1), STAFF_ID)
        second_plan = service.prepare_journal_weather_fetch(second_journal.journal_id)
        assert service.fetch_journal_weather(second_plan, force_refresh=False)[0].page is not None
        assert calls == 3
        monotonic_now[0] = 660.0
        assert service.fetch_journal_weather(second_plan, force_refresh=False)[0].page is not None
        assert calls == 4
        assert service.fetch_journal_weather(second_plan, force_refresh=True)[0].page is not None
        assert calls == 5


def test_weather_fetch_distinguishes_stations_and_observation_exclusions(
    tmp_path: Path, qtbot
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)
        calls: list[JmaStationReference] = []
        summary_fields = frozenset({WeatherField.WEATHER_DAY})
        measurement_fields = frozenset({WeatherField.TEMPERATURE_MAX, WeatherField.TEMPERATURE_MIN})

        class Fetcher:
            cancel_after_first = False

            def fetch_daily_page(self, station, year, month, **_kwargs):
                calls.append(station)
                if self.cancel_after_first:
                    _kwargs["cancel_event"].set()
                fields = (
                    summary_fields
                    if station.station_kind is JmaStationKind.OBSERVATORY
                    else measurement_fields
                )
                values = {
                    field: normalize_weather_value(
                        "晴"
                        if field in {WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT}
                        else "20",
                        field,
                    )
                    for field in WeatherField
                }
                return JmaDailyPage(
                    "京都" if station.station_kind is JmaStationKind.OBSERVATORY else "京田辺",
                    station.station_kind,
                    year,
                    month,
                    fields,
                    frozenset(),
                    (JmaDailyRecord(1, values),),
                )

        fetcher = Fetcher()
        service = WorkLogService(
            CommonSettings(),
            repository,
            weather_repository=repository,
            weather_fetcher=fetcher,
            clock=lambda: datetime(2026, 4, 2, 1, tzinfo=UTC),
        )
        measurement_id = "00000000-0000-4000-8000-000000000006"
        repository.insert_weather_station(
            WeatherStationRecord(
                WEATHER_STATION_ID,
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
                "京都",
                "京都",
                summary_fields,
                "2026-04-01 00:00:00",
                True,
            )
        )
        repository.insert_weather_station(
            WeatherStationRecord(
                measurement_id,
                JmaStationReference(JmaStationKind.AMEDAS, "61", "1099"),
                "京田辺",
                "京田辺",
                measurement_fields,
                "2026-04-01 00:00:00",
                True,
            )
        )
        service.save_client_weather_stations(CLIENT_ID, WEATHER_STATION_ID, measurement_id)
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        plan = service.prepare_journal_weather_fetch(journal.journal_id)
        fetcher.cancel_after_first = True
        with pytest.raises(WorkLogError, match="取り消しました"):
            service.fetch_journal_weather(plan, cancel_event=Event())
        assert len(calls) == 1
        assert service.get_journal_weather_fetch_attempts(journal.journal_id) == []
        calls.clear()
        fetcher.cancel_after_first = False
        staged = service.stage_journal_weather(plan, service.fetch_journal_weather(plan))
        assert len(calls) == 2
        service.save_journal(journal.journal_id, [], STAFF_ID, fetched_weather=staged)
        items = {
            item.item_id: item for item in service.get_journal_weather_items(journal.journal_id)
        }
        assert json.loads(items[WeatherField.WEATHER_NIGHT].value_json)["status"] == "not_observed"
        assert (
            json.loads(items[WeatherField.HUMIDITY_AVERAGE].value_json)["status"] == "not_observed"
        )
        assert items[WeatherField.TEMPERATURE_MAX].station_id == measurement_id
        validate_database(path)

        service.save_client_weather_stations(CLIENT_ID, WEATHER_STATION_ID, WEATHER_STATION_ID)
        saved = service.get_journal(CLIENT_ID, journal.business_date)
        assert saved is not None
        dialog = JournalEditorDialog(
            service,
            saved,
            client_name="建物",
            client_is_active=True,
            staff=service.list_staff(),
            selected_staff_id=STAFF_ID,
        )
        qtbot.addWidget(dialog)
        status = dialog.weather_status_labels[WeatherField.TEMPERATURE_MAX].text()
        assert "京田辺" in status and "京都" in status
        assert dialog.weather_replace_buttons[WeatherField.TEMPERATURE_MAX].isEnabled()
        assert "観測項目外" in dialog.weather_status_labels[WeatherField.WEATHER_NIGHT].text()
        dialog.close()
        plan = service.prepare_journal_weather_fetch(
            journal.journal_id, (WeatherField.TEMPERATURE_MAX,)
        )
        results = service.fetch_journal_weather(plan)
        service.save_client_weather_stations(CLIENT_ID, WEATHER_STATION_ID, measurement_id)
        with pytest.raises(WorkLogError, match="変更されました"):
            service.stage_journal_weather(plan, results)
        assert {
            item.item_id: item for item in service.get_journal_weather_items(journal.journal_id)
        }[WeatherField.TEMPERATURE_MAX].station_id == measurement_id


def test_weather_editor_auto_fetch_cancel_and_save(tmp_path: Path, qtbot, monkeypatch) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)
        entered = Event()
        release = Event()

        class Fetcher:
            def fetch_daily_page(self, station, year, month, **_kwargs):
                entered.set()
                assert release.wait(5)
                values = {
                    field: normalize_weather_value(
                        "晴"
                        if field in {WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT}
                        else "20)"
                        if field is WeatherField.TEMPERATURE_MAX
                        else "20",
                        field,
                    )
                    for field in WeatherField
                }
                return JmaDailyPage(
                    "京都",
                    station.station_kind,
                    year,
                    month,
                    frozenset(WeatherField),
                    frozenset(),
                    (JmaDailyRecord(1, values),),
                )

        service = WorkLogService(
            CommonSettings(),
            repository,
            weather_repository=repository,
            weather_fetcher=Fetcher(),
            clock=lambda: datetime(2026, 4, 2, 1, tzinfo=UTC),
        )
        repository.insert_weather_station(
            WeatherStationRecord(
                WEATHER_STATION_ID,
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
                "京都",
                "京都",
                frozenset(WeatherField),
                "2026-04-01 00:00:00",
                True,
            )
        )
        service.save_client_weather_stations(CLIENT_ID, WEATHER_STATION_ID, WEATHER_STATION_ID)
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        dialog = JournalEditorDialog(
            service,
            journal,
            client_name="建物",
            client_is_active=True,
            staff=service.list_staff(),
            selected_staff_id=STAFF_ID,
        )
        qtbot.addWidget(dialog)
        try:
            dialog.weather_edits[WeatherField.WEATHER_DAY].setText("雨")
            assert dialog.save_button.isEnabled()
            dialog.show()
            qtbot.waitUntil(entered.is_set)
            assert not dialog.save_button.isEnabled()
            assert not dialog.weather_fetch_button.isEnabled()
            assert dialog.weather_cancel_button.isEnabled()
            assert not dialog.weather_edits[WeatherField.WEATHER_DAY].isEnabled()
            dialog.weather_cancel_button.click()
            release.set()
            assert QThreadPool.globalInstance().waitForDone(5000)
            qtbot.wait(10)
            assert dialog.weather_edits[WeatherField.WEATHER_DAY].text() == "雨"
            dialog.weather_edits[WeatherField.WEATHER_DAY].clear()
            assert not dialog.has_unsaved_changes()
            assert service.get_journal_weather_items(journal.journal_id) == []
            assert service.get_journal_weather_fetch_attempts(journal.journal_id) == []

            dialog.weather_fetch_button.click()
            qtbot.waitUntil(lambda: len(dialog._weather_staged) == len(WeatherField))
            assert dialog.has_unsaved_changes()
            assert service.get_journal_weather_items(journal.journal_id) == []
            assert "未保存" in dialog.weather_status_labels[WeatherField.WEATHER_DAY].text()
            assert "準正常値" in dialog.weather_status_labels[WeatherField.TEMPERATURE_MAX].text()
            assert "20)" in dialog.weather_status_labels[WeatherField.TEMPERATURE_MAX].text()
            monkeypatch.setattr(
                QMessageBox,
                "question",
                lambda *_args, **_kwargs: QMessageBox.StandardButton.Discard,
            )
            dialog.reject()
            assert not dialog.isVisible()
            assert service.get_journal_weather_items(journal.journal_id) == []
            dialog = JournalEditorDialog(
                service,
                journal,
                client_name="建物",
                client_is_active=True,
                staff=service.list_staff(),
                selected_staff_id=STAFF_ID,
            )
            qtbot.addWidget(dialog)
            dialog.show()
            qtbot.waitUntil(lambda: len(dialog._weather_staged) == len(WeatherField))
            dialog.weather_edits[WeatherField.WEATHER_DAY].setText("雨")
            assert WeatherField.WEATHER_DAY not in dialog._weather_staged
            assert dialog.save_changes()
            items = {
                item.item_id: item for item in service.get_journal_weather_items(journal.journal_id)
            }
            assert len(items) == len(WeatherField)
            assert items[WeatherField.WEATHER_DAY].source == "manual"
            assert not dialog.has_unsaved_changes()
            replace_button = dialog.weather_replace_buttons[WeatherField.WEATHER_DAY]
            assert replace_button.text() == "気象庁の値で置換" and replace_button.isEnabled()
            replace_button.click()
            qtbot.waitUntil(lambda: WeatherField.WEATHER_DAY in dialog._weather_staged)
            assert {
                item.item_id: item.source
                for item in service.get_journal_weather_items(journal.journal_id)
            }[WeatherField.WEATHER_DAY] == "manual"
            assert dialog.save_changes()
            assert {
                item.item_id: item.source
                for item in service.get_journal_weather_items(journal.journal_id)
            }[WeatherField.WEATHER_DAY] == "fetched"

            entered.clear()
            release.clear()
            another = service.create_journal(CLIENT_ID, date(2026, 3, 31), STAFF_ID)
            closing_dialog = JournalEditorDialog(
                service,
                another,
                client_name="建物",
                client_is_active=True,
                staff=service.list_staff(),
                selected_staff_id=STAFF_ID,
            )
            qtbot.addWidget(closing_dialog)
            closing_dialog.show()
            qtbot.waitUntil(entered.is_set)
            closing_dialog.close()
            release.set()
            assert QThreadPool.globalInstance().waitForDone(5000)
            qtbot.wait(10)
            assert service.get_journal_weather_items(another.journal_id) == []
            assert service.get_journal_weather_fetch_attempts(another.journal_id) == []
        finally:
            release.set()
            QThreadPool.globalInstance().waitForDone(5000)
            dialog.close()


def test_weather_editor_shows_failed_and_unpublished_attempts(tmp_path: Path, qtbot) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)

        class Fetcher:
            mode = "failed"
            calls = 0

            def fetch_daily_page(self, station, year, month, **_kwargs):
                self.calls += 1
                if self.mode == "failed":
                    raise WeatherFetchError("通信失敗")
                return JmaDailyPage(
                    "京都",
                    station.station_kind,
                    year,
                    month,
                    frozenset(WeatherField),
                    frozenset(),
                    (),
                )

        fetcher = Fetcher()
        service = WorkLogService(
            CommonSettings(),
            repository,
            weather_repository=repository,
            weather_fetcher=fetcher,
            clock=lambda: datetime(2026, 4, 2, 1, tzinfo=UTC),
        )
        repository.insert_weather_station(
            WeatherStationRecord(
                WEATHER_STATION_ID,
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
                "京都",
                "京都",
                frozenset(WeatherField),
                "2026-04-01 00:00:00",
                True,
            )
        )
        service.save_client_weather_stations(CLIENT_ID, WEATHER_STATION_ID, None)
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        dialog = JournalEditorDialog(
            service,
            journal,
            client_name="建物",
            client_is_active=True,
            staff=service.list_staff(),
            selected_staff_id=STAFF_ID,
        )
        qtbot.addWidget(dialog)
        dialog.show()
        qtbot.waitUntil(lambda: fetcher.calls == 1 and dialog._weather_cancel_event is None)
        assert "取得失敗" in dialog.weather_status_labels[WeatherField.WEATHER_DAY].text()
        assert "通信失敗" in dialog.weather_status_labels[WeatherField.WEATHER_DAY].text()
        assert (
            "2026-04-02 01:00:00 UTC"
            in dialog.weather_status_labels[WeatherField.WEATHER_DAY].text()
        )
        assert "時間をおいて再取得" in dialog.weather_status_labels[WeatherField.WEATHER_DAY].text()
        assert (
            "割り当てられていません"
            in dialog.weather_status_labels[WeatherField.TEMPERATURE_MAX].text()
        )
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal

        fetcher.mode = "pending"
        dialog.weather_fetch_button.click()
        qtbot.waitUntil(lambda: fetcher.calls == 2 and dialog._weather_cancel_event is None)
        assert "取得待ち" in dialog.weather_status_labels[WeatherField.WEATHER_DAY].text()
        assert "手入力してください" in dialog.weather_status_labels[WeatherField.WEATHER_DAY].text()
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal
        dialog.close()

        readonly = JournalEditorDialog(
            service,
            journal,
            client_name="建物",
            client_is_active=False,
            staff=service.list_staff(),
            selected_staff_id=STAFF_ID,
        )
        qtbot.addWidget(readonly)
        readonly.show()
        assert "取得待ち" in readonly.weather_status_labels[WeatherField.WEATHER_DAY].text()
        assert not readonly.weather_fetch_button.isEnabled()
        assert not readonly.weather_edits[WeatherField.WEATHER_DAY].isEnabled()
        assert fetcher.calls == 2
        readonly.close()


@pytest.mark.parametrize(
    ("business_date", "available_text"),
    [(date(2026, 4, 1), "04/02 06:00"), (date(2026, 4, 5), "04/06 06:00")],
)
def test_weather_editor_does_not_fetch_before_available_time(
    tmp_path: Path, qtbot, business_date: date, available_text: str
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)

        class Fetcher:
            def fetch_daily_page(self, *_args, **_kwargs):
                raise AssertionError("取得可能時刻前に通信してはいけません。")

        service = WorkLogService(
            CommonSettings(),
            repository,
            weather_repository=repository,
            weather_fetcher=Fetcher(),
            clock=lambda: datetime(2026, 4, 1, 20, tzinfo=UTC),
        )
        repository.insert_weather_station(
            WeatherStationRecord(
                WEATHER_STATION_ID,
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
                "京都",
                "京都",
                frozenset(WeatherField),
                "2026-04-01 00:00:00",
                True,
            )
        )
        service.save_client_weather_stations(CLIENT_ID, WEATHER_STATION_ID, None)
        journal = service.create_journal(CLIENT_ID, business_date, STAFF_ID)
        dialog = JournalEditorDialog(
            service,
            journal,
            client_name="建物",
            client_is_active=True,
            staff=service.list_staff(),
            selected_staff_id=STAFF_ID,
        )
        qtbot.addWidget(dialog)
        dialog.show()
        assert not dialog.weather_fetch_button.isEnabled()
        assert available_text in dialog.weather_status_labels[WeatherField.WEATHER_DAY].text()
        assert dialog._weather_cancel_event is None
        with pytest.raises(WorkLogError, match="取得可能時刻前"):
            service.prepare_journal_weather_fetch(journal.journal_id)
        dialog.close()


def test_weather_editor_enables_fetch_at_available_time_without_losing_input(
    tmp_path: Path, qtbot
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)
        now = datetime(2026, 4, 1, 20, 59, 59, 950_000, tzinfo=UTC)

        class Fetcher:
            def fetch_daily_page(self, *_args, **_kwargs):
                raise AssertionError("取得ボタンを押す前に通信してはいけません。")

        service = WorkLogService(
            CommonSettings(),
            repository,
            weather_repository=repository,
            weather_fetcher=Fetcher(),
            clock=lambda: now,
        )
        repository.insert_weather_station(
            WeatherStationRecord(
                WEATHER_STATION_ID,
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
                "京都",
                "京都",
                frozenset(WeatherField),
                "2026-04-01 00:00:00",
                True,
            )
        )
        service.save_client_weather_stations(CLIENT_ID, WEATHER_STATION_ID, None)
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        dialog = JournalEditorDialog(
            service,
            journal,
            client_name="建物",
            client_is_active=True,
            staff=service.list_staff(),
            selected_staff_id=STAFF_ID,
        )
        qtbot.addWidget(dialog)
        dialog.show()
        assert not dialog.weather_fetch_button.isEnabled()
        dialog.weather_edits[WeatherField.WEATHER_DAY].setText("雨")
        now = datetime(2026, 4, 1, 21, tzinfo=UTC)
        qtbot.waitUntil(dialog.weather_fetch_button.isEnabled)
        assert dialog.weather_edits[WeatherField.WEATHER_DAY].text() == "雨"
        assert dialog.has_unsaved_changes()
        assert dialog.save_changes()
        dialog.close()


def test_manual_weather_save_revision_and_review_history(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        saved = service.save_journal(
            journal.journal_id,
            [],
            STAFF_ID,
            weather_inputs={WeatherField.WEATHER_DAY: "晴", WeatherField.TEMPERATURE_MIN: "-0.0"},
        )
        assert saved.revision == 2
        items = {
            item.item_id: item for item in service.get_journal_weather_items(journal.journal_id)
        }
        assert json.loads(items[WeatherField.TEMPERATURE_MIN].value_json)["value"] == "0.0"
        assert connection.execute(
            "SELECT reason FROM journal_revisions WHERE journal_id = ? AND revision = 2",
            (journal.journal_id,),
        ).fetchone() == ("weather_updated",)
        connection.execute(
            "INSERT INTO journal_weather_item_reviews VALUES (?, 'weather_day', 1, 'kept', "
            "'changed', ?, ?, ?, '担当', '2026-04-02 00:00:00')",
            (journal.journal_id, "a" * 64, "b" * 64, STAFF_ID),
        )
        same = service.save_journal(
            journal.journal_id, [], STAFF_ID, weather_inputs={WeatherField.WEATHER_DAY: "晴"}
        )
        assert same.revision == 2 and same.updated_at == saved.updated_at
        changed = service.save_journal(
            journal.journal_id, [], STAFF_ID, weather_inputs={WeatherField.WEATHER_DAY: "雨"}
        )
        assert changed.revision == 3
        assert connection.execute(
            "SELECT COUNT(*) FROM journal_weather_item_reviews"
        ).fetchone() == (1,)
        cleared = service.save_journal(
            journal.journal_id, [], STAFF_ID, weather_inputs={WeatherField.WEATHER_DAY: None}
        )
        assert cleared.revision == 4
        assert connection.execute(
            "SELECT COUNT(*) FROM journal_weather_item_reviews"
        ).fetchone() == (0,)
        validate_database(tmp_path / "work_log.db")
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("field", "text"),
    [
        (WeatherField.WEATHER_DAY, "晴\n雨"),
        (WeatherField.WEATHER_DAY, "晴\u2028雨"),
        (WeatherField.WEATHER_DAY, "晴\u2029雨"),
        (WeatherField.WEATHER_DAY, "晴" * 101),
        (WeatherField.TEMPERATURE_MAX, "100"),
        (WeatherField.TEMPERATURE_AVERAGE, "100"),
        (WeatherField.TEMPERATURE_MIN, "-100"),
        (WeatherField.PRECIPITATION_TOTAL, "-0.1"),
        (WeatherField.PRECIPITATION_MAX_1H, "-1"),
        (WeatherField.HUMIDITY_AVERAGE, "-0.1"),
        (WeatherField.HUMIDITY_MINIMUM, "100.1"),
        (WeatherField.HUMIDITY_MINIMUM, "1e2"),
        (WeatherField.HUMIDITY_MINIMUM, "NaN"),
    ],
)
def test_invalid_manual_weather_rolls_back_all_changes(
    tmp_path: Path, field: WeatherField, text: str
) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        with pytest.raises(WorkLogError):
            service.save_journal(
                journal.journal_id,
                [],
                STAFF_ID,
                weather_inputs={WeatherField.WEATHER_DAY: "晴", field: text},
            )
        assert service.get_journal_weather_items(journal.journal_id) == []
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal
    finally:
        connection.close()


def test_manual_weather_commit_failure_rolls_back(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)

        def deny_commit(action: int, arg1: str | None, *_args: object) -> int:
            if action == sqlite3.SQLITE_TRANSACTION and arg1 == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(deny_commit)
        with pytest.raises(sqlite3.DatabaseError):
            service.save_journal(
                journal.journal_id,
                [],
                STAFF_ID,
                weather_inputs={WeatherField.WEATHER_DAY: "晴"},
            )
        connection.set_authorizer(None)
        assert service.get_journal_weather_items(journal.journal_id) == []
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal
        assert connection.execute("SELECT COUNT(*) FROM journal_revisions").fetchone() == (1,)
    finally:
        connection.close()


def test_manual_weather_revision_failure_rolls_back_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)

        def fail_update(*_args: object, **_kwargs: object) -> None:
            raise WorkLogError("版上げ失敗")

        monkeypatch.setattr(SQLiteJournalRepository, "update_journal", fail_update)
        with pytest.raises(WorkLogError, match="版上げ失敗"):
            service.save_journal(
                journal.journal_id,
                [],
                STAFF_ID,
                weather_inputs={WeatherField.WEATHER_DAY: "晴"},
            )
        assert service.get_journal_weather_items(journal.journal_id) == []
        assert service.get_journal(CLIENT_ID, journal.business_date) == journal
        assert connection.execute("SELECT COUNT(*) FROM journal_revisions").fetchone() == (1,)
    finally:
        connection.close()


def test_manual_weather_accepts_numeric_boundaries(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        service.save_journal(
            journal.journal_id,
            [],
            STAFF_ID,
            weather_inputs={
                WeatherField.TEMPERATURE_MIN: "-99.9",
                WeatherField.TEMPERATURE_MAX: "99.9",
                WeatherField.TEMPERATURE_AVERAGE: "0",
                WeatherField.PRECIPITATION_TOTAL: "0",
                WeatherField.PRECIPITATION_MAX_1H: "12.5",
                WeatherField.HUMIDITY_MINIMUM: "0",
                WeatherField.HUMIDITY_AVERAGE: "100",
            },
        )
        assert len(service.get_journal_weather_items(journal.journal_id)) == 7
        validate_database(tmp_path / "work_log.db")
    finally:
        connection.close()


def test_fetched_weather_requires_manual_replacement_and_keeps_review_history(
    tmp_path: Path,
) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        station_id = "00000000-0000-4000-8000-000000000003"
        connection.execute(
            "INSERT INTO weather_stations (station_id, station_kind, prec_no, block_no, "
            "jma_station_name, display_name, observes_weather_day, observes_weather_night, "
            "observes_temperature_max, observes_temperature_min, observes_humidity_average, "
            "observes_humidity_minimum, confirmed_at, is_active, created_at) "
            "VALUES (?, 's1', '61', '47772', '京都', '京都', "
            "1, 1, 1, 1, 1, 1, '2026-04-02 00:00:00', 1, '2026-04-02 00:00:00')",
            (station_id,),
        )
        value = {"status": "value", "value": "晴", "quality": None, "raw": "晴"}
        connection.execute(
            "INSERT INTO journal_weather_items VALUES (?, 'weather_day', 'fetched', ?, ?, "
            "'s1', '61', '47772', '京都', '2026-04-01', '2026-04-02 00:00:00', ?)",
            (
                journal.journal_id,
                json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                station_id,
                "a" * 64,
            ),
        )
        connection.execute(
            "INSERT INTO journal_weather_item_reviews VALUES (?, 'weather_day', 1, 'kept', "
            "'changed', ?, ?, ?, '担当', '2026-04-02 00:00:00')",
            (journal.journal_id, "a" * 64, "b" * 64, STAFF_ID),
        )
        with pytest.raises(WorkLogError, match="消去できません"):
            service.save_journal(
                journal.journal_id, [], STAFF_ID, weather_inputs={WeatherField.WEATHER_DAY: None}
            )
        saved = service.save_journal(
            journal.journal_id, [], STAFF_ID, weather_inputs={WeatherField.WEATHER_DAY: "雨"}
        )
        assert saved.revision == 2
        assert service.get_journal_weather_items(journal.journal_id)[0].source == "manual"
        assert connection.execute(
            "SELECT COUNT(*) FROM journal_weather_item_reviews"
        ).fetchone() == (1,)
        validate_database(tmp_path / "work_log.db")
    finally:
        connection.close()


def _template() -> list[TemplateFieldRecord]:
    return [
        TemplateFieldRecord("time-field", "開始時刻", "time", 0),
        TemplateFieldRecord("text-field", "作業内容", "text", 1),
        TemplateFieldRecord("number-field", "数量", "number", 2),
    ]


def _incident(
    starts_at: datetime,
    ends_at: datetime,
    *,
    content: str = "設備点検",
    staff_ids: tuple[str, ...] = (STAFF_ID,),
    photos: tuple[IncidentPhotoInput, ...] = (),
) -> IncidentInput:
    return IncidentInput(starts_at, ends_at, content, staff_ids, photos)


def _photo_input(
    photo_id: str | None,
    data: bytes,
    display_order: int,
    *,
    description: str,
    include_in_submission: bool,
) -> IncidentPhotoInput:
    return IncidentPhotoInput(
        processed_photo=ProcessedPhoto(
            data,
            12,
            8,
            hashlib.sha256(data).hexdigest(),
            f"{photo_id or 'new'}.jpg",
            "2026-04-01 01:00:00",
        ),
        description=description,
        include_in_submission=include_in_submission,
        display_order=display_order,
        photo_id=photo_id,
    )


def test_template_snapshot_does_not_change_existing_journal(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        service.replace_template_fields(CLIENT_ID, _template())
        original = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        service.replace_template_fields(
            CLIENT_ID,
            [TemplateFieldRecord("new-field", "新しい欄", "text", 0)],
        )

        assert [(field.field_id, field.label) for field in original.fields] == [
            ("time-field", "開始時刻"),
            ("text-field", "作業内容"),
            ("number-field", "数量"),
        ]
        unchanged = service.get_journal(CLIENT_ID, date(2026, 4, 1))
        assert unchanged is not None
        assert unchanged.revision == 1
        assert unchanged.fields == original.fields
        next_day = service.create_journal(CLIENT_ID, date(2026, 4, 2), STAFF_ID)
        assert [(field.field_id, field.label) for field in next_day.fields] == [
            ("new-field", "新しい欄")
        ]
        assert connection.execute(
            "SELECT count(*) FROM journal_revisions WHERE journal_id = ?",
            (original.journal_id,),
        ).fetchone() == (1,)
    finally:
        connection.close()


def test_journal_versions_change_only_when_content_hash_changes(tmp_path: Path) -> None:
    service, connection, common = _create_service(tmp_path / "work_log.db")
    try:
        service.replace_template_fields(CLIENT_ID, _template())
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        common.staff[0] = StaffRecord(STAFF_ID, "改名後", True)
        saved = service.save_journal(
            journal.journal_id,
            [
                JournalFieldInput("time-field", "09:05", None),
                JournalFieldInput("text-field", "巡回・点検", "記録"),
                JournalFieldInput("number-field", "1.25", None),
            ],
            STAFF_ID,
        )
        assert saved.revision == 2
        assert saved.fields[1].value == "巡回・点検"
        assert saved.fields[1].note == "記録"
        no_change = service.save_journal(
            journal.journal_id,
            [
                JournalFieldInput("time-field", "09:05", None),
                JournalFieldInput("text-field", "巡回・点検", "記録"),
                JournalFieldInput("number-field", "1.25", None),
            ],
            STAFF_ID,
        )
        assert no_change.revision == 2
        assert no_change.updated_at == saved.updated_at
        assert connection.execute(
            "SELECT revision, saved_by_name FROM journal_revisions "
            "WHERE journal_id = ? ORDER BY revision",
            (journal.journal_id,),
        ).fetchall() == [(1, "担当"), (2, "改名後")]
        assert no_change.updated_by_name == "改名後"
        validate_database(tmp_path / "work_log.db")
    finally:
        connection.close()


def test_journal_and_incident_changes_preserve_meter_content_hash(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        common_path = tmp_path / "common.db"
        with closing(open_common_database(common_path)) as common_connection:
            repository = SQLiteSettingsRepository(common_connection)
            with transaction(common_connection):
                repository.insert_client(Client(CLIENT_ID, "建物", 0, True))
                repository.insert_staff(Staff(STAFF_ID, "担当", True, "staff@example.com"))
        service.replace_template_fields(CLIENT_ID, _template())
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        value = {
            "status": "確定",
            "value": "12",
            "unit": "m3",
            "decimal_places": 2,
            "missing_reasons": [],
            "warnings": [],
            "occurrence_date": None,
            "occurrence_at": None,
            "excluded_day_count": 0,
            "day_readings": [],
        }
        sources = [{"measurement_definition_id": "definition", "formula_effective_from_date": None}]
        connection.execute(
            "INSERT INTO journal_meter_items VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "meter-item",
                journal.journal_id,
                "setting",
                0,
                "水道",
                "daily_usage",
                "definition",
                "definition",
                "operational",
                0,
                "meter-reading",
                "series",
                8,
                1,
                "2026-04-01",
                "2026-04-02",
                "2026-04-01 01:00:00",
                json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                calculate_meter_comparison_hash(value, sources),
            ),
        )
        connection.execute(
            "INSERT INTO journal_meter_item_sources VALUES (?, ?, ?, ?)",
            ("source", "meter-item", "definition", None),
        )
        connection.execute(
            "INSERT INTO journal_weather_items (journal_id, item_id, source, value_json) "
            "VALUES (?, 'weather_day', 'manual', ?)",
            (
                journal.journal_id,
                json.dumps(
                    {"status": "value", "value": "晴", "quality": None, "raw": "晴"},
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            ),
        )
        content = _journal_content(
            connection, journal.journal_id, journal.business_date, ZoneInfo("Asia/Tokyo")
        )
        digest = calculate_content_hash(content)
        connection.execute("UPDATE journals SET content_hash = ?", (digest,))
        connection.execute("UPDATE journal_revisions SET content_hash = ?", (digest,))
        inputs = [JournalFieldInput(field.field_id, None, None) for field in journal.fields]
        assert service.save_journal(journal.journal_id, inputs, STAFF_ID).revision == 1

        inputs[1] = JournalFieldInput("text-field", "点検", None)
        saved = service.save_journal(journal.journal_id, inputs, STAFF_ID)
        assert saved.revision == 2
        incident = service.create_incident(
            CLIENT_ID,
            _incident(datetime(2026, 4, 1, 10), datetime(2026, 4, 1, 11)),
            STAFF_ID,
        )

        def verify(revision: int) -> None:
            updated = service.get_journal(CLIENT_ID, journal.business_date)
            assert updated is not None and updated.revision == revision
            content = _journal_content(
                connection, journal.journal_id, journal.business_date, ZoneInfo("Asia/Tokyo")
            )
            assert content["meter_items"]
            assert content["weather_items"]
            assert updated.content_hash == calculate_content_hash(content)
            validate_against_common(tmp_path / "work_log.db", common_path)

        verify(3)
        incident = service.update_incident(
            incident.incident_id,
            _incident(incident.starts_at, incident.ends_at, content="変更"),
            STAFF_ID,
        )
        verify(4)
        image_bytes = io.BytesIO()
        Image.new("RGB", (12, 8), "blue").save(image_bytes, format="JPEG")
        photo_data = image_bytes.getvalue()
        incident = service.update_incident(
            incident.incident_id,
            _incident(
                incident.starts_at,
                incident.ends_at,
                content="変更",
                photos=(
                    _photo_input(
                        None, photo_data, 0, description="写真", include_in_submission=True
                    ),
                ),
            ),
            STAFF_ID,
        )
        verify(5)
        service.update_incident(
            incident.incident_id,
            _incident(
                incident.starts_at,
                incident.ends_at,
                content="変更",
                photos=(
                    _photo_input(
                        incident.photos[0].photo_id,
                        photo_data,
                        0,
                        description="写真変更",
                        include_in_submission=True,
                    ),
                ),
            ),
            STAFF_ID,
        )
        verify(6)
        service.delete_incident(incident.incident_id, STAFF_ID)
        verify(7)
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("field_id", "value"),
    [
        ("time-field", "24:00"),
        ("number-field", "1e2"),
        ("number-field", "-0.00"),
        ("number-field", "NaN"),
    ],
)
def test_invalid_values_are_rejected_without_changing_the_journal(
    tmp_path: Path, field_id: str, value: str
) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        service.replace_template_fields(CLIENT_ID, _template())
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        inputs = [JournalFieldInput(field.field_id, None, None) for field in journal.fields]
        inputs = [
            JournalFieldInput(
                item.field_id, value if item.field_id == field_id else item.value, None
            )
            for item in inputs
        ]
        with pytest.raises(WorkLogError):
            service.save_journal(journal.journal_id, inputs, STAFF_ID)
        assert service.get_journal(CLIENT_ID, date(2026, 4, 1)) == journal
        assert connection.execute(
            "SELECT revision FROM journals WHERE journal_id = ?", (journal.journal_id,)
        ).fetchone() == (1,)
    finally:
        connection.close()


def test_duplicate_journal_is_rejected_by_service_and_unique_constraint(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        with pytest.raises(WorkLogError, match="既にあります"):
            service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO journals "
                "(journal_id, client_id, business_date, revision, content_hash, "
                "content_hash_version, created_at, updated_at, updated_by_staff_id, "
                "updated_by_name) VALUES (?, ?, ?, 1, ?, 1, ?, ?, ?, ?)",
                (
                    "duplicate",
                    CLIENT_ID,
                    "2026-04-01",
                    journal.content_hash,
                    "2026-04-01 00:00:00",
                    "2026-04-01 00:00:00",
                    STAFF_ID,
                    "担当",
                ),
            )
    finally:
        connection.close()


def test_inactive_client_and_staff_cannot_be_used_for_changes(tmp_path: Path) -> None:
    service, connection, common = _create_service(tmp_path / "work_log.db")
    try:
        with pytest.raises(WorkLogError, match="閲覧専用"):
            service.replace_template_fields(INACTIVE_CLIENT_ID, _template())
        with pytest.raises(WorkLogError, match="閲覧専用"):
            service.create_journal(INACTIVE_CLIENT_ID, date(2026, 4, 1), STAFF_ID)

        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        common.staff[0] = StaffRecord(STAFF_ID, "担当", False)
        with pytest.raises(WorkLogError, match="担当者が無効"):
            service.save_journal(
                journal.journal_id,
                [JournalFieldInput(field.field_id, "値", None) for field in journal.fields],
                STAFF_ID,
            )
    finally:
        connection.close()


def test_service_hash_matches_database_integrity_and_uses_local_dst_boundaries(
    tmp_path: Path,
) -> None:
    common = CommonSettings("America/New_York")
    work_log_path = tmp_path / "work_log.db"
    create_database(work_log_path)
    connection = connect(work_log_path)
    recording_repository = RecordingRepository(connection)
    service = WorkLogService(common, recording_repository)
    common_path = tmp_path / "common.db"
    with closing(open_common_database(common_path)) as common_connection:
        repository = SQLiteSettingsRepository(common_connection)
        with transaction(common_connection):
            repository.insert_client(Client(CLIENT_ID, "建物", 0, True))
            repository.insert_staff(Staff(STAFF_ID, "担当", True, ""))
            repository.set_timezone("America/New_York")
    try:
        service.replace_template_fields(CLIENT_ID, _template())
        service.create_incident(
            CLIENT_ID,
            _incident(datetime(2026, 3, 8, 9), datetime(2026, 3, 8, 10)),
            STAFF_ID,
        )
        journal = service.create_journal(CLIENT_ID, date(2026, 3, 8), STAFF_ID)
        assert recording_repository.incident_periods == [
            ("2026-03-08 05:00:00", "2026-03-09 04:00:00")
        ]
        validate_against_common(tmp_path / "work_log.db", common_path)
        assert connection.execute(
            "SELECT business_date FROM journals WHERE journal_id = ?", (journal.journal_id,)
        ).fetchone() == ("2026-03-08",)
        connection.execute("UPDATE incidents SET content = '改変' ")
        with pytest.raises(ValueError, match="内容ハッシュ"):
            validate_against_common(tmp_path / "work_log.db", common_path)
    finally:
        connection.close()


def test_service_reads_timezone_once_when_creating_journal(tmp_path: Path) -> None:
    class ChangingTimezoneSettings(CommonSettings):
        timezone_reads = 0

        def get_timezone(self) -> str:
            self.timezone_reads += 1
            return "UTC" if self.timezone_reads == 1 else "America/New_York"

    common = ChangingTimezoneSettings()
    path = tmp_path / "work_log.db"
    create_database(path)
    connection = connect(path)
    repository = RecordingRepository(connection)
    service = WorkLogService(common, repository)
    try:
        service.create_journal(CLIENT_ID, date(2026, 3, 8), STAFF_ID)
        assert common.timezone_reads == 1
        assert repository.incident_periods == [("2026-03-08 00:00:00", "2026-03-09 00:00:00")]
        assert connection.execute("SELECT count(*) FROM journals").fetchone() == (1,)
    finally:
        connection.close()


def test_incident_crosses_business_dates_and_updates_only_existing_journals(
    tmp_path: Path,
) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        journals = {
            day: service.create_journal(CLIENT_ID, date(2026, 4, day), STAFF_ID)
            for day in (1, 2, 3)
        }
        incident = service.create_incident(
            CLIENT_ID,
            _incident(datetime(2026, 4, 1, 23), datetime(2026, 4, 2, 1)),
            STAFF_ID,
        )

        assert incident.starts_at == datetime(2026, 4, 1, 23)
        assert incident.ends_at == datetime(2026, 4, 2, 1)
        assert [item.revision for item in service.list_journals(CLIENT_ID)] == [1, 2, 2]
        assert [
            item.incident_id for item in service.list_incidents(CLIENT_ID, date(2026, 4, 1))
        ] == [incident.incident_id]
        assert [
            item.incident_id for item in service.list_incidents(CLIENT_ID, date(2026, 4, 2))
        ] == [incident.incident_id]
        assert service.list_incidents(CLIENT_ID, date(2026, 4, 3)) == []

        updated = service.update_incident(
            incident.incident_id,
            _incident(datetime(2026, 4, 1, 23), datetime(2026, 4, 2)),
            STAFF_ID,
        )
        assert updated.ends_at == datetime(2026, 4, 2)
        assert service.list_incidents(CLIENT_ID, date(2026, 4, 2)) == []
        assert [item.revision for item in service.list_journals(CLIENT_ID)] == [1, 3, 3]
        assert connection.execute(
            "SELECT reason FROM journal_revisions WHERE journal_id = ? ORDER BY revision",
            (journals[1].journal_id,),
        ).fetchall() == [("journal_saved",), ("incident_changed",), ("incident_changed",)]

        service.delete_incident(incident.incident_id, STAFF_ID)
        assert service.list_incidents(CLIENT_ID, date(2026, 4, 1)) == []
        first_day = service.get_journal(CLIENT_ID, date(2026, 4, 1))
        second_day = service.get_journal(CLIENT_ID, date(2026, 4, 2))
        assert first_day is not None and first_day.revision == 4
        assert second_day is not None and second_day.revision == 3
        assert connection.execute("SELECT count(*) FROM incidents").fetchone() == (0,)
        validate_database(tmp_path / "work_log.db")
    finally:
        connection.close()


def test_incident_added_before_journal_is_included_in_later_creation(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        service.create_incident(
            CLIENT_ID,
            _incident(datetime(2026, 4, 1, 9), datetime(2026, 4, 1, 10)),
            STAFF_ID,
        )
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        assert journal.revision == 1
        validate_database(tmp_path / "work_log.db")
    finally:
        connection.close()


def test_incident_photo_submission_content_controls_journal_revisions(
    tmp_path: Path,
) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        first_day = date(2026, 4, 1)
        second_day = date(2026, 4, 2)
        service.create_journal(CLIENT_ID, first_day, STAFF_ID)
        service.create_journal(CLIENT_ID, second_day, STAFF_ID)

        def revision_for(day: date) -> int:
            journal = service.get_journal(CLIENT_ID, day)
            assert journal is not None
            return journal.revision

        incident = service.create_incident(
            CLIENT_ID,
            _incident(
                datetime(2026, 4, 1, 23),
                datetime(2026, 4, 2, 1),
                photos=(
                    _photo_input(None, b"photo-a", 0, description="A", include_in_submission=True),
                    _photo_input(None, b"photo-b", 1, description="B", include_in_submission=True),
                    _photo_input(
                        None, b"private", 2, description="社内用", include_in_submission=False
                    ),
                ),
            ),
            STAFF_ID,
        )
        assert len(incident.photos) == 3
        assert revision_for(first_day) == revision_for(second_day) == 2

        first, second, private = incident.photos
        unchanged = service.update_incident(
            incident.incident_id,
            _incident(
                incident.starts_at,
                incident.ends_at,
                photos=(
                    _photo_input(
                        private.photo_id,
                        b"private-updated",
                        0,
                        description="別の社内説明",
                        include_in_submission=False,
                    ),
                    _photo_input(
                        first.photo_id, b"photo-a", 1, description="A", include_in_submission=True
                    ),
                    _photo_input(
                        second.photo_id,
                        b"photo-b",
                        2,
                        description="B",
                        include_in_submission=True,
                    ),
                ),
            ),
            STAFF_ID,
        )
        assert [photo.display_order for photo in unchanged.photos] == [0, 1, 2]
        assert revision_for(first_day) == revision_for(second_day) == 2

        service.update_incident(
            incident.incident_id,
            _incident(
                incident.starts_at,
                incident.ends_at,
                photos=(
                    _photo_input(
                        private.photo_id,
                        b"private-updated",
                        0,
                        description="別の社内説明",
                        include_in_submission=False,
                    ),
                    _photo_input(
                        second.photo_id,
                        b"photo-b",
                        1,
                        description="B",
                        include_in_submission=True,
                    ),
                    _photo_input(
                        first.photo_id, b"photo-a", 2, description="A", include_in_submission=True
                    ),
                ),
            ),
            STAFF_ID,
        )
        assert revision_for(first_day) == revision_for(second_day) == 3

        service.update_incident(
            incident.incident_id,
            _incident(
                incident.starts_at,
                incident.ends_at,
                photos=(
                    _photo_input(
                        private.photo_id,
                        b"private-updated",
                        0,
                        description="別の社内説明",
                        include_in_submission=True,
                    ),
                    _photo_input(
                        second.photo_id,
                        b"photo-b",
                        1,
                        description="B",
                        include_in_submission=True,
                    ),
                    _photo_input(
                        first.photo_id, b"photo-a", 2, description="A", include_in_submission=True
                    ),
                ),
            ),
            STAFF_ID,
        )
        assert revision_for(first_day) == revision_for(second_day) == 4
        service.update_incident(
            incident.incident_id,
            _incident(
                incident.starts_at,
                incident.ends_at,
                photos=(
                    _photo_input(
                        private.photo_id,
                        b"private-updated",
                        0,
                        description="別の社内説明",
                        include_in_submission=True,
                    ),
                    _photo_input(
                        second.photo_id,
                        b"photo-b",
                        1,
                        description="B",
                        include_in_submission=True,
                    ),
                    _photo_input(
                        first.photo_id,
                        b"photo-a",
                        2,
                        description="A の変更",
                        include_in_submission=True,
                    ),
                ),
            ),
            STAFF_ID,
        )
        current_journal = service.get_journal(CLIENT_ID, first_day)
        assert current_journal is not None and revision_for(second_day) == 5
        integrity_content = _journal_content(
            connection,
            current_journal.journal_id,
            date(2026, 4, 1),
            ZoneInfo("Asia/Tokyo"),
        )
        assert calculate_content_hash(integrity_content) == current_journal.content_hash
        incidents = integrity_content["incidents"]
        assert isinstance(incidents, list) and isinstance(incidents[0], dict)
        photo_content = incidents[0]["photos"]
        assert isinstance(photo_content, list)
        assert all(
            isinstance(photo, dict) and set(photo) == {"sha256", "description", "display_order"}
            for photo in photo_content
        )

        added = service.update_incident(
            incident.incident_id,
            _incident(
                incident.starts_at,
                incident.ends_at,
                photos=(
                    _photo_input(
                        private.photo_id,
                        b"private-updated",
                        0,
                        description="別の社内説明",
                        include_in_submission=True,
                    ),
                    _photo_input(
                        second.photo_id,
                        b"photo-b",
                        1,
                        description="B",
                        include_in_submission=True,
                    ),
                    _photo_input(
                        first.photo_id,
                        b"photo-a",
                        2,
                        description="A の変更",
                        include_in_submission=True,
                    ),
                    _photo_input(
                        None,
                        b"photo-added",
                        3,
                        description="追加",
                        include_in_submission=True,
                    ),
                ),
            ),
            STAFF_ID,
        )
        assert revision_for(first_day) == revision_for(second_day) == 6
        added_photo = added.photos[-1]
        service.update_incident(
            incident.incident_id,
            _incident(
                incident.starts_at,
                incident.ends_at,
                photos=(
                    _photo_input(
                        private.photo_id,
                        b"private-updated",
                        0,
                        description="別の社内説明",
                        include_in_submission=True,
                    ),
                    _photo_input(
                        first.photo_id,
                        b"photo-a",
                        1,
                        description="A の変更",
                        include_in_submission=True,
                    ),
                    _photo_input(
                        added_photo.photo_id,
                        b"photo-added",
                        2,
                        description="追加",
                        include_in_submission=True,
                    ),
                ),
            ),
            STAFF_ID,
        )
        assert revision_for(first_day) == revision_for(second_day) == 7
        service.delete_incident(incident.incident_id, STAFF_ID)
        assert revision_for(first_day) == revision_for(second_day) == 8
        assert connection.execute("SELECT count(*) FROM incident_photos").fetchone() == (0,)
    finally:
        connection.close()


def test_photo_limit_blocks_additions_but_allows_edits_after_limit_is_lowered(
    tmp_path: Path,
) -> None:
    service, connection, common = _create_service(tmp_path / "work_log.db")
    try:
        too_many = tuple(
            _photo_input(
                None,
                f"photo-{index}".encode(),
                index,
                description=str(index),
                include_in_submission=False,
            )
            for index in range(11)
        )
        with pytest.raises(WorkLogError, match="10 枚まで"):
            service.create_incident(
                CLIENT_ID,
                _incident(datetime(2026, 4, 1, 9), datetime(2026, 4, 1, 10), photos=too_many),
                STAFF_ID,
            )
        assert connection.execute("SELECT count(*) FROM incidents").fetchone() == (0,)

        incident = service.create_incident(
            CLIENT_ID,
            _incident(
                datetime(2026, 4, 1, 9),
                datetime(2026, 4, 1, 10),
                photos=(
                    _photo_input(None, b"photo-a", 0, description="A", include_in_submission=False),
                    _photo_input(None, b"photo-b", 1, description="B", include_in_submission=False),
                ),
            ),
            STAFF_ID,
        )
        first, second = incident.photos
        common.clients[0] = ClientRecord(CLIENT_ID, "建物", 0, False)
        with pytest.raises(WorkLogError, match="閲覧専用"):
            service.update_incident(
                incident.incident_id,
                _incident(incident.starts_at, incident.ends_at),
                STAFF_ID,
            )
        common.clients[0] = ClientRecord(CLIENT_ID, "建物", 0, True)
        connection.execute("UPDATE work_log_settings SET max_photo_count = 1 WHERE singleton = 1")
        updated = service.update_incident(
            incident.incident_id,
            _incident(
                incident.starts_at,
                incident.ends_at,
                photos=(
                    _photo_input(
                        second.photo_id,
                        b"photo-b",
                        0,
                        description="B updated",
                        include_in_submission=False,
                    ),
                    _photo_input(
                        first.photo_id,
                        b"photo-a",
                        1,
                        description="A",
                        include_in_submission=False,
                    ),
                ),
            ),
            STAFF_ID,
        )
        assert updated.photos[0].description == "B updated"

        with pytest.raises(WorkLogError, match="1 枚まで"):
            service.update_incident(
                incident.incident_id,
                _incident(
                    incident.starts_at,
                    incident.ends_at,
                    photos=(
                        _photo_input(
                            second.photo_id,
                            b"photo-b",
                            0,
                            description="B updated",
                            include_in_submission=False,
                        ),
                        _photo_input(
                            first.photo_id,
                            b"photo-a",
                            1,
                            description="A",
                            include_in_submission=False,
                        ),
                        _photo_input(
                            None,
                            b"photo-c",
                            2,
                            description="C",
                            include_in_submission=False,
                        ),
                    ),
                ),
                STAFF_ID,
            )
        assert len(service.list_incidents(CLIENT_ID, date(2026, 4, 1))[0].photos) == 2
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("timezone", "starts_at", "ends_at"),
    [
        ("America/New_York", datetime(2026, 3, 8, 2, 30), datetime(2026, 3, 8, 3, 30)),
        ("America/New_York", datetime(2026, 11, 1, 1, 30), datetime(2026, 11, 1, 2, 30)),
    ],
)
def test_incident_rejects_nonexistent_or_ambiguous_wall_times(
    tmp_path: Path, timezone: str, starts_at: datetime, ends_at: datetime
) -> None:
    common = CommonSettings(timezone)
    service, connection, _ = _create_service(tmp_path / "work_log.db", common)
    try:
        with pytest.raises(WorkLogError, match="存在しません|重複しています"):
            service.create_incident(CLIENT_ID, _incident(starts_at, ends_at), STAFF_ID)
        assert connection.execute("SELECT count(*) FROM incidents").fetchone() == (0,)
    finally:
        connection.close()


def test_incident_duration_confirmation_and_31_day_limit(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        long_incident = _incident(
            datetime(2026, 4, 1, 9),
            datetime(2026, 4, 2, 9, 1),
        )
        with pytest.raises(IncidentConfirmationRequired):
            service.create_incident(CLIENT_ID, long_incident, STAFF_ID)
        assert connection.execute("SELECT count(*) FROM incidents").fetchone() == (0,)

        saved = service.create_incident(
            CLIENT_ID, long_incident, STAFF_ID, confirm_long_duration=True
        )
        assert saved.content == "設備点検"
        with pytest.raises(WorkLogError, match="31 日以内"):
            service.create_incident(
                CLIENT_ID,
                _incident(datetime(2026, 4, 1), datetime(2026, 5, 2, 0, 1)),
                STAFF_ID,
                confirm_long_duration=True,
            )
        assert connection.execute("SELECT count(*) FROM incidents").fetchone() == (1,)
    finally:
        connection.close()


def test_existing_inactive_incident_staff_is_preserved_but_cannot_be_added(
    tmp_path: Path,
) -> None:
    service, connection, common = _create_service(tmp_path / "work_log.db")
    try:
        common.staff.append(StaffRecord(SECOND_STAFF_ID, "退職担当", False))
        with pytest.raises(WorkLogError, match="有効"):
            service.create_incident(
                CLIENT_ID,
                _incident(
                    datetime(2026, 4, 1, 9),
                    datetime(2026, 4, 1, 10),
                    staff_ids=(SECOND_STAFF_ID,),
                ),
                STAFF_ID,
            )
        incident = service.create_incident(
            CLIENT_ID,
            _incident(datetime(2026, 4, 1, 9), datetime(2026, 4, 1, 10)),
            STAFF_ID,
        )
        common.staff[0] = StaffRecord(STAFF_ID, "担当", False)
        with pytest.raises(WorkLogError, match="担当者が無効"):
            service.update_incident(
                incident.incident_id,
                _incident(
                    datetime(2026, 4, 1, 9),
                    datetime(2026, 4, 1, 11),
                    staff_ids=(STAFF_ID, SECOND_STAFF_ID),
                ),
                STAFF_ID,
            )
        common.staff[0] = StaffRecord(STAFF_ID, "担当", True)
        common.staff[1] = StaffRecord(SECOND_STAFF_ID, "退職担当", True)
        assigned = service.update_incident(
            incident.incident_id,
            _incident(
                datetime(2026, 4, 1, 9),
                datetime(2026, 4, 1, 11),
                staff_ids=(STAFF_ID, SECOND_STAFF_ID),
            ),
            STAFF_ID,
        )
        common.staff[1] = StaffRecord(SECOND_STAFF_ID, "退職担当", False)
        kept = service.update_incident(
            incident.incident_id,
            _incident(
                datetime(2026, 4, 1, 9),
                datetime(2026, 4, 1, 12),
                staff_ids=(STAFF_ID, SECOND_STAFF_ID),
            ),
            STAFF_ID,
        )
        assert [person.staff_name for person in kept.staff] == ["担当", "退職担当"]
        assert [person.is_active for person in kept.staff] == [True, False]
        assert assigned.staff[1].staff_name == "退職担当"
    finally:
        connection.close()


def test_incident_and_partial_journal_version_updates_roll_back_together(
    tmp_path: Path,
) -> None:
    class FailingRepository(SQLiteJournalRepository):
        updates = 0

        def update_journal_for_incident(
            self,
            *,
            journal_id: str,
            saved_at: str,
            staff_id: str,
            staff_name: str,
            content_hash: str,
        ) -> None:
            super().update_journal_for_incident(
                journal_id=journal_id,
                saved_at=saved_at,
                staff_id=staff_id,
                staff_name=staff_name,
                content_hash=content_hash,
            )
            self.updates += 1
            if self.updates == 1:
                raise RuntimeError("後続の日誌更新に失敗")

    path = tmp_path / "work_log.db"
    create_database(path)
    connection = connect(path)
    repository = FailingRepository(connection)
    service = WorkLogService(CommonSettings(), repository)
    try:
        service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        service.create_journal(CLIENT_ID, date(2026, 4, 2), STAFF_ID)

        with pytest.raises(RuntimeError, match="後続の日誌更新"):
            service.create_incident(
                CLIENT_ID,
                _incident(
                    datetime(2026, 4, 1, 23),
                    datetime(2026, 4, 2, 1),
                    photos=(
                        _photo_input(
                            None,
                            b"rollback-photo",
                            0,
                            description="画像",
                            include_in_submission=True,
                        ),
                    ),
                ),
                STAFF_ID,
            )

        assert connection.execute("SELECT count(*) FROM incidents").fetchone() == (0,)
        assert connection.execute("SELECT count(*) FROM incident_photos").fetchone() == (0,)
        assert connection.execute(
            "SELECT revision FROM journals ORDER BY business_date"
        ).fetchall() == [(1,), (1,)]
        assert connection.execute(
            "SELECT count(*) FROM journal_revisions WHERE reason = 'incident_changed'"
        ).fetchone() == (0,)
    finally:
        connection.close()


def test_incident_photo_write_failure_rolls_back_incident_and_photo(tmp_path: Path) -> None:
    class FailingPhotoRepository(SQLiteJournalRepository):
        def add_incident_photo(self, incident_id: str, photo: IncidentPhotoRecord) -> None:
            super().add_incident_photo(incident_id, photo)
            raise RuntimeError("写真を書き込んだ後に失敗")

    path = tmp_path / "work_log.db"
    create_database(path)
    connection = connect(path)
    service = WorkLogService(
        CommonSettings(),
        FailingPhotoRepository(connection),
    )
    try:
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        with pytest.raises(RuntimeError, match="写真を書き込んだ後"):
            service.create_incident(
                CLIENT_ID,
                _incident(
                    datetime(2026, 4, 1, 9),
                    datetime(2026, 4, 1, 10),
                    photos=(
                        _photo_input(
                            None,
                            b"rollback-photo",
                            0,
                            description="画像",
                            include_in_submission=True,
                        ),
                    ),
                ),
                STAFF_ID,
            )
        assert connection.execute("SELECT count(*) FROM incidents").fetchone() == (0,)
        assert connection.execute("SELECT count(*) FROM incident_photos").fetchone() == (0,)
        assert connection.execute(
            "SELECT revision FROM journals WHERE journal_id = ?", (journal.journal_id,)
        ).fetchone() == (1,)
    finally:
        connection.close()


def test_incident_and_journal_version_roll_back_when_commit_fails(tmp_path: Path) -> None:
    class FailingCommitRepository(SQLiteJournalRepository):
        def create_incident(
            self,
            *,
            incident_id: str,
            client_id: str,
            starts_at: str,
            ends_at: str,
            content: str,
            saved_by_staff_id: str,
            saved_by_name: str,
            saved_at: str,
            staff: tuple[IncidentStaffRecord, ...],
        ) -> None:
            super().create_incident(
                incident_id=incident_id,
                client_id=client_id,
                starts_at=starts_at,
                ends_at=ends_at,
                content=content,
                saved_by_staff_id=saved_by_staff_id,
                saved_by_name=saved_by_name,
                saved_at=saved_at,
                staff=staff,
            )
            self._connection.execute("PRAGMA defer_foreign_keys = ON")
            self._connection.execute(
                "INSERT INTO journal_revisions "
                "(journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
                "content_hash, content_hash_version, reason) "
                "VALUES ('missing-journal', 1, ?, ?, ?, ?, 1, 'journal_saved')",
                (saved_at, saved_by_staff_id, saved_by_name, "a" * 64),
            )

    path = tmp_path / "work_log.db"
    create_database(path)
    connection = connect(path)
    repository = FailingCommitRepository(connection)
    service = WorkLogService(CommonSettings(), repository)
    try:
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)

        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            service.create_incident(
                CLIENT_ID,
                _incident(
                    datetime(2026, 4, 1, 9),
                    datetime(2026, 4, 1, 10),
                    photos=(
                        _photo_input(
                            None,
                            b"rollback-photo",
                            0,
                            description="画像",
                            include_in_submission=True,
                        ),
                    ),
                ),
                STAFF_ID,
            )

        assert connection.execute("SELECT count(*) FROM incidents").fetchone() == (0,)
        assert connection.execute("SELECT count(*) FROM incident_photos").fetchone() == (0,)
        assert connection.execute(
            "SELECT revision FROM journals WHERE journal_id = ?", (journal.journal_id,)
        ).fetchone() == (1,)
        assert connection.execute(
            "SELECT count(*) FROM journal_revisions WHERE revision = 2"
        ).fetchone() == (0,)
    finally:
        connection.close()
