from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

from shift_mini.core.month_contracts import ShiftMonthTarget
from shift_mini.core.month_snapshot import SnapshotDay

_WEEKDAYS = ("月", "火", "水", "木", "金", "土", "日")


@dataclass(frozen=True, slots=True)
class MonthDayDecoration:
    header_suffix: str
    tooltip: str
    background_color: str | None = None


class MonthPersonDayGrid(QTableWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(0, 1, parent)
        self._read_only = False
        self.setHorizontalHeaderLabels(("対象者",))
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
        self.horizontalHeader().setStretchLastSection(False)
        self.horizontalHeader().setDefaultSectionSize(86)
        self.horizontalHeader().setMinimumSectionSize(64)
        self.verticalHeader().setDefaultSectionSize(54)

    @property
    def is_read_only(self) -> bool:
        return self._read_only

    def set_read_only(self, read_only: bool) -> None:
        self._read_only = read_only
        for row in range(self.rowCount()):
            for column in range(self.columnCount()):
                item = self.item(row, column)
                if item is None:
                    continue
                flags = item.flags()
                item.setFlags(
                    flags & ~Qt.ItemFlag.ItemIsEditable
                    if read_only
                    else flags | Qt.ItemFlag.ItemIsEditable
                )

    def clear_month(self) -> None:
        self.setRowCount(0)
        self.setColumnCount(1)
        self.setHorizontalHeaderLabels(("対象者",))

    def set_month(
        self,
        targets: tuple[ShiftMonthTarget, ...],
        calendar_days: tuple[SnapshotDay, ...],
        day_type_names: dict[str, str],
        current_staff_names: dict[str, str],
        employment_ranges: dict[str, tuple[str | None, str | None]],
        cell_texts: dict[tuple[str, str], str],
        day_decorations: dict[str, MonthDayDecoration] | None = None,
    ) -> None:
        decorations = day_decorations or {}
        self.horizontalHeader().setMinimumHeight(76 if decorations else 36)
        self.setRowCount(len(targets))
        self.setColumnCount(len(calendar_days) + 1)
        self.setHorizontalHeaderItem(0, QTableWidgetItem("対象者"))
        for column, day in enumerate(calendar_days, start=1):
            day_date = date.fromisoformat(day.calendar_date)
            decoration = decorations.get(day.calendar_date)
            title = f"{day_date.day:02} ({_WEEKDAYS[day_date.weekday()]})"
            if decoration is not None and decoration.header_suffix:
                title = f"{title}\n{decoration.header_suffix}"
            header = QTableWidgetItem(title)
            header.setData(Qt.ItemDataRole.UserRole, day.calendar_date)
            details = [day_type_names.get(day.day_type_id, "日区分不明")]
            if day.is_holiday:
                details.append(day.holiday_name or "祝日")
            if decoration is not None and decoration.tooltip:
                details.append(decoration.tooltip)
            header.setToolTip("\n".join(details))
            header.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if decoration is not None and decoration.background_color is not None:
                header.setBackground(QBrush(QColor(decoration.background_color)))
            self.setHorizontalHeaderItem(column, header)

        for row, target in enumerate(targets):
            name = current_staff_names.get(target.staff_id, target.staff_name_snapshot)
            name_item = QTableWidgetItem(name)
            name_item.setData(Qt.ItemDataRole.UserRole, target.shift_month_target_id)
            name_item.setToolTip(target.notes)
            self.setItem(row, 0, name_item)
            for column, day in enumerate(calendar_days, start=1):
                employment_start, employment_end = employment_ranges[target.shift_month_target_id]
                outside_employment = (
                    employment_start is not None and day.calendar_date < employment_start
                ) or (employment_end is not None and day.calendar_date > employment_end)
                item = QTableWidgetItem(
                    "対象外"
                    if outside_employment
                    else cell_texts.get((target.shift_month_target_id, day.calendar_date), "")
                )
                item.setData(Qt.ItemDataRole.UserRole, target.shift_month_target_id)
                item.setData(Qt.ItemDataRole.UserRole + 1, day.calendar_date)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if outside_employment:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                self.setItem(row, column, item)

    def target_id_at(self, row: int) -> str | None:
        item = self.item(row, 0)
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return value if isinstance(value, str) else None

    def date_at(self, column: int) -> str | None:
        if column <= 0:
            return None
        item = self.horizontalHeaderItem(column)
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return value if isinstance(value, str) else None
