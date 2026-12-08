from __future__ import annotations

from collections.abc import Callable
from threading import Event

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QCloseEvent, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField
from work_log_mini.core.jma_station_url import JmaStationKind
from work_log_mini.core.weather_contracts import (
    WeatherStationConfirmation,
    WeatherStationRecord,
    WeatherStationSettingsService,
)

_FIELD_LABELS = {
    WeatherField.WEATHER_DAY: "天気概況（昼）",
    WeatherField.WEATHER_NIGHT: "天気概況（夜）",
    WeatherField.PRECIPITATION_TOTAL: "降水量の合計",
    WeatherField.PRECIPITATION_MAX_1H: "1 時間降水量の最大",
    WeatherField.TEMPERATURE_MAX: "最高気温",
    WeatherField.TEMPERATURE_AVERAGE: "平均気温",
    WeatherField.TEMPERATURE_MIN: "最低気温",
    WeatherField.HUMIDITY_AVERAGE: "平均湿度",
    WeatherField.HUMIDITY_MINIMUM: "最低湿度",
}


class _ConfirmationSignals(QObject):
    finished = Signal(object, object)


class _ConfirmationWorker(QRunnable):
    def __init__(self, action: Callable[[], WeatherStationConfirmation]) -> None:
        super().__init__()
        self.action = action
        self.signals = _ConfirmationSignals()

    @Slot()
    def run(self) -> None:
        try:
            self.signals.finished.emit(self.action(), None)
        except Exception as error:
            self.signals.finished.emit(None, error)


class WeatherStationConfirmationDialog(QDialog):
    def __init__(
        self,
        confirmation: WeatherStationConfirmation,
        display_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("観測地点の確認")
        self._confirmation = confirmation
        self.display_name_edit = QLineEdit(display_name, self)
        self._checkboxes: dict[WeatherField, QCheckBox] = {}

        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                f"気象庁の地点名: {confirmation.station_name}\n"
                f"確認月: {confirmation.year:04d}年{confirmation.month:02d}月\n"
                f"種別: {confirmation.reference.station_kind.value}",
                self,
            )
        )
        form = QFormLayout()
        form.addRow("表示名", self.display_name_edit)
        layout.addLayout(form)
        fields_box = QGroupBox("取得対象から外す項目", self)
        fields_layout = QVBoxLayout(fields_box)
        fields_layout.addWidget(
            QLabel(
                "チェックした項目はこの地点の取得対象外になります。"
                "確認月の全日が空欄だった項目のみ変更できます。",
                fields_box,
            )
        )
        field_order = tuple(WeatherField)
        for field in sorted(confirmation.observed_fields, key=lambda item: field_order.index(item)):
            checkbox = QCheckBox(_FIELD_LABELS[field], self)
            can_exclude = field in confirmation.all_blank_fields
            checkbox.setChecked(can_exclude)
            checkbox.setEnabled(can_exclude)
            checkbox.setAccessibleName(f"取得対象外: {_FIELD_LABELS[field]}")
            self._checkboxes[field] = checkbox
            fields_layout.addWidget(checkbox)
        layout.addWidget(fields_box)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def excluded_fields(self) -> frozenset[WeatherField]:
        return frozenset(
            field for field, checkbox in self._checkboxes.items() if checkbox.isChecked()
        )

    def _accept_if_valid(self) -> None:
        if not self.display_name_edit.text().strip():
            QMessageBox.warning(self, "表示名を確認", "表示名を入力してください。")
            return
        self.accept()


class WeatherStationSettingsDialog(QDialog):
    def __init__(
        self,
        service: WeatherStationSettingsService,
        client_id: str,
        client_name: str,
        client_is_active: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"観測地点の設定 - {client_name}")
        self._service = service
        self._client_id = client_id
        self._client_is_active = client_is_active
        self._stations: list[WeatherStationRecord] = []
        self._cancel_event: Event | None = None
        self._worker: _ConfirmationWorker | None = None
        self._progress: QProgressDialog | None = None
        self._completion: Callable[[WeatherStationConfirmation], None] | None = None

        self.station_list = QListWidget(self)
        self.station_url_edit = QLineEdit(self)
        self.station_url_edit.setPlaceholderText("気象庁の日別値ページ URL")
        self.add_station_button = QPushButton("URL の地点を確認", self)
        self.rename_station_button = QPushButton("表示名を変更", self)
        self.reconfirm_button = QPushButton("観測項目を再確認", self)
        self.disable_station_button = QPushButton("無効化", self)
        self.summary_station_combo = QComboBox(self)
        self.measurement_station_combo = QComboBox(self)

        layout = QVBoxLayout(self)
        assignment_form = QFormLayout()
        assignment_form.addRow("天気概況の観測地点", self.summary_station_combo)
        assignment_form.addRow("気温・湿度・降水量の観測地点", self.measurement_station_combo)
        layout.addLayout(assignment_form)
        layout.addWidget(QLabel("登録済み観測地点", self))
        layout.addWidget(self.station_list)
        url_row = QHBoxLayout()
        url_row.addWidget(self.station_url_edit)
        url_row.addWidget(self.add_station_button)
        layout.addLayout(url_row)
        action_row = QHBoxLayout()
        action_row.addWidget(self.rename_station_button)
        action_row.addWidget(self.reconfirm_button)
        action_row.addWidget(self.disable_station_button)
        layout.addLayout(action_row)
        display_box = QGroupBox("日誌に表示する天気の項目", self)
        display_layout = QVBoxLayout(display_box)
        display_note = QLabel(
            "チェックを外した項目は、日誌の画面と出力に表示せず、取得・入力の対象からも外します。"
            "変更は今後作成する日誌に適用され、作成済みの日誌には影響しません。",
            display_box,
        )
        display_note.setWordWrap(True)
        display_layout.addWidget(display_note)
        self._display_checkboxes: dict[WeatherField, QCheckBox] = {}
        for field in WeatherField:
            checkbox = QCheckBox(_FIELD_LABELS[field], display_box)
            checkbox.setChecked(True)
            checkbox.setAccessibleName(f"日誌に表示: {_FIELD_LABELS[field]}")
            self._display_checkboxes[field] = checkbox
            display_layout.addWidget(checkbox)
        layout.addWidget(display_box)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.add_station_button.clicked.connect(self._add_station)
        self.rename_station_button.clicked.connect(self._rename_station)
        self.reconfirm_button.clicked.connect(self._reconfirm_station)
        self.disable_station_button.clicked.connect(self._disable_station)
        self.station_list.currentRowChanged.connect(self._update_action_buttons)
        self._hidden_items_loaded = False
        self._load_hidden_items()
        self._load()

    def hidden_items(self) -> frozenset[WeatherField]:
        return frozenset(
            field
            for field, checkbox in self._display_checkboxes.items()
            if not checkbox.isChecked()
        )

    def _load_hidden_items(self) -> None:
        try:
            hidden_items = self._service.get_client_weather_hidden_items(self._client_id)
        except WorkLogError as error:
            QMessageBox.warning(self, "表示項目を読み込めません", error.message)
            return
        for field, checkbox in self._display_checkboxes.items():
            checkbox.setChecked(field not in hidden_items)
        self._hidden_items_loaded = True

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
        super().closeEvent(event)

    def _load(self) -> None:
        try:
            stations = self._service.list_weather_stations(include_inactive=True)
            assignment = self._service.get_client_weather_stations(self._client_id)
        except WorkLogError as error:
            QMessageBox.warning(self, "観測地点を読み込めません", error.message)
            return
        self._stations = stations
        self.station_list.clear()
        for station in stations:
            self.station_list.addItem(
                f"{'' if station.is_active else '[無効] '}{station.display_name} "
                f"（{station.reference.station_kind.value}）"
            )
            self.station_list.item(self.station_list.count() - 1).setData(
                Qt.ItemDataRole.UserRole, station.station_id
            )
        self._populate_station_combos(
            stations,
            assignment.summary_station_id,
            assignment.measurement_station_id,
        )
        self._update_action_buttons()

    def _populate_station_combos(
        self,
        stations: list[WeatherStationRecord],
        summary_id: str | None,
        measurement_id: str | None,
    ) -> None:
        self.summary_station_combo.clear()
        self.measurement_station_combo.clear()
        self.summary_station_combo.addItem("割り当てない", None)
        self.measurement_station_combo.addItem("割り当てない", None)
        for station in stations:
            label = f"{station.display_name}（{station.reference.station_kind.value}）"
            summary_index = -1
            measurement_index = -1
            if (
                station.reference.station_kind is JmaStationKind.OBSERVATORY
                or not station.is_active
            ):
                self.summary_station_combo.addItem(
                    label if station.is_active else f"[無効] {label}", station.station_id
                )
                summary_index = self.summary_station_combo.count() - 1
            self.measurement_station_combo.addItem(
                label if station.is_active else f"[無効] {label}", station.station_id
            )
            measurement_index = self.measurement_station_combo.count() - 1
            if not station.is_active:
                for combo, index in (
                    (self.summary_station_combo, summary_index),
                    (self.measurement_station_combo, measurement_index),
                ):
                    if index >= 0:
                        model = combo.model()
                        if isinstance(model, QStandardItemModel):
                            model_item = model.item(index)
                            if model_item is not None:
                                model_item.setEnabled(False)
        self._select_combo_data(self.summary_station_combo, summary_id)
        self._select_combo_data(self.measurement_station_combo, measurement_id)

    @staticmethod
    def _select_combo_data(combo: QComboBox, value: str | None) -> None:
        index = combo.findData(value)
        combo.setCurrentIndex(max(index, 0))

    def _update_action_buttons(self, _row: int = -1) -> None:
        station = self._selected_station()
        active = station is not None and station.is_active and self._client_is_active
        self.rename_station_button.setEnabled(active)
        self.reconfirm_button.setEnabled(active)
        self.disable_station_button.setEnabled(active)
        allowed = self._client_is_active
        self.summary_station_combo.setEnabled(allowed)
        self.measurement_station_combo.setEnabled(allowed)
        self.add_station_button.setEnabled(allowed and self._worker is None)
        for checkbox in self._display_checkboxes.values():
            checkbox.setEnabled(allowed and self._hidden_items_loaded)

    def _selected_station(self) -> WeatherStationRecord | None:
        item = self.station_list.currentItem()
        if item is None:
            return None
        station_id = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(station_id, str):
            return None
        return next(
            (station for station in self._stations if station.station_id == station_id),
            None,
        )

    def _add_station(self) -> None:
        try:
            request = self._service.prepare_weather_station_preview(self.station_url_edit.text())
        except WorkLogError as error:
            QMessageBox.warning(self, "観測地点を確認できません", error.message)
            return
        self._start_confirmation(
            lambda cancel_event: self._service.fetch_weather_station_confirmation(
                request, cancel_event=cancel_event
            ),
            lambda confirmation: self._register_confirmed_station(confirmation),
        )

    def _reconfirm_station(self) -> None:
        station = self._selected_station()
        if station is None:
            return
        try:
            request = self._service.prepare_weather_station_reconfirmation(station)
        except WorkLogError as error:
            QMessageBox.warning(self, "観測項目を確認できません", error.message)
            return
        self._start_confirmation(
            lambda cancel_event: self._service.fetch_weather_station_confirmation(
                request, cancel_event=cancel_event
            ),
            lambda _confirmation: None,
            completion=lambda confirmation: self._update_confirmed_station(
                station.station_id, confirmation
            ),
        )

    def _start_confirmation(
        self,
        action: Callable[[Event], WeatherStationConfirmation],
        default_completion: Callable[[WeatherStationConfirmation], None] | None = None,
        *,
        completion: Callable[[WeatherStationConfirmation], None] | None = None,
    ) -> None:
        if self._worker is not None:
            return
        cancel_event = Event()
        self._cancel_event = cancel_event
        self._completion = default_completion if completion is None else completion
        progress = QProgressDialog("気象庁の日別値を確認しています…", "取消", 0, 0, self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.canceled.connect(self._cancel_confirmation)
        self._progress = progress
        worker = _ConfirmationWorker(lambda: action(cancel_event))
        worker.signals.finished.connect(self._finish_confirmation)
        self._worker = worker
        self._update_action_buttons()
        progress.show()
        QThreadPool.globalInstance().start(worker)

    @Slot()
    def _cancel_confirmation(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
        if self._progress is not None:
            self._progress.blockSignals(True)
            self._progress.close()
        self._completion = None

    @Slot(object, object)
    def _finish_confirmation(self, result: object, error: object) -> None:
        cancelled = self._cancel_event is not None and self._cancel_event.is_set()
        if self._progress is not None:
            self._progress.blockSignals(True)
            self._progress.close()
        self._progress = None
        self._worker = None
        self._cancel_event = None
        self._update_action_buttons()
        completion = self._completion
        self._completion = None
        if cancelled:
            return
        if isinstance(error, Exception):
            QMessageBox.warning(self, "観測地点を確認できません", str(error))
            return
        if not isinstance(result, WeatherStationConfirmation):
            QMessageBox.warning(self, "観測地点を確認できません", "確認結果が不正です。")
            return
        if completion is not None:
            completion(result)

    def _register_confirmed_station(self, confirmation: WeatherStationConfirmation) -> None:
        dialog = WeatherStationConfirmationDialog(confirmation, confirmation.station_name, self)
        if dialog.exec() != WeatherStationConfirmationDialog.DialogCode.Accepted:
            return
        try:
            self._service.register_weather_station(
                confirmation,
                dialog.display_name_edit.text(),
                dialog.excluded_fields(),
            )
        except WorkLogError as error:
            QMessageBox.warning(self, "観測地点を登録できません", error.message)
            return
        self.station_url_edit.clear()
        self._load()

    def _update_confirmed_station(
        self, station_id: str, confirmation: WeatherStationConfirmation
    ) -> None:
        dialog = WeatherStationConfirmationDialog(confirmation, confirmation.station_name, self)
        if dialog.exec() != WeatherStationConfirmationDialog.DialogCode.Accepted:
            return
        try:
            self._service.update_weather_station_observations(
                station_id, confirmation, dialog.excluded_fields()
            )
        except WorkLogError as error:
            QMessageBox.warning(self, "観測項目を更新できません", error.message)
            return
        self._load()

    def _rename_station(self) -> None:
        station = self._selected_station()
        if station is None or not station.is_active:
            return
        from PySide6.QtWidgets import QInputDialog

        name, accepted = QInputDialog.getText(
            self, "表示名の変更", "表示名", text=station.display_name
        )
        if not accepted:
            return
        try:
            self._service.update_weather_station_name(station.station_id, name)
        except WorkLogError as error:
            QMessageBox.warning(self, "表示名を変更できません", error.message)
            return
        self._load()

    def _disable_station(self) -> None:
        station = self._selected_station()
        if station is None or not station.is_active:
            return
        if (
            QMessageBox.question(
                self,
                "観測地点の無効化",
                f"「{station.display_name}」を無効化しますか？",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self._service.disable_weather_station(station.station_id)
        except WorkLogError as error:
            QMessageBox.warning(self, "観測地点を無効化できません", error.message)
            return
        self._load()

    def _save(self) -> None:
        if not self._client_is_active:
            self.accept()
            return
        summary_id = self.summary_station_combo.currentData()
        measurement_id = self.measurement_station_combo.currentData()
        if summary_id is not None and not isinstance(summary_id, str):
            QMessageBox.warning(self, "割当を確認", "天気概況の地点が不正です。")
            return
        if measurement_id is not None and not isinstance(measurement_id, str):
            QMessageBox.warning(self, "割当を確認", "気温・湿度・降水量の地点が不正です。")
            return
        try:
            self._service.save_client_weather_stations(self._client_id, summary_id, measurement_id)
        except WorkLogError as error:
            QMessageBox.warning(self, "割当を保存できません", error.message)
            return
        if self._hidden_items_loaded:
            try:
                self._service.save_client_weather_hidden_items(self._client_id, self.hidden_items())
            except WorkLogError as error:
                QMessageBox.warning(self, "表示項目を保存できません", error.message)
                return
        self.accept()
