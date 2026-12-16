from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import time, timedelta
from threading import Event
from zoneinfo import ZoneInfo

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QBrush, QCloseEvent, QColor, QGuiApplication, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import (
    IncidentInput,
    IncidentRecord,
    JournalFieldInput,
    JournalFieldRecord,
    JournalMeterComparisonState,
    JournalMeterItemComparison,
    JournalMeterItemRecord,
    JournalMeterItemReviewInput,
    JournalRecord,
    JournalShiftSnapshotRecord,
    MeterImportPreviewItem,
    StaffRecord,
    WorkLogPageService,
)
from work_log_mini.core.errors import IncidentConfirmationRequired, WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField
from work_log_mini.core.mail_service import MailService
from work_log_mini.core.output_contracts import JournalExportKind
from work_log_mini.core.output_service import JournalOutputService
from work_log_mini.core.shift_contracts import (
    JournalShiftComparison,
    JournalShiftComparisonState,
    JournalShiftReviewInput,
)
from work_log_mini.core.shift_values import format_shift_snapshot
from work_log_mini.core.weather_contracts import (
    JournalWeatherComparisonState,
    JournalWeatherContext,
    JournalWeatherFetchedItem,
    JournalWeatherFetchPlan,
    JournalWeatherFetchResult,
    JournalWeatherItemComparison,
    JournalWeatherItemRecord,
    JournalWeatherItemReviewInput,
)
from work_log_mini.ui.incident_dialog import IncidentEditorDialog
from work_log_mini.ui.mail_output_dialog import MailOutputDialog
from work_log_mini.ui.output_dialog import OutputDialog, OutputDirectory, mail_status_text

logger = logging.getLogger(__name__)
_METER_ITEM_ROLE = Qt.ItemDataRole.UserRole + 5
_INCIDENT_ID_ROLE = Qt.ItemDataRole.UserRole + 6
_METER_PURPOSE = {"operational": "業務", "billing": "請求", "audit": "監査"}
_WEATHER_LABELS = {
    WeatherField.WEATHER_DAY: "天気概況 (昼)",
    WeatherField.WEATHER_NIGHT: "天気概況 (夜)",
    WeatherField.PRECIPITATION_TOTAL: "降水量の合計 (mm)",
    WeatherField.PRECIPITATION_MAX_1H: "1 時間降水量の最大 (mm)",
    WeatherField.TEMPERATURE_MAX: "最高気温 (℃)",
    WeatherField.TEMPERATURE_AVERAGE: "平均気温 (℃)",
    WeatherField.TEMPERATURE_MIN: "最低気温 (℃)",
    WeatherField.HUMIDITY_AVERAGE: "平均湿度 (%)",
    WeatherField.HUMIDITY_MINIMUM: "最低湿度 (%)",
}
_WEATHER_STATUS = {
    "blank": "空欄",
    "not_observed": "観測項目外",
    "symbol_only": "品質記号のみ",
    "unrecognized": "未対応の表記",
}
_WEATHER_QUALITY = {
    "quasi_normal": "準正常値",
    "insufficient": "資料不足値",
    "missing": "欠測",
    "missing_or_not_observed": "欠測または観測なし",
    "questionable": "疑問値",
    "no_phenomenon": "該当現象なし",
}
_WEATHER_FAILURE_REASONS = {
    "fetch_failed": "通信または取得に失敗",
    "page_invalid": "気象庁ページの構成を確認できません",
    "pending_unpublished": "対象日未掲載",
}
_ERROR_STYLE = (
    "QLabel { background: #fde7e9; color: #8a1f11; border: 1px solid #c50f1f; "
    "padding: 6px; font-weight: bold; }"
)
_ATTENTION_STYLE = (
    "QLabel { background: #fff4ce; color: #5c3c00; border: 1px solid #d39e00; "
    "padding: 6px; font-weight: bold; }"
)


class _WeatherSignals(QObject):
    finished = Signal(int, object, object)


class _WeatherWorker(QRunnable):
    def __init__(
        self,
        service: WorkLogPageService,
        plan: JournalWeatherFetchPlan,
        cancel_event: Event,
        generation: int,
        force_refresh: bool,
    ) -> None:
        super().__init__()
        self._service = service
        self._plan = plan
        self._cancel_event = cancel_event
        self._generation = generation
        self._force_refresh = force_refresh
        self.signals = _WeatherSignals()

    @Slot()
    def run(self) -> None:
        try:
            results = self._service.fetch_journal_weather(
                self._plan,
                cancel_event=self._cancel_event,
                force_refresh=self._force_refresh,
            )
            self.signals.finished.emit(self._generation, results, None)
        except Exception as error:
            self.signals.finished.emit(self._generation, None, error)


class _MeterImportDialog(QDialog):
    def __init__(
        self,
        service: WorkLogPageService,
        preview: tuple[MeterImportPreviewItem, ...],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("検針データの取込プレビュー")
        self._preview = preview
        self.items = QListWidget(self)
        self.items.setWordWrap(True)
        for index, item in enumerate(preview):
            if item.value is None:
                details = item.error or "取得失敗"
            else:
                details = service.format_meter_preview(item)
                if item.value.status.value == "検針日以外":
                    details += " (通常表示しない)"
                details += (
                    f" / 目的: {_METER_PURPOSE[str(item.purpose)]} / 期間: "
                    f"{item.value.period_start_date.isoformat()}〜"
                    f"{item.value.period_end_date.isoformat()} (終了日を除く)"
                )
            row = QListWidgetItem(f"{item.item.label}\n{details}")
            row.setData(_METER_ITEM_ROLE, index)
            row.setToolTip(details)
            if item.error is not None or item.value is None:
                row.setFlags(row.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            else:
                row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                row.setCheckState(Qt.CheckState.Checked)
            self.items.addItem(row)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, self
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("取り込む項目を選択してください。保存までは確定されません。", self))
        layout.addWidget(self.items)
        layout.addWidget(buttons)
        self.resize(800, 500)

    def selected_items(self) -> tuple[MeterImportPreviewItem, ...]:
        return tuple(
            self._preview[index]
            for index in range(self.items.count())
            if self.items.item(index).checkState() == Qt.CheckState.Checked
        )


class JournalEditorDialog(QDialog):
    def __init__(
        self,
        service: WorkLogPageService,
        journal: JournalRecord,
        *,
        client_name: str,
        client_is_active: bool,
        staff: list[StaffRecord],
        selected_staff_id: str | None,
        output_service: JournalOutputService | None = None,
        output_directory: OutputDirectory | None = None,
        mail_service: MailService | None = None,
        shift_integration_enabled: bool = False,
        shift_auto_import_enabled: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._output_service = output_service
        self._mail_service = mail_service
        self._output_directory = output_directory or OutputDirectory()
        self._journal = journal
        self._header_client_name = client_name
        self._client_is_active = client_is_active
        self._shift_integration_enabled = shift_integration_enabled
        self._shift_auto_import_enabled = shift_auto_import_enabled
        self._shift_snapshot: JournalShiftSnapshotRecord | None = None
        self._shift_staged: JournalShiftSnapshotRecord | None = None
        self._shift_remove_requested = False
        self._shift_auto_import_attempted = False
        self._shift_error: str | None = None
        self._shift_comparison: JournalShiftComparison | None = None
        self._pending_shift_reviews: list[JournalShiftReviewInput] = []
        self._meter_items: list[JournalMeterItemRecord] = []
        self._meter_baseline: list[JournalMeterItemRecord] = []
        self._meter_comparisons: dict[str, JournalMeterItemComparison] = {}
        self._pending_meter_reviews: list[JournalMeterItemReviewInput] = []
        self._baseline: dict[str, tuple[str | None, str | None]] = {}
        self._value_edits: dict[str, QLineEdit | QPlainTextEdit] = {}
        self._note_edits: dict[str, QPlainTextEdit] = {}
        self._comparison_started = False
        self._close_confirmed = False
        self._weather_items: dict[WeatherField, JournalWeatherItemRecord] = {}
        self.weather_rows: dict[WeatherField, QWidget] = {}
        self._weather_inputs: dict[WeatherField, str | None] = {}
        self._weather_baseline: dict[WeatherField, str] = {}
        self._weather_context: JournalWeatherContext | None = None
        self._weather_staged: dict[WeatherField, JournalWeatherFetchedItem] = {}
        self._weather_references: dict[WeatherField, JournalWeatherFetchedItem] = {}
        self._weather_comparisons: dict[WeatherField, JournalWeatherItemComparison] = {}
        self._pending_weather_reviews: dict[WeatherField, JournalWeatherItemReviewInput] = {}
        self._weather_errors: dict[WeatherField, str] = {}
        self._weather_generation = 0
        self._weather_cancel_event: Event | None = None
        self._weather_worker: _WeatherWorker | None = None
        self._weather_plan: JournalWeatherFetchPlan | None = None
        self._weather_job_kind = "fetch"
        self._weather_force_refresh = True
        self._weather_compare_after_fetch = False
        self._weather_availability_timer = QTimer(self)
        self._weather_availability_timer.setSingleShot(True)
        self._weather_availability_timer.timeout.connect(self._refresh_weather_context)
        self.weather_edits: dict[WeatherField, QLineEdit] = {}
        self.weather_status_labels: dict[WeatherField, QLabel] = {}
        self.weather_clear_buttons: dict[WeatherField, QPushButton] = {}
        self.weather_replace_buttons: dict[WeatherField, QPushButton] = {}
        self.weather_update_buttons: dict[WeatherField, QPushButton] = {}
        self.weather_keep_buttons: dict[WeatherField, QPushButton] = {}

        self.setWindowTitle("業務日誌編集")
        self.header_label = QLabel(self)
        self.header_label.setWordWrap(True)
        self.staff_combo = QComboBox(self)
        for item in staff:
            self.staff_combo.addItem(item.display_name, item.staff_id)
        preferred_staff_id = (
            selected_staff_id
            if selected_staff_id is not None
            else service.get_last_saved_staff_id()
        )
        self.staff_combo.setCurrentIndex(self.staff_combo.findData(preferred_staff_id))
        self.staff_reason_label = QLabel(
            "保存担当者を選択してください。保存・個別対応事項の変更に必要です。",
            self,
        )
        self.staff_reason_label.setWordWrap(True)
        self.staff_reason_label.setStyleSheet(_ERROR_STYLE)
        self.read_only_label = QLabel("無効化済みクライアントのため読み取り専用です。", self)
        self.read_only_label.setWordWrap(True)
        self.read_only_label.setStyleSheet(_ERROR_STYLE)

        self.meter_attention_label = QLabel(self)
        self.meter_attention_label.setWordWrap(True)
        self.meter_attention_label.setStyleSheet(_ATTENTION_STYLE)
        self.open_meter_tab_button = QPushButton("検針タブを開く", self)
        attention_layout = QHBoxLayout()
        attention_layout.addWidget(self.meter_attention_label, 1)
        attention_layout.addWidget(self.open_meter_tab_button)
        self.weather_attention_label = QLabel(self)
        self.weather_attention_label.setWordWrap(True)
        self.weather_attention_label.setStyleSheet(_ATTENTION_STYLE)
        self.open_weather_tab_button = QPushButton("天気タブを開く", self)
        weather_attention_layout = QHBoxLayout()
        weather_attention_layout.addWidget(self.weather_attention_label, 1)
        weather_attention_layout.addWidget(self.open_weather_tab_button)
        self.shift_attention_label = QLabel(self)
        self.shift_attention_label.setWordWrap(True)
        self.shift_attention_label.setStyleSheet(_ATTENTION_STYLE)
        self.open_shift_tab_button = QPushButton("シフトタブを開く", self)
        shift_attention_layout = QHBoxLayout()
        shift_attention_layout.addWidget(self.shift_attention_label, 1)
        shift_attention_layout.addWidget(self.open_shift_tab_button)

        self.tabs = QTabWidget(self)
        self.field_container = QWidget(self)
        self.field_form = QFormLayout(self.field_container)
        self.field_scroll = QScrollArea(self)
        self.field_scroll.setWidgetResizable(True)
        self.field_scroll.setWidget(self.field_container)
        self.tabs.addTab(self.field_scroll, "記入欄")
        self.tabs.setTabToolTip(0, "日誌の記入欄")

        self.incident_list = QListWidget(self)
        self.incident_list.setWordWrap(True)
        self.add_incident_button = QPushButton("追加", self)
        self.edit_incident_button = QPushButton("編集", self)
        self.delete_incident_button = QPushButton("削除", self)
        incident_actions = QHBoxLayout()
        incident_actions.addWidget(self.add_incident_button)
        incident_actions.addWidget(self.edit_incident_button)
        incident_actions.addWidget(self.delete_incident_button)
        incident_actions.addStretch(1)
        incident_widget = QWidget(self)
        incident_layout = QVBoxLayout(incident_widget)
        incident_layout.setContentsMargins(0, 0, 0, 0)
        incident_layout.addWidget(QLabel("選択中の業務日と重なる個別対応事項", incident_widget))
        incident_layout.addWidget(self.incident_list, 1)
        incident_layout.addLayout(incident_actions)
        self.tabs.addTab(incident_widget, "個別対応事項 (0)")
        self.tabs.setTabToolTip(1, "個別対応事項の日誌への記載・編集・削除")

        self.meter_import_button = QPushButton("検針データを取込", self)
        self.meter_recompare_button = QPushButton("再確認", self)
        self.meter_update_button = QPushButton("最新値に更新", self)
        self.meter_keep_button = QPushButton("現状維持 (確認済み)", self)
        self.meter_remove_button = QPushButton("選択項目を日誌から外す", self)
        self.meter_show_hidden = QCheckBox("検針日以外の項目を表示", self)
        self.meter_summary = QLabel(self)
        self.meter_summary.setWordWrap(True)
        self.meter_list = QListWidget(self)
        self.meter_list.setWordWrap(True)
        meter_actions = QHBoxLayout()
        for button in (
            self.meter_import_button,
            self.meter_recompare_button,
            self.meter_update_button,
            self.meter_keep_button,
            self.meter_remove_button,
        ):
            meter_actions.addWidget(button)
        meter_actions.addWidget(self.meter_show_hidden)
        meter_actions.addStretch(1)
        meter_widget = QWidget(self)
        meter_layout = QVBoxLayout(meter_widget)
        meter_layout.setContentsMargins(0, 0, 0, 0)
        meter_layout.addLayout(meter_actions)
        meter_layout.addWidget(self.meter_summary)
        meter_layout.addWidget(self.meter_list, 1)
        self._meter_tab_index = self.tabs.addTab(meter_widget, "検針データ (0)")
        self.tabs.setTabToolTip(
            self._meter_tab_index,
            "「!」は要確認、「●」は未保存の変更があることを示します。",
        )

        weather_widget = QWidget(self)
        weather_layout = QVBoxLayout(weather_widget)
        self.weather_fetch_button = QPushButton("天気を取得", weather_widget)
        self.weather_recompare_button = QPushButton("再確認", weather_widget)
        self.weather_cancel_button = QPushButton("取得を取り消す", weather_widget)
        self.weather_fetch_status = QLabel(weather_widget)
        self.weather_fetch_status.setWordWrap(True)
        self.weather_fetch_status.setTextFormat(Qt.TextFormat.PlainText)
        fetch_actions = QHBoxLayout()
        fetch_actions.addWidget(self.weather_fetch_button)
        fetch_actions.addWidget(self.weather_recompare_button)
        fetch_actions.addWidget(self.weather_cancel_button)
        fetch_actions.addStretch(1)
        weather_layout.addLayout(fetch_actions)
        weather_layout.addWidget(self.weather_fetch_status)
        timezone = service.business_timezone_name()
        if timezone != "Asia/Tokyo":
            timezone_label = QLabel(
                f"業務タイムゾーンは {timezone} です。気象庁の日付は業務日を使用します。",
                weather_widget,
            )
            timezone_label.setWordWrap(True)
            weather_layout.addWidget(timezone_label)
        weather_form = QFormLayout()
        self._weather_form = weather_form
        for field, label in _WEATHER_LABELS.items():
            row_widget = QWidget(weather_widget)
            row = QVBoxLayout(row_widget)
            row.setContentsMargins(0, 0, 0, 0)
            status = QLabel(row_widget)
            status.setWordWrap(True)
            status.setTextFormat(Qt.TextFormat.PlainText)
            edit = QLineEdit(row_widget)
            edit.setPlaceholderText("手入力")
            edit.setAccessibleName(label)
            clear_button = QPushButton("手入力値を消去", row_widget)
            replace_button = QPushButton("現在の割当地点で取得し直す", row_widget)
            update_button = QPushButton("最新値に更新", row_widget)
            keep_button = QPushButton("現状維持 (確認済み)", row_widget)
            actions = QHBoxLayout()
            actions.addWidget(edit, 1)
            actions.addWidget(clear_button)
            row.addWidget(status)
            row.addLayout(actions)
            row.addWidget(replace_button)
            review_actions = QHBoxLayout()
            review_actions.addWidget(update_button)
            review_actions.addWidget(keep_button)
            review_actions.addStretch(1)
            row.addLayout(review_actions)
            weather_form.addRow(label, row_widget)
            self.weather_rows[field] = row_widget
            self.weather_edits[field] = edit
            self.weather_status_labels[field] = status
            self.weather_clear_buttons[field] = clear_button
            self.weather_replace_buttons[field] = replace_button
            self.weather_update_buttons[field] = update_button
            self.weather_keep_buttons[field] = keep_button
            edit.textChanged.connect(
                lambda text, item_id=field: self._weather_text_changed(item_id, text)
            )
            clear_button.clicked.connect(
                lambda _checked=False, item_id=field: self._clear_weather(item_id)
            )
            replace_button.clicked.connect(
                lambda _checked=False, item_id=field: self._start_weather_fetch((item_id,))
            )
            update_button.clicked.connect(
                lambda _checked=False, item_id=field: self._update_weather_item(item_id)
            )
            keep_button.clicked.connect(
                lambda _checked=False, item_id=field: self._keep_weather_item(item_id)
            )
        weather_layout.addLayout(weather_form)
        weather_layout.addStretch(1)
        weather_scroll = QScrollArea(self)
        weather_scroll.setWidgetResizable(True)
        weather_scroll.setWidget(weather_widget)
        self._weather_tab_index = self.tabs.addTab(weather_scroll, "天気")

        shift_widget = QWidget(self)
        shift_layout = QVBoxLayout(shift_widget)
        shift_actions = QHBoxLayout()
        self.shift_import_button = QPushButton("シフトを取込", shift_widget)
        self.shift_recompare_button = QPushButton("再確認", shift_widget)
        self.shift_update_button = QPushButton("最新値に更新", shift_widget)
        self.shift_keep_button = QPushButton("現状維持 (確認済み)", shift_widget)
        self.shift_remove_button = QPushButton("シフトを日誌から外す", shift_widget)
        for button in (
            self.shift_import_button,
            self.shift_recompare_button,
            self.shift_update_button,
            self.shift_keep_button,
            self.shift_remove_button,
        ):
            shift_actions.addWidget(button)
        shift_actions.addStretch(1)
        self.shift_status_label = QLabel(shift_widget)
        self.shift_status_label.setWordWrap(True)
        self.shift_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.shift_snapshot_title_label = QLabel("日誌の写し", shift_widget)
        self.shift_latest_title_label = QLabel("シフトの最新値", shift_widget)
        self.shift_value_label = QLabel(shift_widget)
        self.shift_value_label.setWordWrap(True)
        self.shift_value_label.setTextFormat(Qt.TextFormat.PlainText)
        self.shift_latest_value_label = QLabel(shift_widget)
        self.shift_latest_value_label.setWordWrap(True)
        self.shift_latest_value_label.setTextFormat(Qt.TextFormat.PlainText)
        shift_values_layout = QHBoxLayout()
        snapshot_layout = QVBoxLayout()
        snapshot_layout.addWidget(self.shift_snapshot_title_label)
        snapshot_layout.addWidget(self.shift_value_label)
        latest_layout = QVBoxLayout()
        latest_layout.addWidget(self.shift_latest_title_label)
        latest_layout.addWidget(self.shift_latest_value_label)
        shift_values_layout.addLayout(snapshot_layout)
        shift_values_layout.addLayout(latest_layout)
        shift_layout.addLayout(shift_actions)
        shift_layout.addWidget(self.shift_status_label)
        shift_layout.addLayout(shift_values_layout)
        shift_layout.addStretch(1)
        self._shift_tab_index = self.tabs.addTab(shift_widget, "シフト")

        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        self.save_button = QPushButton("保存", self)
        self.html_output_button = QPushButton("HTML 出力", self)
        self.pdf_output_button = QPushButton("PDF 出力", self)
        self.mail_output_button = QPushButton("メール送付", self)
        self.mail_output_button.setVisible(mail_service is not None)
        self.close_button = QPushButton("閉じる", self)
        footer = QHBoxLayout()
        footer.addWidget(self.status_label, 1)
        footer.addWidget(self.save_button)
        footer.addWidget(self.html_output_button)
        footer.addWidget(self.pdf_output_button)
        footer.addWidget(self.mail_output_button)
        footer.addWidget(self.close_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.header_label)
        staff_row = QHBoxLayout()
        staff_row.addWidget(QLabel("保存担当者", self))
        staff_row.addWidget(self.staff_combo)
        staff_row.addStretch(1)
        layout.addLayout(staff_row)
        layout.addWidget(self.staff_reason_label)
        layout.addWidget(self.read_only_label)
        layout.addLayout(attention_layout)
        layout.addLayout(weather_attention_layout)
        layout.addLayout(shift_attention_layout)
        layout.addWidget(self.tabs, 1)
        layout.addLayout(footer)

        self.staff_combo.currentIndexChanged.connect(self._refresh_state)
        self.open_meter_tab_button.clicked.connect(
            lambda: self.tabs.setCurrentIndex(self._meter_tab_index)
        )
        self.open_weather_tab_button.clicked.connect(
            lambda: self.tabs.setCurrentIndex(self._weather_tab_index)
        )
        self.open_shift_tab_button.clicked.connect(
            lambda: self.tabs.setCurrentIndex(self._shift_tab_index)
        )
        self.save_button.clicked.connect(self.save_changes)
        self.html_output_button.clicked.connect(lambda: self._output("daily_html"))
        self.pdf_output_button.clicked.connect(lambda: self._output("daily_pdf"))
        self.mail_output_button.clicked.connect(self._mail_output)
        self.weather_fetch_button.clicked.connect(lambda: self._start_weather_fetch())
        self.weather_recompare_button.clicked.connect(
            lambda: self._start_weather_comparison(force_refresh=True)
        )
        self.weather_cancel_button.clicked.connect(self._cancel_weather_fetch)
        self.shift_import_button.clicked.connect(self._import_shift)
        self.shift_recompare_button.clicked.connect(self._recompare_shift_snapshot)
        self.shift_update_button.clicked.connect(self._update_shift_snapshot)
        self.shift_keep_button.clicked.connect(self._keep_shift_snapshot)
        self.shift_remove_button.clicked.connect(self._remove_shift)
        self.close_button.clicked.connect(self.reject)
        self.add_incident_button.clicked.connect(self._add_incident)
        self.edit_incident_button.clicked.connect(self._edit_incident)
        self.delete_incident_button.clicked.connect(self._delete_incident)
        self.incident_list.currentRowChanged.connect(self._incident_selection_changed)
        self.incident_list.itemDoubleClicked.connect(self._incident_double_clicked)
        self.meter_import_button.clicked.connect(self._import_meter)
        self.meter_recompare_button.clicked.connect(self._recompare_meter_items)
        self.meter_update_button.clicked.connect(self._update_meter_item)
        self.meter_keep_button.clicked.connect(self._keep_meter_item)
        self.meter_remove_button.clicked.connect(self._remove_meter_item)
        self.meter_show_hidden.toggled.connect(self._render_meter_items)
        self.meter_list.currentRowChanged.connect(self._refresh_meter_actions)
        self._load_journal(journal, compare=False)
        self._resize_to_available_screen()
        self._center_on_parent()

    def selected_staff_id(self) -> str | None:
        value = self.staff_combo.currentData()
        return value if isinstance(value, str) else None

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._weather_context is not None:
            self._refresh_weather_context()
        if not self._comparison_started:
            self._comparison_started = True
            self._recompare_meter_items()
            if (
                self._client_is_active
                and self._weather_context is not None
                and self._weather_context.available
            ):
                self._start_weather_fetch(
                    force_refresh=False,
                    compare_after=True,
                    include_manual_references=True,
                )
            elif self._weather_context is not None and self._weather_context.available:
                self._start_weather_comparison(force_refresh=False)
            if (
                self._shift_integration_enabled
                and self._shift_snapshot is not None
                and self._shift_staged is None
            ):
                self._recompare_shift_snapshot()

    def reject(self) -> None:
        if self._confirm_close():
            self._cancel_weather_fetch()
            self._weather_availability_timer.stop()
            self._close_confirmed = True
            super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._close_confirmed or self._confirm_close():
            self._cancel_weather_fetch()
            self._weather_availability_timer.stop()
            self._close_confirmed = True
            event.accept()
        else:
            event.ignore()

    def has_unsaved_changes(self) -> bool:
        return (
            any(
                self._current_field_value(field_id) != values
                for field_id, values in self._baseline.items()
            )
            or self._meter_items != self._meter_baseline
            or bool(self._pending_meter_reviews)
            or bool(self._weather_inputs)
            or bool(self._weather_staged)
            or bool(self._pending_weather_reviews)
            or self._shift_staged is not None
            or self._shift_remove_requested
            or bool(self._pending_shift_reviews)
        )

    def save_changes(self) -> bool:
        if self._weather_cancel_event is not None:
            return False
        if not self.has_unsaved_changes():
            return True
        staff_id = self.selected_staff_id()
        if not self._client_is_active:
            self._show_work_log_error(
                "保存できません", WorkLogError("無効化済みクライアントは編集できません。")
            )
            return False
        if staff_id is None:
            self._show_work_log_error(
                "保存できません", WorkLogError("保存担当者を選択してください。")
            )
            return False
        try:
            self._service.set_last_saved_staff_id(staff_id)
            fields = [
                JournalFieldInput(
                    field_id,
                    self._editor_text(self._value_edits[field_id]) or None,
                    self._editor_text(self._note_edits[field_id]) or None,
                )
                for field_id in self._value_edits
            ]
            journal = self._service.save_journal(
                self._journal.journal_id,
                fields,
                staff_id,
                self._meter_items,
                self._pending_meter_reviews,
                self._weather_inputs,
                tuple(self._weather_staged.values()),
                tuple(self._pending_weather_reviews.values()),
                self._shift_staged,
                self._shift_remove_requested,
                tuple(self._pending_shift_reviews),
            )
        except WorkLogError as error:
            self._show_work_log_error("保存できません", error)
            return False
        except Exception:
            logger.exception("業務日誌を保存できませんでした")
            QMessageBox.critical(self, "保存できません", "業務日誌の保存に失敗しました。")
            self.status_label.setText("業務日誌の保存に失敗しました。入力内容は保持されています。")
            return False

        try:
            compared = self._load_journal(journal, compare=True)
        except WorkLogError as error:
            self._show_work_log_error("日誌を再表示できません", error)
            self.status_label.setText(
                f"版 {journal.revision} は保存されました。再表示に失敗しました: {error.message}"
            )
            return False
        except Exception:
            logger.exception("保存後の日誌を再表示できませんでした")
            QMessageBox.critical(
                self,
                "日誌を再表示できません",
                "日誌は保存されましたが、再表示に失敗しました。入力内容を保持しています。",
            )
            self.status_label.setText(
                f"版 {journal.revision} は保存されましたが、再表示に失敗しました。"
            )
            return False
        if compared:
            self.status_label.setText(f"版 {journal.revision} を保存しました。")
        else:
            comparison_status = self.status_label.text()
            self.status_label.setText(
                f"版 {journal.revision} は保存されました。{comparison_status}"
            )
        self._refresh_state()
        return True

    def _load_journal(self, journal: JournalRecord, *, compare: bool) -> bool:
        meter_items = self._service.get_journal_meter_items(journal.journal_id)
        weather_items = self._service.get_journal_weather_items(journal.journal_id)
        hidden_weather_items = self._service.get_journal_weather_hidden_items(journal.journal_id)
        self._journal = journal
        self._update_journal_header()
        self.read_only_label.setVisible(not self._client_is_active)
        self.staff_reason_label.setVisible(self.selected_staff_id() is None)
        self._clear_field_widgets()
        self.field_form.addRow(
            QLabel("値・備考はどちらも提出物に出力されます。", self.field_container)
        )
        for field in journal.fields:
            self._add_journal_field(field, self._client_is_active)
        self._baseline = {field.field_id: (field.value, field.note) for field in journal.fields}
        self._meter_items = meter_items
        self._meter_baseline = list(self._meter_items)
        self._pending_meter_reviews.clear()
        self._meter_comparisons.clear()
        self._weather_items = {item.item_id: item for item in weather_items}
        for field, row_widget in self.weather_rows.items():
            self._weather_form.setRowVisible(row_widget, field not in hidden_weather_items)
        self._weather_inputs.clear()
        self._weather_staged.clear()
        self._weather_references.clear()
        self._weather_comparisons.clear()
        self._pending_weather_reviews.clear()
        self._weather_errors.clear()
        self._shift_snapshot = self._service.get_journal_shift_snapshot(journal.journal_id)
        self._shift_staged = None
        self._shift_remove_requested = False
        self._shift_error = None
        self._shift_comparison = None
        self._pending_shift_reviews.clear()
        if (
            not self._shift_auto_import_attempted
            and self._shift_integration_enabled
            and self._shift_auto_import_enabled
            and self._client_is_active
            and self._shift_snapshot is None
            and not self._service.is_journal_shift_auto_import_opted_out(journal.journal_id)
        ):
            self._shift_auto_import_attempted = True
            self._fetch_shift_snapshot()
        self._render_shift_snapshot()
        try:
            self._weather_context = self._service.get_journal_weather_context(journal.journal_id)
        except WorkLogError as error:
            self._weather_context = None
            self.weather_fetch_status.setText(f"天気の設定を確認できません: {error.message}")
        self._load_weather_items()
        self._schedule_weather_availability()
        self._render_meter_items()
        self._refresh_incident_list()
        compared = True
        if compare:
            compared = self._recompare_meter_items()
            if (
                self._shift_integration_enabled
                and self._shift_snapshot is not None
                and not self._recompare_shift_snapshot()
            ):
                compared = False
        self._refresh_state()
        return compared

    def _fetch_shift_snapshot(self) -> None:
        self._shift_comparison = None
        self._shift_error = None
        try:
            self._shift_staged = self._service.fetch_journal_shift_snapshot(
                self._journal.journal_id
            )
            self._shift_remove_requested = False
            self._shift_error = None
            self._shift_comparison = None
            self._pending_shift_reviews.clear()
        except WorkLogError as error:
            self._shift_error = error.message
        except Exception:
            logger.exception("シフトを取得できませんでした")
            self._shift_error = "シフトの取得に失敗しました。"
        if self._shift_snapshot is not None and self._shift_error is not None:
            self._shift_comparison = JournalShiftComparison(
                self._shift_snapshot,
                JournalShiftComparisonState.RETRIEVAL_FAILED,
                None,
                self._shift_error,
                False,
            )
        self._render_shift_snapshot()
        self._refresh_state()

    def _import_shift(self) -> None:
        if not self._shift_integration_enabled or not self._client_is_active:
            return
        self._fetch_shift_snapshot()

    def _remove_shift(self) -> None:
        if (
            not self._shift_integration_enabled
            or not self._client_is_active
            or (self._shift_snapshot is None and self._shift_staged is None)
        ):
            return
        self._shift_staged = None
        self._shift_remove_requested = True
        self._shift_error = None
        self._shift_comparison = None
        self._pending_shift_reviews.clear()
        self._render_shift_snapshot()
        self._refresh_state()

    def _recompare_shift_snapshot(self) -> bool:
        if (
            not self._shift_integration_enabled
            or self._shift_snapshot is None
            or self._shift_staged is not None
            or self._shift_remove_requested
        ):
            return False
        try:
            self._shift_comparison = self._service.recompare_journal_shift_snapshot(
                self._journal.journal_id
            )
            self._shift_error = None
        except WorkLogError as error:
            self._shift_comparison = JournalShiftComparison(
                self._shift_snapshot,
                JournalShiftComparisonState.RETRIEVAL_FAILED,
                None,
                error.message,
                False,
            )
        except Exception:
            logger.exception("シフトの差分を再確認できませんでした")
            self._shift_comparison = JournalShiftComparison(
                self._shift_snapshot,
                JournalShiftComparisonState.RETRIEVAL_FAILED,
                None,
                "シフトの再確認に失敗しました。",
                False,
            )
        self._render_shift_snapshot()
        self._refresh_state()
        return self._shift_comparison.state is not JournalShiftComparisonState.RETRIEVAL_FAILED

    def _update_shift_snapshot(self) -> None:
        comparison = self._shift_comparison
        if not self._client_is_active or comparison is None:
            return
        try:
            snapshot, review = self._service.stage_latest_shift_snapshot(
                self._journal.journal_id, comparison
            )
            self._shift_staged = snapshot
            self._shift_remove_requested = False
            self._pending_shift_reviews = [review]
            self._shift_comparison = None
            self._render_shift_snapshot()
            self._refresh_state()
            self.status_label.setText("最新値を編集画面に反映しました。日誌を保存してください。")
        except WorkLogError as error:
            self._show_work_log_error("更新できません", error)
        except Exception:
            logger.exception("シフトを最新値に更新できませんでした")
            QMessageBox.critical(self, "更新できません", "シフトの最新値への更新に失敗しました。")

    def _keep_shift_snapshot(self) -> None:
        comparison = self._shift_comparison
        staff_id = self.selected_staff_id()
        if not self._client_is_active or comparison is None or staff_id is None:
            return
        try:
            self._service.keep_journal_shift_snapshot(
                self._journal.journal_id, comparison, staff_id
            )
            if self._recompare_shift_snapshot():
                self.status_label.setText("現状維持を確認済みとして記録しました。")
        except WorkLogError as error:
            self._show_work_log_error("確認できません", error)
        except Exception:
            logger.exception("シフトの確認を記録できませんでした")
            QMessageBox.critical(self, "確認できません", "シフトの確認記録を保存できませんでした。")

    def _render_shift_snapshot(self) -> None:
        snapshot = self._shift_staged or self._shift_snapshot
        if self._shift_remove_requested:
            self.shift_value_label.setText("保存すると日誌からシフト写しを外します。")
        elif snapshot is None:
            self.shift_value_label.setText("日誌にシフト写しはありません。")
        else:
            self.shift_value_label.setText(format_shift_snapshot(snapshot.value_json))
        self.shift_snapshot_title_label.setText(
            "日誌の写し (未保存)" if self._shift_staged is not None else "日誌の写し"
        )

        messages: list[str] = []
        if snapshot is not None:
            messages.append(
                "確定シフトの写し" if snapshot.status == "confirmed" else "シフト未確定の写し"
            )
        comparison = self._shift_comparison
        if comparison is not None:
            if comparison.state is JournalShiftComparisonState.RETRIEVAL_FAILED:
                messages.append(f"取得失敗: {comparison.error or '比較できませんでした。'}")
                self.shift_latest_value_label.setText(
                    f"取得できません: {comparison.error or 'シフトの最新値を取得できません。'}"
                )
            elif comparison.latest_snapshot is not None:
                messages.append(
                    "差分あり (確認済み)"
                    if comparison.state is JournalShiftComparisonState.CHANGED
                    and comparison.confirmed
                    else "差分あり (要確認)"
                    if comparison.state is JournalShiftComparisonState.CHANGED
                    else "一致"
                )
                self.shift_latest_value_label.setText(
                    format_shift_snapshot(comparison.latest_snapshot.value_json)
                )
        elif not self._shift_integration_enabled:
            self.shift_latest_value_label.setText("シフト連携が無効なため再比較できません。")
        elif self._shift_staged is not None:
            self.shift_latest_value_label.setText(
                format_shift_snapshot(self._shift_staged.value_json)
            )
        elif snapshot is not None:
            self.shift_latest_value_label.setText("再確認して最新値を取得してください。")
        else:
            self.shift_latest_value_label.setText("最新値はありません。")
        if self._service.is_journal_shift_auto_import_opted_out(self._journal.journal_id):
            messages.append("自動取込を停止中")
        if self._shift_error is not None:
            messages.append(f"取得失敗: {self._shift_error} 「シフトを取込」で再取得できます。")
        self.shift_status_label.setText(" / ".join(messages))
        show_tab = self._shift_integration_enabled or snapshot is not None
        self.tabs.setTabVisible(self._shift_tab_index, show_tab)
        can_edit = self._client_is_active and self._shift_integration_enabled
        self.shift_import_button.setEnabled(can_edit)
        self.shift_remove_button.setEnabled(
            can_edit and (snapshot is not None or self._shift_staged is not None)
        )
        self._refresh_shift_actions()

    def _refresh_shift_actions(self) -> None:
        comparison = self._shift_comparison
        can_review = bool(
            self._client_is_active
            and comparison is not None
            and comparison.state is JournalShiftComparisonState.CHANGED
            and not comparison.confirmed
            and comparison.latest_snapshot is not None
            and self._shift_staged is None
            and not self._shift_remove_requested
        )
        self.shift_recompare_button.setEnabled(
            self._shift_integration_enabled
            and self._shift_snapshot is not None
            and self._shift_staged is None
            and not self._shift_remove_requested
        )
        self.shift_update_button.setEnabled(can_review)
        self.shift_keep_button.setEnabled(can_review and self.selected_staff_id() is not None)

    def _update_journal_header(self) -> None:
        journal = self._journal
        output_status = ""
        mail_status = ""
        if self._output_service is not None:
            try:
                latest, newer = self._output_service.latest_pdf(journal.journal_id)
                if latest is None:
                    output_status = "\nPDF: 未出力"
                else:
                    kind = "日次" if latest.export_type == "daily_pdf" else "月次"
                    output_status = (
                        f"\n最後の PDF: {kind} v{latest.revision} ({latest.exported_at} UTC)"
                    )
                    if newer:
                        output_status += "　より新しい版あり"
            except WorkLogError as error:
                output_status = f"\n出力状況を確認できません: {error.message}"
            except Exception:
                logger.error("日誌の出力状況を確認できませんでした")
                output_status = "\n出力状況を確認できません"
                QMessageBox.critical(
                    self, "出力状況を確認できません", "出力状況の確認に失敗しました。"
                )
        if self._mail_service is not None:
            try:
                status = self._mail_service.dispatch_status(journal.journal_id, journal.revision)
                mail_status = f"\nメール: {mail_status_text(status)}"
            except WorkLogError as error:
                mail_status = f"\n送付状況を確認できません: {error.message}"
            except Exception:
                logger.error("日誌の送付状況を確認できませんでした")
                mail_status = "\n送付状況を確認できません"
                QMessageBox.critical(
                    self, "送付状況を確認できません", "送付状況の確認に失敗しました。"
                )
        self.header_label.setText(
            f"{self.windowTitle()}　{journal.business_date.isoformat()}　版 {journal.revision}\n"
            f"クライアント: {self._header_client_name}　最終変更: {journal.updated_by_name} "
            f"({journal.updated_at} UTC){output_status}{mail_status}"
        )

    def _output(self, kind: JournalExportKind) -> None:
        if self._output_service is None or self._weather_cancel_event is not None:
            return
        if self.has_unsaved_changes():
            QMessageBox.warning(self, "出力できません", "未保存の変更を先に保存してください。")
            return
        staff_id = self.selected_staff_id()
        if staff_id is None:
            QMessageBox.warning(self, "出力できません", "出力担当者を選択してください。")
            return
        dialog = OutputDialog(
            self._output_service,
            self._journal.client_id,
            self._journal.business_date,
            kind,
            staff_id,
            self._output_directory,
            self,
        )
        dialog.exec()
        self._update_journal_header()

    def _mail_output(self) -> None:
        if self._mail_service is None or self._output_service is None:
            return
        if self.has_unsaved_changes():
            QMessageBox.warning(self, "送付できません", "未保存の変更を先に保存してください。")
            return
        staff_id = self.selected_staff_id()
        if staff_id is None:
            QMessageBox.warning(self, "送付できません", "送付担当者を選択してください。")
            return
        try:
            preparation = self._mail_service.prepare(
                self._journal.client_id, self._journal.business_date, staff_id
            )
            dialog = MailOutputDialog(self._mail_service, self._output_service, preparation, self)
            dialog.exec()
            self._update_journal_header()
        except WorkLogError as error:
            self._show_work_log_error("送付できません", error)
        except Exception:
            logger.error("メール送付の準備に失敗しました")
            QMessageBox.critical(self, "送付できません", "メール送付の準備に失敗しました。")

    def _load_weather_items(self) -> None:
        self._weather_baseline.clear()
        for field in WeatherField:
            saved_item = self._weather_items.get(field)
            item = saved_item
            staged = self._weather_staged.get(field)
            baseline = ""
            status_text = "未取得"
            context = self._weather_context
            station = (
                None
                if context is None
                else context.summary_station
                if field in {WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT}
                else context.measurement_station
            )
            if staged is not None:
                item = JournalWeatherItemRecord(
                    field,
                    "fetched",
                    json.dumps(
                        {
                            "status": staged.value.status.value,
                            "value": staged.value.value,
                            "quality": (
                                None if staged.value.quality is None else staged.value.quality.value
                            ),
                            "raw": staged.value.raw,
                        },
                        ensure_ascii=False,
                    ),
                    staged.station.station_id,
                    staged.station.jma_station_name,
                )
            if item is not None:
                try:
                    value: object = json.loads(item.value_json)
                except ValueError as error:
                    raise WorkLogError("日誌の天気データが不正です。") from error
                if not isinstance(value, dict):
                    raise WorkLogError("日誌の天気データが不正です。")
                raw_value: object = value.get("value")
                status: object = value.get("status")
                quality: object = value.get("quality")
                raw: object = value.get("raw")
                if (
                    not isinstance(status, str)
                    or (raw_value is not None and not isinstance(raw_value, str))
                    or not isinstance(raw, str)
                ):
                    raise WorkLogError("日誌の天気データが不正です。")
                if quality is not None and (
                    not isinstance(quality, str) or quality not in _WEATHER_QUALITY
                ):
                    raise WorkLogError("日誌の天気の品質記号が不正です。")
                if status == "value" and isinstance(raw_value, str):
                    display_value = raw_value
                elif status in _WEATHER_STATUS and raw_value is None:
                    display_value = _WEATHER_STATUS[status]
                else:
                    raise WorkLogError("日誌の天気の状態が不正です。")
                if item.source == "manual" and status == "value":
                    baseline = display_value
                    status_text = "手入力"
                elif item.source == "fetched":
                    status_text = f"取得済み: {display_value} / 地点: {item.jma_station_name}"
                    if quality is not None:
                        status_text += f" / {_WEATHER_QUALITY[quality]} (表記: {raw})"
                    elif status == "unrecognized":
                        status_text += f" / 表記: {raw}"
                    if staged is not None:
                        status_text += " (未保存)"
                    if station is not None and station.station_id != item.station_id:
                        status_text += f" / 現在の割当地点: {station.display_name}"
                    elif context is None:
                        status_text += " / 天気設定を確認できません"
                    elif station is None:
                        status_text += " / 現在の地点割当なし"
                else:
                    raise WorkLogError("日誌の天気の出所が不正です。")
            if staged is not None and saved_item is not None and saved_item.source == "manual":
                saved_value: object = json.loads(saved_item.value_json)
                if (
                    not isinstance(saved_value, dict)
                    or saved_value.get("status") != "value"
                    or not isinstance(saved_value.get("value"), str)
                ):
                    raise WorkLogError("日誌の手入力天気データが不正です。")
                baseline = saved_value["value"]
            elif station is None:
                status_text += " / 観測地点が割り当てられていません"
            elif field not in station.observed_fields:
                status_text += f" / {station.display_name} では観測項目外"
            elif context is not None:
                role = (
                    "summary"
                    if field in {WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT}
                    else "measurement"
                )
                attempt = next(
                    (entry for entry in context.attempts if entry.station_role == role), None
                )
                if attempt is not None:
                    state = (
                        "取得待ち (対象日未掲載)"
                        if attempt.result == "pending_unpublished"
                        else "取得失敗"
                    )
                    reason = _WEATHER_FAILURE_REASONS.get(attempt.reason_code, attempt.reason_code)
                    status_text = (
                        f"{state}: {reason} ({attempt.attempted_at} UTC)。"
                        "時間をおいて再取得するか、手入力してください。"
                    )
            comparison = self._weather_comparisons.get(field)
            if comparison is not None:
                if comparison.state is JournalWeatherComparisonState.RETRIEVAL_FAILED:
                    status_text += f" / 比較取得失敗: {comparison.error}"
                elif comparison.state is JournalWeatherComparisonState.CHANGED:
                    status_text += (
                        " / 差分あり (確認済み)" if comparison.confirmed else " / 差分あり"
                    )
                else:
                    status_text += " / 一致"
                if comparison.latest_value_json is not None:
                    latest = self._weather_value_description(comparison.latest_value_json)
                    status_text += f" / 最新値: {latest}"
            reference = self._weather_references.get(field)
            if item is not None and item.source == "manual" and reference is not None:
                status_text += " / 気象庁の最新値: " + self._weather_value_description(
                    self._weather_item_value_json(reference)
                )
            if context is not None and not context.available:
                available = context.available_at.astimezone(
                    ZoneInfo(self._service.business_timezone_name())
                ).strftime("%m/%d %H:%M")
                status_text += (
                    " / 取得可能時刻前のため比較保留"
                    if item is not None and item.source == "fetched"
                    else f" / {available} 以降に取得できます"
                )
            if field in self._weather_errors:
                status_text += f" / {self._weather_errors[field]}"
            self._weather_baseline[field] = baseline
            edit = self.weather_edits[field]
            edit.blockSignals(True)
            edit.setText(
                (self._weather_inputs[field] or "") if field in self._weather_inputs else baseline
            )
            edit.blockSignals(False)
            self.weather_status_labels[field].setText(status_text)

    @staticmethod
    def _weather_item_value_json(item: JournalWeatherFetchedItem) -> str:
        return json.dumps(
            {
                "status": item.value.status.value,
                "value": item.value.value,
                "quality": None if item.value.quality is None else item.value.quality.value,
                "raw": item.value.raw,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @staticmethod
    def _weather_value_description(value_json: str) -> str:
        value: object = json.loads(value_json)
        if not isinstance(value, dict):
            raise WorkLogError("日誌の天気データが不正です。")
        status = value.get("status")
        raw_value = value.get("value")
        quality = value.get("quality")
        raw = value.get("raw")
        if not isinstance(status, str) or not isinstance(raw, str):
            raise WorkLogError("日誌の天気データが不正です。")
        if status == "value" and isinstance(raw_value, str):
            display = raw_value
        elif status in _WEATHER_STATUS and raw_value is None:
            display = _WEATHER_STATUS[status]
        else:
            raise WorkLogError("日誌の天気の状態が不正です。")
        if quality is not None:
            if not isinstance(quality, str) or quality not in _WEATHER_QUALITY:
                raise WorkLogError("日誌の天気の品質記号が不正です。")
            display += f" / {_WEATHER_QUALITY[quality]} (表記: {raw})"
        elif status == "unrecognized":
            display += f" (表記: {raw})"
        return display

    def _weather_text_changed(self, field: WeatherField, text: str) -> None:
        removed_stage = text and self._weather_staged.pop(field, None) is not None
        self._pending_weather_reviews.pop(field, None)
        baseline = self._weather_baseline[field]
        if text == baseline:
            self._weather_inputs.pop(field, None)
        elif not text:
            self._weather_inputs[field] = None
        else:
            self._weather_inputs[field] = text
        if removed_stage:
            self._load_weather_items()
        self._refresh_state()

    def _update_weather_item(self, field: WeatherField) -> None:
        comparison = self._weather_comparisons.get(field)
        if (
            not self._client_is_active
            or comparison is None
            or comparison.latest_item is None
            or comparison.latest_comparison_hash is None
            or comparison.item.comparison_hash is None
            or comparison.state is not JournalWeatherComparisonState.CHANGED
            or comparison.confirmed
        ):
            return
        self._weather_staged[field] = comparison.latest_item
        self._pending_weather_reviews[field] = JournalWeatherItemReviewInput(
            field,
            "updated",
            JournalWeatherComparisonState.CHANGED.value,
            comparison.item.comparison_hash,
            comparison.latest_comparison_hash,
        )
        self._load_weather_items()
        self._refresh_state()
        self.status_label.setText("最新値を編集画面に反映しました。日誌を保存してください。")

    def _keep_weather_item(self, field: WeatherField) -> None:
        comparison = self._weather_comparisons.get(field)
        staff_id = self.selected_staff_id()
        if (
            not self._client_is_active
            or comparison is None
            or staff_id is None
            or comparison.state is not JournalWeatherComparisonState.CHANGED
            or comparison.confirmed
        ):
            return
        try:
            self._service.keep_journal_weather_item(self._journal.journal_id, comparison, staff_id)
            self._weather_comparisons[field] = replace(comparison, confirmed=True)
            self._load_weather_items()
            self._refresh_state()
            self.status_label.setText("現状維持を確認済みとして記録しました。")
        except WorkLogError as error:
            self._show_work_log_error("確認できません", error)
        except Exception:
            logger.exception("天気の確認を記録できませんでした")
            QMessageBox.critical(self, "確認できません", "天気の確認記録を保存できませんでした。")

    def _clear_weather(self, field: WeatherField) -> None:
        self.weather_edits[field].clear()

    def _refresh_weather_actions(self) -> None:
        context = self._weather_context
        busy = self._weather_cancel_event is not None
        can_fetch = (
            self._client_is_active and not busy and context is not None and context.available
        )
        self.weather_fetch_button.setEnabled(bool(can_fetch))
        self.weather_recompare_button.setEnabled(
            not busy
            and context is not None
            and context.available
            and any(item.source == "fetched" for item in self._weather_items.values())
        )
        self.weather_cancel_button.setEnabled(busy)
        for field, edit in self.weather_edits.items():
            edit.setEnabled(self._client_is_active and not busy)
            self.weather_clear_buttons[field].setEnabled(
                self._client_is_active and not busy and bool(edit.text())
            )
            station = (
                None
                if context is None
                else context.summary_station
                if field in {WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT}
                else context.measurement_station
            )
            item = self._weather_items.get(field)
            button = self.weather_replace_buttons[field]
            button.setText(
                "気象庁の値で置換"
                if item is not None and item.source == "manual"
                else "現在の割当地点で取得し直す"
            )
            button.setEnabled(
                bool(
                    can_fetch
                    and station is not None
                    and item is not None
                    and field not in self._weather_inputs
                )
            )
            comparison = self._weather_comparisons.get(field)
            can_review = bool(
                self._client_is_active
                and not busy
                and comparison is not None
                and comparison.state is JournalWeatherComparisonState.CHANGED
                and not comparison.confirmed
                and comparison.latest_item is not None
                and field not in self._weather_inputs
                and field not in self._weather_staged
            )
            self.weather_update_buttons[field].setEnabled(can_review)
            self.weather_keep_buttons[field].setEnabled(
                can_review and self.selected_staff_id() is not None
            )
            self.weather_update_buttons[field].setVisible(can_review)
            self.weather_keep_buttons[field].setVisible(can_review)

    def _schedule_weather_availability(self) -> None:
        self._weather_availability_timer.stop()
        context = self._weather_context
        if self.isVisible() and context is not None and not context.available:
            self._weather_availability_timer.start(min(context.available_in_ms, 2_147_483_647))

    def _refresh_weather_context(self) -> None:
        try:
            self._weather_context = self._service.get_journal_weather_context(
                self._journal.journal_id
            )
        except WorkLogError as error:
            self._weather_context = None
            self.weather_fetch_status.setText(f"天気の設定を確認できません: {error.message}")
        except Exception:
            self._weather_context = None
            logger.exception("天気の設定を確認できませんでした")
            self.weather_fetch_status.setText("天気の設定を確認できませんでした。")
            QMessageBox.critical(self, "天気を取得できません", "天気の設定を確認できませんでした。")
        self._load_weather_items()
        self._refresh_state()
        self._schedule_weather_availability()

    def _start_weather_fetch(
        self,
        fields: tuple[WeatherField, ...] | None = None,
        *,
        force_refresh: bool = True,
        compare_after: bool = False,
        include_manual_references: bool = True,
    ) -> None:
        if not self._client_is_active or self._weather_cancel_event is not None:
            return
        try:
            plan = self._service.prepare_journal_weather_fetch(
                self._journal.journal_id,
                fields,
                include_manual_references=include_manual_references,
            )
        except WorkLogError as error:
            self.weather_fetch_status.setText(f"天気を取得できません: {error.message}")
            self._refresh_state()
            return
        except Exception:
            logger.exception("天気の取得対象を確認できませんでした")
            self.weather_fetch_status.setText("天気の取得対象を確認できませんでした。")
            QMessageBox.critical(self, "天気を取得できません", "天気の取得に失敗しました。")
            return
        if not plan.targets:
            self.weather_fetch_status.setText("取得対象の未入力項目または観測地点がありません。")
            if compare_after:
                self._start_weather_comparison(force_refresh=False)
            return
        self._weather_compare_after_fetch = compare_after
        self._start_weather_job(plan, "fetch", force_refresh)

    def _start_weather_comparison(self, *, force_refresh: bool) -> None:
        if self._weather_cancel_event is not None:
            return
        try:
            plan = self._service.prepare_journal_weather_comparison(self._journal.journal_id)
        except WorkLogError as error:
            self.weather_fetch_status.setText(f"天気を再確認できません: {error.message}")
            self._refresh_state()
            return
        except Exception:
            logger.exception("天気の比較対象を確認できませんでした")
            self.weather_fetch_status.setText("天気の比較対象を確認できませんでした。")
            QMessageBox.critical(self, "天気を再確認できません", "天気の再確認に失敗しました。")
            return
        if not plan.targets:
            self._weather_comparisons.clear()
            self._load_weather_items()
            self.weather_fetch_status.setText(
                "比較対象の取得済み天気がありません。"
                if self._weather_context is not None and self._weather_context.available
                else "取得可能時刻前のため比較を保留しています。"
            )
            self._refresh_state()
            return
        self._start_weather_job(plan, "compare", force_refresh)

    def _start_weather_job(
        self, plan: JournalWeatherFetchPlan, kind: str, force_refresh: bool
    ) -> None:
        self._weather_generation += 1
        self._weather_plan = plan
        self._weather_cancel_event = Event()
        self._weather_job_kind = kind
        self._weather_force_refresh = force_refresh
        worker = _WeatherWorker(
            self._service,
            plan,
            self._weather_cancel_event,
            self._weather_generation,
            force_refresh,
        )
        self._weather_worker = worker
        worker.signals.finished.connect(self._weather_fetch_finished)
        self.weather_fetch_status.setText(
            "天気を再確認しています。" if kind == "compare" else "天気を取得しています。"
        )
        self._refresh_state()
        QThreadPool.globalInstance().start(worker)

    def _cancel_weather_fetch(self) -> None:
        if self._weather_cancel_event is None:
            return
        self._weather_cancel_event.set()
        self._weather_generation += 1
        self._weather_cancel_event = None
        self._weather_plan = None
        self._weather_worker = None
        self._weather_compare_after_fetch = False
        self.weather_fetch_status.setText("天気の取得を取り消しました。")
        self._refresh_state()

    @Slot(int, object, object)
    def _weather_fetch_finished(self, generation: int, results: object, error: object) -> None:
        if generation != self._weather_generation or self._weather_plan is None:
            return
        plan = self._weather_plan
        kind = self._weather_job_kind
        self._weather_cancel_event = None
        self._weather_plan = None
        self._weather_worker = None
        try:
            if error is not None:
                if isinstance(error, WorkLogError):
                    raise error
                raise RuntimeError("天気の取得中に予期しないエラーが発生しました。") from (
                    error if isinstance(error, BaseException) else None
                )
            if not isinstance(results, tuple) or not all(
                isinstance(result, JournalWeatherFetchResult) for result in results
            ):
                raise WorkLogError("天気の取得結果が不正です。")
            if kind == "compare":
                comparisons = self._service.complete_journal_weather_comparison(plan, results)
                self._weather_comparisons = {item.item.item_id: item for item in comparisons}
                self.weather_fetch_status.setText("天気の再確認が完了しました。")
            else:
                staged = self._service.stage_journal_weather(plan, results)
                self._weather_context = self._service.get_journal_weather_context(plan.journal_id)
                for result in results:
                    for field in result.target.fields:
                        self._weather_errors.pop(field, None)
                        if result.error is not None:
                            self._weather_errors[field] = f"取得失敗: {result.error}"
                        elif (
                            result.page is not None
                            and result.page.day_result(plan.business_date.day).record is None
                        ):
                            self._weather_errors[field] = "取得待ち (対象日未掲載)"
                for item in staged:
                    if item.item_id in self._weather_inputs:
                        continue
                    if (
                        item.previous_item is not None
                        and item.previous_item.source == "manual"
                        and not item.allow_replacement
                    ):
                        self._weather_references[item.item_id] = item
                    else:
                        self._weather_staged[item.item_id] = item
                self.weather_fetch_status.setText(
                    "取得した値は保存するまで確定しません。"
                    if self._weather_staged
                    else "天気の取得が完了しました。"
                )
                self._schedule_weather_availability()
            self._load_weather_items()
        except WorkLogError as exc:
            self.weather_fetch_status.setText(
                f"天気を{'再確認' if kind == 'compare' else '取得'}できません: {exc.message}"
            )
        except Exception:
            logger.exception("天気を取得できませんでした")
            self.weather_fetch_status.setText(
                f"天気の{'再確認' if kind == 'compare' else '取得'}に失敗しました。"
            )
            QMessageBox.critical(
                self,
                f"天気を{'再確認' if kind == 'compare' else '取得'}できません",
                f"天気の{'再確認' if kind == 'compare' else '取得'}に失敗しました。",
            )
        compare_after = self._weather_compare_after_fetch and kind == "fetch"
        self._weather_compare_after_fetch = False
        if compare_after:
            self._start_weather_comparison(force_refresh=False)
        self._refresh_state()

    def _refresh_incident_list(self) -> bool:
        try:
            incidents = self._service.list_incidents(
                self._journal.client_id, self._journal.business_date
            )
        except WorkLogError as error:
            self.status_label.setText(error.message)
            return False
        except Exception:
            logger.exception("個別対応事項を読み込めませんでした")
            self.status_label.setText("個別対応事項の読み込みに失敗しました。")
            return False

        self.incident_list.clear()
        selected_date = self._journal.business_date
        for incident in incidents:
            labels: list[str] = []
            if incident.starts_at.date() < selected_date:
                labels.append("前日から継続")
            if incident.ends_at.date() > selected_date and (
                incident.ends_at.date() > selected_date + timedelta(days=1)
                or incident.ends_at.time() != time.min
            ):
                labels.append("翌日へ継続")
            date_label = f"{incident.starts_at:%Y-%m-%d %H:%M} ～ {incident.ends_at:%Y-%m-%d %H:%M}"
            continuation = f" ({'、'.join(labels)})" if labels else ""
            staff_names = "、".join(item.staff_name for item in incident.staff)
            row = QListWidgetItem(
                f"{date_label}{continuation}　{incident.content}　担当: {staff_names}"
            )
            row.setData(_INCIDENT_ID_ROLE, incident.incident_id)
            self.incident_list.addItem(row)
        self.tabs.setTabText(1, f"個別対応事項 ({len(incidents)})")
        self._refresh_incident_actions()
        return True

    def _refresh_incident_actions(self) -> None:
        can_change = self._client_is_active and self.selected_staff_id() is not None
        self.add_incident_button.setEnabled(can_change)
        can_edit = can_change and self.incident_list.currentItem() is not None
        self.edit_incident_button.setEnabled(can_edit)
        self.delete_incident_button.setEnabled(can_edit)

    def _incident_selection_changed(self, _row: int) -> None:
        self._refresh_incident_actions()

    def _incident_double_clicked(self, item: QListWidgetItem) -> None:
        self.incident_list.setCurrentItem(item)
        self._edit_incident()

    def _add_incident(self) -> None:
        if not self._client_is_active or self.selected_staff_id() is None:
            return
        try:
            dialog = IncidentEditorDialog(
                self._service.list_incident_staff(),
                business_date=self._journal.business_date,
                max_photo_count=self._service.get_max_photo_count(),
                parent=self,
            )
            if dialog.exec() == IncidentEditorDialog.DialogCode.Accepted:
                self._save_incident(dialog.incident_input())
        except WorkLogError as error:
            QMessageBox.warning(self, "個別対応事項を開けません", error.message)
        except Exception:
            logger.exception("個別対応事項を開けませんでした")
            QMessageBox.critical(
                self, "個別対応事項を開けません", "個別対応事項の画面を開けませんでした。"
            )

    def _edit_incident(self) -> None:
        row = self.incident_list.currentItem()
        if row is None or not self._client_is_active or self.selected_staff_id() is None:
            return
        incident_id = row.data(_INCIDENT_ID_ROLE)
        if not isinstance(incident_id, str):
            return
        try:
            incident = next(
                (
                    value
                    for value in self._service.list_incidents(
                        self._journal.client_id, self._journal.business_date
                    )
                    if value.incident_id == incident_id
                ),
                None,
            )
            if incident is None:
                self.status_label.setText(
                    "個別対応事項が見つかりません。画面を再読み込みしてください。"
                )
                return
            dialog = IncidentEditorDialog(
                self._service.list_incident_staff(),
                incident=incident,
                business_date=self._journal.business_date,
                max_photo_count=self._service.get_max_photo_count(),
                parent=self,
            )
            if dialog.exec() == IncidentEditorDialog.DialogCode.Accepted:
                self._save_incident(dialog.incident_input(), incident_id=incident_id)
        except WorkLogError as error:
            QMessageBox.warning(self, "個別対応事項を開けません", error.message)
        except Exception:
            logger.exception("個別対応事項を開けませんでした")
            QMessageBox.critical(
                self, "個別対応事項を開けません", "個別対応事項の画面を開けませんでした。"
            )

    def _save_incident(self, incident: IncidentInput, *, incident_id: str | None = None) -> None:
        staff_id = self.selected_staff_id()
        if not self._client_is_active or staff_id is None:
            return
        try:
            self._service.set_last_saved_staff_id(staff_id)
            saved = self._save_incident_with_confirmation(
                incident, staff_id, incident_id=incident_id
            )
            if saved is not None:
                self._refresh_after_incident_change("個別対応事項を保存しました。")
        except WorkLogError as error:
            QMessageBox.warning(self, "保存できません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("個別対応事項を保存できませんでした")
            QMessageBox.critical(self, "保存できません", "個別対応事項の保存に失敗しました。")

    def _save_incident_with_confirmation(
        self,
        incident: IncidentInput,
        staff_id: str,
        *,
        incident_id: str | None,
    ) -> IncidentRecord | None:
        def save(*, confirmed: bool = False) -> IncidentRecord:
            if incident_id is None:
                return self._service.create_incident(
                    self._journal.client_id,
                    incident,
                    staff_id,
                    confirm_long_duration=confirmed,
                )
            return self._service.update_incident(
                incident_id,
                incident,
                staff_id,
                confirm_long_duration=confirmed,
            )

        try:
            return save()
        except IncidentConfirmationRequired as error:
            answer = QMessageBox.question(
                self,
                "期間の確認",
                error.message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return None
            return save(confirmed=True)

    def _delete_incident(self) -> None:
        row = self.incident_list.currentItem()
        staff_id = self.selected_staff_id()
        if row is None or not self._client_is_active or staff_id is None:
            return
        incident_id = row.data(_INCIDENT_ID_ROLE)
        if not isinstance(incident_id, str):
            return
        try:
            incident = next(
                (
                    value
                    for value in self._service.list_incidents(
                        self._journal.client_id, self._journal.business_date
                    )
                    if value.incident_id == incident_id
                ),
                None,
            )
            if incident is None:
                self.status_label.setText(
                    "個別対応事項が見つかりません。画面を再読み込みしてください。"
                )
                return
        except WorkLogError as error:
            QMessageBox.warning(self, "削除できません", error.message)
            return
        except Exception:
            logger.exception("個別対応事項を確認できませんでした")
            QMessageBox.critical(self, "削除できません", "削除対象の確認に失敗しました。")
            return

        answer = QMessageBox.question(
            self,
            "個別対応事項の削除",
            "選択した個別対応事項を削除しますか？関連写真 "
            f"{len(incident.photos)} 枚も削除されます。"
            "関連する日誌の内容が変わる場合、版数も更新されます。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._service.set_last_saved_staff_id(staff_id)
            self._service.delete_incident(incident_id, staff_id)
            self._refresh_after_incident_change("個別対応事項を削除しました。")
        except WorkLogError as error:
            QMessageBox.warning(self, "削除できません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("個別対応事項を削除できませんでした")
            QMessageBox.critical(self, "削除できません", "個別対応事項の削除に失敗しました。")

    def _refresh_after_incident_change(self, success_message: str) -> None:
        try:
            latest = self._service.get_journal(self._journal.client_id, self._journal.business_date)
            if latest is None:
                raise WorkLogError("日誌が見つかりません。画面を再読み込みしてください。")
        except WorkLogError as error:
            QMessageBox.warning(
                self,
                "日誌情報を更新できません",
                f"個別対応事項は変更されましたが、日誌情報の再取得に失敗しました: {error.message}",
            )
            self.status_label.setText("個別対応事項は変更されましたが、日誌情報を更新できません。")
            return
        except Exception:
            logger.exception("個別対応事項の変更後に日誌情報を再取得できませんでした")
            QMessageBox.critical(
                self,
                "日誌情報を更新できません",
                "個別対応事項は変更されましたが、日誌情報の再取得に失敗しました。",
            )
            self.status_label.setText("個別対応事項は変更されましたが、日誌情報を更新できません。")
            return

        self._journal = replace(
            self._journal,
            revision=latest.revision,
            content_hash=latest.content_hash,
            updated_at=latest.updated_at,
            updated_by_name=latest.updated_by_name,
        )
        self._update_journal_header()
        self._refresh_state()
        if self._refresh_incident_list():
            if self.has_unsaved_changes():
                self.status_label.setText(f"{success_message} 日誌には未保存の変更があります。")
            else:
                self.status_label.setText(success_message)

    def _resize_to_available_screen(self) -> None:
        width, height = 1000, 760
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            width = min(width, int(available.width() * 0.9))
            height = min(height, int(available.height() * 0.9))
        self.resize(width, height)

    def _center_on_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        frame = self.frameGeometry()
        frame.moveCenter(parent.frameGeometry().center())
        frame.moveLeft(
            max(available.left(), min(frame.left(), available.right() - frame.width() + 1))
        )
        frame.moveTop(
            max(available.top(), min(frame.top(), available.bottom() - frame.height() + 1))
        )
        self.move(frame.topLeft())

    def _refresh_state(self, _index: int = -1) -> None:
        del _index
        has_staff = self.selected_staff_id() is not None
        self.staff_reason_label.setVisible(not has_staff)
        self.save_button.setEnabled(
            self._client_is_active
            and has_staff
            and self._weather_cancel_event is None
            and self.has_unsaved_changes()
        )
        can_output = self._output_service is not None and self._weather_cancel_event is None
        self.html_output_button.setEnabled(can_output)
        self.pdf_output_button.setEnabled(can_output)
        self.mail_output_button.setEnabled(
            can_output and self._mail_service is not None and self._client_is_active
        )
        self._update_tab_labels()
        self._refresh_meter_actions()
        self._refresh_incident_actions()
        self._refresh_weather_actions()
        self._refresh_shift_actions()
        self._close_confirmed = False
        has_unsaved_changes = self.has_unsaved_changes()
        if has_unsaved_changes:
            self.status_label.setText("未保存の変更があります。")
        elif not self.status_label.text() or self.status_label.text().startswith(
            ("変更", "未保存")
        ):
            self.status_label.setText("変更はありません。")

    def _update_tab_labels(self) -> None:
        field_dirty = any(
            self._current_field_value(field_id) != value
            for field_id, value in self._baseline.items()
        )
        self.tabs.setTabText(0, "記入欄 ●" if field_dirty else "記入欄")
        self.tabs.setTabText(1, f"個別対応事項 ({self.incident_list.count()})")
        attention_count = sum(self._requires_attention(item) for item in self._meter_items)
        has_meter_changes = self._meter_items != self._meter_baseline or bool(
            self._pending_meter_reviews
        )
        marker = (" !" if attention_count else "") + (" ●" if has_meter_changes else "")
        self.tabs.setTabText(
            self._meter_tab_index, f"検針データ ({len(self._meter_items)}){marker}"
        )
        weather_attention_count = sum(
            comparison.state is JournalWeatherComparisonState.RETRIEVAL_FAILED
            or (
                comparison.state is JournalWeatherComparisonState.CHANGED
                and not comparison.confirmed
            )
            for comparison in self._weather_comparisons.values()
        )
        weather_dirty = bool(
            self._weather_inputs or self._weather_staged or self._pending_weather_reviews
        )
        weather_marker = (" !" if weather_attention_count else "") + (" ●" if weather_dirty else "")
        self.tabs.setTabText(
            self._weather_tab_index,
            f"天気{weather_marker}",
        )
        comparison = self._shift_comparison
        shift_attention = self._shift_error is not None or (
            comparison is not None
            and (
                comparison.state is JournalShiftComparisonState.RETRIEVAL_FAILED
                or (
                    comparison.state is JournalShiftComparisonState.CHANGED
                    and not comparison.confirmed
                )
            )
        )
        shift_dirty = (
            self._shift_staged is not None
            or self._shift_remove_requested
            or bool(self._pending_shift_reviews)
        )
        shift_marker = (" !" if shift_attention else "") + (" ●" if shift_dirty else "")
        self.tabs.setTabText(self._shift_tab_index, f"シフト{shift_marker}")
        self.meter_attention_label.setText(
            f"検針データに要確認の項目が {attention_count} 件あります。内容を確認してください。"
        )
        self.meter_attention_label.setVisible(attention_count > 0)
        self.open_meter_tab_button.setVisible(attention_count > 0)
        self.weather_attention_label.setText(
            f"天気に要確認の項目が {weather_attention_count} 件あります。内容を確認してください。"
        )
        self.weather_attention_label.setVisible(weather_attention_count > 0)
        self.open_weather_tab_button.setVisible(weather_attention_count > 0)
        self.shift_attention_label.setText(
            "シフトに要確認の内容があります。内容を確認してください。"
        )
        self.shift_attention_label.setVisible(shift_attention)
        self.open_shift_tab_button.setVisible(shift_attention)

    def _requires_attention(self, item: JournalMeterItemRecord) -> bool:
        comparison = self._meter_comparisons.get(item.journal_meter_item_id)
        if comparison is None:
            return False
        return (
            comparison.permission_revoked
            or comparison.state
            in {
                JournalMeterComparisonState.SOURCE_MISSING,
                JournalMeterComparisonState.RETRIEVAL_FAILED,
            }
            or (
                comparison.state is JournalMeterComparisonState.CHANGED and not comparison.confirmed
            )
        )

    def _add_journal_field(self, field: JournalFieldRecord, editable: bool) -> None:
        if field.input_type == "text":
            value_edit: QLineEdit | QPlainTextEdit = QPlainTextEdit(
                field.value or "", self.field_container
            )
            value_edit.setMaximumHeight(90)
            value_edit.textChanged.connect(self._refresh_state)
        else:
            value_edit = QLineEdit(field.value or "", self.field_container)
            value_edit.textChanged.connect(self._refresh_state)
        note_edit = QPlainTextEdit(field.note or "", self.field_container)
        note_edit.setMaximumHeight(70)
        note_edit.textChanged.connect(self._refresh_state)
        value_edit.setReadOnly(not editable)
        note_edit.setReadOnly(not editable)
        value_label = f"{field.label} ({self._input_type_name(field.input_type)})"
        self.field_form.addRow(value_label, value_edit)
        self.field_form.addRow("備考 (提出対象)", note_edit)
        self._value_edits[field.field_id] = value_edit
        self._note_edits[field.field_id] = note_edit

    def _clear_field_widgets(self) -> None:
        while self.field_form.rowCount():
            self.field_form.removeRow(0)
        self._value_edits.clear()
        self._note_edits.clear()

    def _current_field_value(self, field_id: str) -> tuple[str | None, str | None]:
        return (
            self._editor_text(self._value_edits[field_id]) or None,
            self._editor_text(self._note_edits[field_id]) or None,
        )

    @staticmethod
    def _editor_text(editor: QLineEdit | QPlainTextEdit) -> str:
        return editor.text() if isinstance(editor, QLineEdit) else editor.toPlainText()

    @staticmethod
    def _input_type_name(input_type: str) -> str:
        return {"time": "時刻", "text": "テキスト", "number": "数値"}.get(input_type, input_type)

    def _render_meter_items(self, _checked: bool = False) -> None:
        del _checked
        self.meter_list.clear()
        hidden_count = 0
        try:
            for item in self._meter_items:
                value: dict[str, object] = json.loads(item.value_json)
                is_hidden = value.get("status") == "検針日以外"
                hidden_count += int(is_hidden)
                comparison = self._meter_comparisons.get(item.journal_meter_item_id)
                needs_attention = self._requires_attention(item)
                has_note = comparison is not None and (
                    comparison.state is not JournalMeterComparisonState.MATCH
                    or comparison.confirmed
                    or comparison.permission_revoked
                    or comparison.detail is not None
                )
                if is_hidden and not self.meter_show_hidden.isChecked() and not has_note:
                    continue
                details = self._service.format_meter_item(item.value_json, item.value_kind)
                lines = [details]
                if comparison is not None:
                    state = comparison.state.value
                    if comparison.confirmed:
                        state += " (確認済み)"
                    lines.append(f"比較: {state}")
                    if comparison.detail:
                        lines.append(comparison.detail)
                    if comparison.error:
                        lines.append(comparison.error)
                    if comparison.permission_revoked:
                        lines.append("検針の提出許可が取り消されています。")
                    if (
                        comparison.state is not JournalMeterComparisonState.MATCH
                        and comparison.latest_value_json is not None
                    ):
                        latest = self._service.format_meter_item(
                            comparison.latest_value_json, item.value_kind
                        )
                        lines.append(f"最新値: {latest}")
                row = QListWidgetItem(
                    (f"⚠ 要確認　{item.label}" if needs_attention else item.label)
                    + f" / {_METER_PURPOSE[item.purpose]} / "
                    f"{item.period_start_date}〜{item.period_end_date} (終了日を除く)\n"
                    + "\n".join(lines)
                )
                if needs_attention:
                    row.setBackground(QBrush(QColor("#fff4ce")))
                    row.setForeground(QBrush(QColor("#5c3c00")))
                    font = row.font()
                    font.setBold(True)
                    row.setFont(font)
                row.setData(_METER_ITEM_ROLE, item.journal_meter_item_id)
                row.setToolTip("\n".join(lines))
                self.meter_list.addItem(row)
        except (ValueError, KeyError, TypeError):
            logger.exception("検針データの写しを表示できませんでした")
            QMessageBox.critical(self, "表示できません", "検針データの写しを表示できません。")
            return
        self.meter_summary.setText(f"検針日以外: {hidden_count} 件")
        self._refresh_state()

    def _recompare_meter_items(self) -> bool:
        try:
            comparisons = self._service.recompare_journal_meter_items(self._journal.journal_id)
            self._meter_comparisons = {
                item.item.journal_meter_item_id: item for item in comparisons
            }
        except WorkLogError as error:
            self._meter_comparisons.clear()
            self.status_label.setText(error.message)
            self._render_meter_items()
            return False
        except Exception:
            logger.exception("検針データを再確認できませんでした")
            self._meter_comparisons.clear()
            self.status_label.setText("検針データの再確認に失敗しました。")
            self._render_meter_items()
            return False
        self._render_meter_items()
        return True

    def _refresh_meter_actions(self, _row: int = -1) -> None:
        del _row
        row = self.meter_list.currentItem()
        item_id = row.data(_METER_ITEM_ROLE) if row is not None else None
        comparison = self._meter_comparisons.get(item_id) if isinstance(item_id, str) else None
        busy = self._weather_cancel_event is not None
        editable = self._client_is_active and not busy
        has_staff = self.selected_staff_id() is not None
        self.meter_import_button.setEnabled(editable)
        self.meter_remove_button.setEnabled(editable and row is not None)
        self.meter_recompare_button.setEnabled(not busy and bool(self._meter_items))
        self.meter_update_button.setEnabled(
            editable and comparison is not None and comparison.can_update
        )
        self.meter_keep_button.setEnabled(
            editable
            and has_staff
            and comparison is not None
            and comparison.state is not JournalMeterComparisonState.RETRIEVAL_FAILED
            and comparison.state is not JournalMeterComparisonState.MATCH
            and not comparison.confirmed
        )

    def _update_meter_item(self) -> None:
        if not self._client_is_active:
            return
        row = self.meter_list.currentItem()
        item_id = row.data(_METER_ITEM_ROLE) if row is not None else None
        comparison = self._meter_comparisons.get(item_id) if isinstance(item_id, str) else None
        if comparison is None:
            return
        try:
            latest, review = self._service.stage_latest_meter_item(
                self._journal.journal_id, comparison
            )
            self._meter_items = [
                latest if item.journal_meter_item_id == latest.journal_meter_item_id else item
                for item in self._meter_items
            ]
            self._pending_meter_reviews = [
                item
                for item in self._pending_meter_reviews
                if item.journal_meter_item_id != review.journal_meter_item_id
            ]
            self._pending_meter_reviews.append(review)
            self._render_meter_items()
            self.status_label.setText("最新値を編集画面に反映しました。日誌を保存してください。")
        except WorkLogError as error:
            self._show_work_log_error("更新できません", error)
        except Exception:
            logger.exception("検針データを最新値に更新できませんでした")
            QMessageBox.critical(self, "更新できません", "最新値への更新に失敗しました。")

    def _keep_meter_item(self) -> None:
        if not self._client_is_active:
            return
        row = self.meter_list.currentItem()
        item_id = row.data(_METER_ITEM_ROLE) if row is not None else None
        comparison = self._meter_comparisons.get(item_id) if isinstance(item_id, str) else None
        staff_id = self.selected_staff_id()
        if comparison is None or staff_id is None:
            return
        try:
            self._service.keep_journal_meter_item(self._journal.journal_id, comparison, staff_id)
            self._recompare_meter_items()
            self.status_label.setText("現状維持を確認済みとして記録しました。")
        except WorkLogError as error:
            self._show_work_log_error("確認できません", error)
        except Exception:
            logger.exception("検針データの確認を記録できませんでした")
            QMessageBox.critical(self, "確認できません", "確認記録の保存に失敗しました。")

    def _import_meter(self) -> None:
        if not self._client_is_active:
            return
        try:
            preview = self._service.preview_meter_import(self._journal.journal_id)
            dialog = _MeterImportDialog(self._service, preview, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            self._meter_items = self._service.merge_meter_import(
                self._journal.journal_id, self._meter_items, dialog.selected_items()
            )
            current_hashes = {
                item.journal_meter_item_id: item.comparison_hash for item in self._meter_items
            }
            self._pending_meter_reviews = [
                review
                for review in self._pending_meter_reviews
                if current_hashes.get(review.journal_meter_item_id) == review.reviewed_latest_hash
            ]
            self._render_meter_items()
            self.status_label.setText(
                "検針データを編集画面に反映しました。日誌を保存してください。"
            )
        except WorkLogError as error:
            self._show_work_log_error("取込できません", error)
        except Exception:
            logger.exception("検針データを取り込めませんでした")
            QMessageBox.critical(self, "取込できません", "検針データの取込に失敗しました。")

    def _remove_meter_item(self) -> None:
        if not self._client_is_active:
            return
        row = self.meter_list.currentItem()
        if row is None:
            return
        item_id = row.data(_METER_ITEM_ROLE)
        self._meter_items = [
            item for item in self._meter_items if item.journal_meter_item_id != item_id
        ]
        self._pending_meter_reviews = [
            review
            for review in self._pending_meter_reviews
            if review.journal_meter_item_id != item_id
        ]
        self._render_meter_items()
        self.status_label.setText("検針項目を日誌から外しました。日誌を保存してください。")

    def _confirm_close(self) -> bool:
        if not self.has_unsaved_changes():
            return True
        answer = QMessageBox.question(
            self,
            "未保存の変更",
            "変更を保存しますか？\n「破棄」を選ぶと編集内容は失われます。",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self.save_changes()
        return answer == QMessageBox.StandardButton.Discard

    def _show_work_log_error(self, title: str, error: WorkLogError) -> None:
        QMessageBox.warning(self, title, error.message)
        self.status_label.setText(error.message)
