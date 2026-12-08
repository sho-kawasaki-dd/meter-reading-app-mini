from __future__ import annotations

from threading import Event

from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField
from work_log_mini.core.jma_station_url import JmaStationKind, JmaStationReference
from work_log_mini.core.weather_contracts import (
    ClientWeatherStationAssignment,
    WeatherStationConfirmation,
    WeatherStationFetchRequest,
    WeatherStationRecord,
)
from work_log_mini.ui.weather_settings_dialog import (
    WeatherStationConfirmationDialog,
    WeatherStationSettingsDialog,
)

CLIENT_ID = "client"
OBSERVATORY = WeatherStationRecord(
    "station-s1",
    JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47759"),
    "京都",
    "京都",
    frozenset({WeatherField.WEATHER_DAY, WeatherField.TEMPERATURE_MAX}),
    "2026-04-01 00:00:00",
    True,
)
AMEDAS = WeatherStationRecord(
    "station-a1",
    JmaStationReference(JmaStationKind.AMEDAS, "61", "47760"),
    "京田辺",
    "京田辺",
    frozenset({WeatherField.TEMPERATURE_MAX}),
    "2026-04-01 00:00:00",
    True,
)
CONFIRMATION = WeatherStationConfirmation(
    OBSERVATORY.reference,
    "京都",
    2026,
    3,
    frozenset({WeatherField.WEATHER_DAY, WeatherField.TEMPERATURE_MAX}),
    frozenset(),
)


class _WeatherSettingsService:
    def __init__(self, *, failure: bool = False, stations=None) -> None:
        self.failure = failure
        self.stations = list(stations or [])
        self.assignment = ClientWeatherStationAssignment(CLIENT_ID, None, None)
        self.saved_assignments: tuple[str | None, str | None] | None = None
        self.hidden_items: frozenset[WeatherField] = frozenset()
        self.saved_hidden_items: frozenset[WeatherField] | None = None
        self.registered: tuple[WeatherStationConfirmation, str, frozenset[WeatherField]] | None = (
            None
        )

    def get_weather_available_time(self) -> str:
        return "06:00"

    def set_weather_available_time(self, value: str) -> None:
        del value

    def list_weather_stations(self, *, include_inactive: bool = True):
        del include_inactive
        return list(self.stations)

    def get_client_weather_stations(self, client_id: str) -> ClientWeatherStationAssignment:
        return ClientWeatherStationAssignment(
            client_id,
            self.assignment.summary_station_id,
            self.assignment.measurement_station_id,
        )

    def save_client_weather_stations(
        self, client_id: str, summary_station_id: str | None, measurement_station_id: str | None
    ) -> None:
        del client_id
        self.saved_assignments = summary_station_id, measurement_station_id

    def get_client_weather_hidden_items(self, client_id: str) -> frozenset[WeatherField]:
        del client_id
        return self.hidden_items

    def save_client_weather_hidden_items(
        self, client_id: str, hidden_items: frozenset[WeatherField]
    ) -> None:
        del client_id
        self.saved_hidden_items = hidden_items
        self.hidden_items = hidden_items

    def preview_weather_station(
        self, url: str, *, cancel_event: Event | None = None
    ) -> WeatherStationConfirmation:
        del url, cancel_event
        if self.failure:
            raise WorkLogError("試験用の確認失敗")
        return CONFIRMATION

    def prepare_weather_station_preview(self, url: str) -> WeatherStationFetchRequest:
        del url
        return WeatherStationFetchRequest(CONFIRMATION.reference, 2026, 3)

    def prepare_weather_station_reconfirmation(
        self, station: WeatherStationRecord
    ) -> WeatherStationFetchRequest:
        return WeatherStationFetchRequest(
            station.reference, 2026, 3, station.jma_station_name, tuple(station.observed_fields)
        )

    def fetch_weather_station_confirmation(
        self, request: WeatherStationFetchRequest, *, cancel_event: Event | None = None
    ) -> WeatherStationConfirmation:
        del request
        return self.preview_weather_station("", cancel_event=cancel_event)

    def register_weather_station(
        self,
        confirmation: WeatherStationConfirmation,
        display_name: str,
        excluded_fields: frozenset[WeatherField] = frozenset(),
    ) -> WeatherStationRecord:
        self.registered = confirmation, display_name, excluded_fields
        return OBSERVATORY

    def update_weather_station_name(self, station_id: str, display_name: str) -> None:
        del station_id, display_name

    def reconfirm_weather_station(
        self, station_id: str, *, cancel_event: Event | None = None
    ) -> WeatherStationConfirmation:
        del station_id, cancel_event
        return CONFIRMATION

    def update_weather_station_observations(
        self,
        station_id: str,
        confirmation: WeatherStationConfirmation,
        excluded_fields: frozenset[WeatherField] = frozenset(),
    ) -> None:
        del station_id, confirmation, excluded_fields

    def disable_weather_station(self, station_id: str) -> None:
        del station_id


class _BlockingWeatherSettingsService(_WeatherSettingsService):
    def __init__(self) -> None:
        super().__init__()
        self.started = Event()
        self.release = Event()

    def preview_weather_station(
        self, url: str, *, cancel_event: Event | None = None
    ) -> WeatherStationConfirmation:
        del url, cancel_event
        self.started.set()
        self.release.wait(timeout=3)
        return CONFIRMATION


def test_station_confirmation_dialog_defaults_empty_warning_fields_to_excluded(qtbot) -> None:
    confirmation = WeatherStationConfirmation(
        CONFIRMATION.reference,
        "京都",
        2026,
        3,
        CONFIRMATION.observed_fields,
        frozenset({WeatherField.TEMPERATURE_MAX}),
    )
    dialog = WeatherStationConfirmationDialog(confirmation, "京都")
    qtbot.addWidget(dialog)

    assert dialog.excluded_fields() == frozenset({WeatherField.TEMPERATURE_MAX})
    assert dialog._checkboxes[WeatherField.TEMPERATURE_MAX].isEnabled()
    assert not dialog._checkboxes[WeatherField.WEATHER_DAY].isEnabled()


def test_station_confirmation_dialog_disables_nonblank_fields(qtbot) -> None:
    dialog = WeatherStationConfirmationDialog(CONFIRMATION, "京都")
    qtbot.addWidget(dialog)

    assert dialog.excluded_fields() == frozenset()
    assert all(not checkbox.isEnabled() for checkbox in dialog._checkboxes.values())


def test_weather_station_assignment_ui_restricts_summary_to_s1_and_saves(qtbot) -> None:
    service = _WeatherSettingsService(stations=[OBSERVATORY, AMEDAS])
    dialog = WeatherStationSettingsDialog(service, CLIENT_ID, "建物", True)
    qtbot.addWidget(dialog)

    assert dialog.summary_station_combo.findData(OBSERVATORY.station_id) >= 0
    assert dialog.summary_station_combo.findData(AMEDAS.station_id) == -1
    assert dialog.measurement_station_combo.findData(AMEDAS.station_id) >= 0
    dialog.summary_station_combo.setCurrentIndex(
        dialog.summary_station_combo.findData(OBSERVATORY.station_id)
    )
    dialog.measurement_station_combo.setCurrentIndex(
        dialog.measurement_station_combo.findData(AMEDAS.station_id)
    )
    dialog._save()

    assert service.saved_assignments == (OBSERVATORY.station_id, AMEDAS.station_id)


def test_inactive_client_cannot_change_weather_settings(qtbot) -> None:
    dialog = WeatherStationSettingsDialog(
        _WeatherSettingsService(stations=[OBSERVATORY]),
        CLIENT_ID,
        "旧建物",
        False,
    )
    qtbot.addWidget(dialog)

    assert not dialog.summary_station_combo.isEnabled()
    assert not dialog.measurement_station_combo.isEnabled()
    assert not dialog.add_station_button.isEnabled()
    assert all(not checkbox.isEnabled() for checkbox in dialog._display_checkboxes.values())


def test_weather_display_items_are_loaded_and_saved_with_assignments(qtbot) -> None:
    service = _WeatherSettingsService(stations=[OBSERVATORY])
    service.hidden_items = frozenset({WeatherField.WEATHER_NIGHT})
    dialog = WeatherStationSettingsDialog(service, CLIENT_ID, "建物", True)
    qtbot.addWidget(dialog)

    assert not dialog._display_checkboxes[WeatherField.WEATHER_NIGHT].isChecked()
    assert dialog._display_checkboxes[WeatherField.WEATHER_DAY].isChecked()
    dialog._display_checkboxes[WeatherField.WEATHER_NIGHT].setChecked(True)
    dialog._display_checkboxes[WeatherField.HUMIDITY_MINIMUM].setChecked(False)
    dialog._save()

    assert service.saved_hidden_items == frozenset({WeatherField.HUMIDITY_MINIMUM})
    assert dialog.result() == WeatherStationSettingsDialog.DialogCode.Accepted


def test_new_weather_fields_are_available_for_display_configuration(qtbot) -> None:
    service = _WeatherSettingsService(stations=[OBSERVATORY])
    dialog = WeatherStationSettingsDialog(service, CLIENT_ID, "建物", True)
    qtbot.addWidget(dialog)

    assert set(dialog._display_checkboxes) == set(WeatherField)
    dialog._display_checkboxes[WeatherField.PRECIPITATION_TOTAL].setChecked(False)
    dialog._display_checkboxes[WeatherField.TEMPERATURE_AVERAGE].setChecked(False)
    dialog._save()

    assert service.saved_hidden_items == frozenset(
        {WeatherField.PRECIPITATION_TOTAL, WeatherField.TEMPERATURE_AVERAGE}
    )


def test_weather_display_items_are_not_saved_when_loading_failed(qtbot, monkeypatch) -> None:
    class _FailingService(_WeatherSettingsService):
        def get_client_weather_hidden_items(self, client_id: str) -> frozenset[WeatherField]:
            raise WorkLogError("試験用の読込失敗")

    warnings: list[str] = []
    monkeypatch.setattr(
        "work_log_mini.ui.weather_settings_dialog.QMessageBox.warning",
        lambda _parent, _title, message: warnings.append(str(message)),
    )
    service = _FailingService(stations=[OBSERVATORY])
    dialog = WeatherStationSettingsDialog(service, CLIENT_ID, "建物", True)
    qtbot.addWidget(dialog)

    assert warnings == ["試験用の読込失敗"]
    assert all(not checkbox.isEnabled() for checkbox in dialog._display_checkboxes.values())
    dialog._save()
    assert service.saved_hidden_items is None
    assert service.saved_assignments == (None, None)


def test_station_confirmation_runs_asynchronously_then_opens_confirmation_flow(
    qtbot, monkeypatch
) -> None:
    service = _WeatherSettingsService()
    dialog = WeatherStationSettingsDialog(service, CLIENT_ID, "建物", True)
    qtbot.addWidget(dialog)
    confirmed: list[WeatherStationConfirmation] = []
    monkeypatch.setattr(
        dialog, "_register_confirmed_station", lambda value: confirmed.append(value)
    )
    warnings: list[str] = []
    monkeypatch.setattr(
        "work_log_mini.ui.weather_settings_dialog.QMessageBox.warning",
        lambda _parent, _title, message: warnings.append(str(message)),
    )
    dialog.station_url_edit.setText("https://example.test")
    dialog._add_station()
    qtbot.waitUntil(lambda: dialog._worker is None, timeout=3000)
    assert not warnings, warnings
    assert confirmed == [CONFIRMATION]
    dialog.reject()


def test_station_confirmation_failure_is_shown(qtbot, monkeypatch) -> None:
    service = _WeatherSettingsService(failure=True)
    dialog = WeatherStationSettingsDialog(service, CLIENT_ID, "建物", True)
    qtbot.addWidget(dialog)
    warnings: list[str] = []
    monkeypatch.setattr(
        "work_log_mini.ui.weather_settings_dialog.QMessageBox.warning",
        lambda _parent, _title, message: warnings.append(str(message)),
    )

    dialog._add_station()
    qtbot.waitUntil(lambda: bool(warnings), timeout=3000)

    assert "試験用の確認失敗" in warnings[0]
    dialog.reject()


def test_cancelled_station_confirmation_discards_worker_result(qtbot, monkeypatch) -> None:
    service = _BlockingWeatherSettingsService()
    dialog = WeatherStationSettingsDialog(service, CLIENT_ID, "建物", True)
    qtbot.addWidget(dialog)
    confirmed: list[WeatherStationConfirmation] = []
    monkeypatch.setattr(
        dialog, "_register_confirmed_station", lambda value: confirmed.append(value)
    )

    dialog._add_station()
    qtbot.waitUntil(service.started.is_set, timeout=3000)
    dialog._cancel_confirmation()
    service.release.set()
    qtbot.waitUntil(lambda: dialog._worker is None, timeout=3000)

    assert confirmed == []
    dialog.reject()
