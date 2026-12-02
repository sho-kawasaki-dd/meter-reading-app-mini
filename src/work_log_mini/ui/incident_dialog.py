from __future__ import annotations

from datetime import date, datetime, time

from PySide6.QtCore import QDate, Qt, QTime
from PySide6.QtWidgets import (
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QTimeEdit,
    QVBoxLayout,
)

from work_log_mini.core.contracts import IncidentInput, IncidentRecord, StaffRecord

_STAFF_ID_ROLE = Qt.ItemDataRole.UserRole


class IncidentEditorDialog(QDialog):
    def __init__(
        self,
        staff: list[StaffRecord],
        *,
        incident: IncidentRecord | None = None,
        business_date: date,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("個別対応事項")
        if incident is None:
            starts_at = datetime.combine(
                business_date,
                time(9, 0),
            )
            ends_at = starts_at.replace(hour=10)
            selected_ids: set[str] = set()
            content = ""
        else:
            starts_at = incident.starts_at
            ends_at = incident.ends_at
            selected_ids = {item.staff_id for item in incident.staff}
            content = incident.content
        incident_staff = (
            {item.staff_id: item for item in incident.staff} if incident is not None else {}
        )

        self.start_date_edit = self._date_edit(starts_at)
        self.start_time_edit = self._time_edit(starts_at)
        self.end_date_edit = self._date_edit(ends_at)
        self.end_time_edit = self._time_edit(ends_at)
        self.content_edit = QPlainTextEdit(content, self)
        self.content_edit.setMaximumHeight(120)
        self.staff_list = QListWidget(self)
        for member in staff:
            saved_member = incident_staff.get(member.staff_id)
            name = saved_member.staff_name if saved_member is not None else member.display_name
            item = QListWidgetItem(name, self.staff_list)
            item.setData(_STAFF_ID_ROLE, member.staff_id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if member.staff_id in selected_ids
                else Qt.CheckState.Unchecked
            )
            if not member.is_active:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                item.setText(f"{name} (無効)")

        form = QFormLayout()
        form.addRow("開始日", self.start_date_edit)
        form.addRow("開始時刻", self.start_time_edit)
        form.addRow("終了日", self.end_date_edit)
        form.addRow("終了時刻", self.end_time_edit)
        form.addRow("内容", self.content_edit)
        form.addRow("対応した担当者 (1 名以上)", self.staff_list)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "日時は業務タイムゾーンの分単位で入力します。保存担当者は画面上部で選択します。",
                self,
            )
        )
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.resize(520, 620)

    def incident_input(self) -> IncidentInput:
        return IncidentInput(
            starts_at=self._datetime(self.start_date_edit.date(), self.start_time_edit.time()),
            ends_at=self._datetime(self.end_date_edit.date(), self.end_time_edit.time()),
            content=self.content_edit.toPlainText(),
            staff_ids=tuple(
                str(self.staff_list.item(index).data(_STAFF_ID_ROLE))
                for index in range(self.staff_list.count())
                if self.staff_list.item(index).checkState() == Qt.CheckState.Checked
            ),
        )

    @staticmethod
    def _date_edit(value: datetime) -> QDateEdit:
        edit = QDateEdit(QDate(value.year, value.month, value.day))
        edit.setCalendarPopup(True)
        edit.setDisplayFormat("yyyy-MM-dd")
        edit.setDateRange(QDate(1, 1, 1), QDate(9999, 12, 31))
        return edit

    @staticmethod
    def _time_edit(value: datetime) -> QTimeEdit:
        edit = QTimeEdit(QTime(value.hour, value.minute))
        edit.setDisplayFormat("HH:mm")
        return edit

    @staticmethod
    def _datetime(selected_date: QDate, selected_time: QTime) -> datetime:
        return datetime(
            selected_date.year(),
            selected_date.month(),
            selected_date.day(),
            selected_time.hour(),
            selected_time.minute(),
        )
