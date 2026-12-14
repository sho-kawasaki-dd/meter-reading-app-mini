from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from shift_mini.core.export_contracts import ExportFormat
from shift_mini.core.export_service import ShiftExportService
from shift_mini.core.month_contracts import ShiftMonth
from shift_mini.core.service import ShiftService

logger = logging.getLogger(__name__)


class ShiftExportDialog(QDialog):
    def __init__(
        self,
        service: ShiftService,
        exporter: ShiftExportService,
        month: ShiftMonth,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._exporter = exporter
        self._month = month
        self.setWindowTitle("シフト表の出力")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.target_combo = QComboBox(self)
        self._add_targets()
        self.format_combo = QComboBox(self)
        self.format_combo.addItem("CSV", "csv")
        self.format_combo.addItem("Excel ブック (.xlsx)", "xlsx")
        self.format_combo.addItem("PDF", "pdf")
        self.staff_combo = QComboBox(self)
        self._load_staff()
        form.addRow("出力対象", self.target_combo)
        form.addRow("形式", self.format_combo)
        form.addRow("出力者", self.staff_combo)
        layout.addLayout(form)
        layout.addWidget(QLabel("この月の出力履歴", self))
        self.history_table = QTableWidget(0, 7, self)
        self.history_table.setHorizontalHeaderLabels(
            ("種類", "版", "形式", "出力日時 (UTC)", "出力者", "ファイル名", "SHA-256")
        )
        self.history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.history_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.history_table)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        self.save_button = QPushButton("保存して履歴に記録", self)
        buttons.addButton(self.save_button, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.rejected.connect(self.reject)
        self.save_button.clicked.connect(self._save)
        layout.addWidget(buttons)
        self._load_history()

    def _add_targets(self) -> None:
        confirmations = self._service.confirmations
        if confirmations is None:
            raise RuntimeError("確定版の出力情報がありません。")
        if self._month.status in {"confirmed", "revising"}:
            for entry in confirmations.version_history(self._month.shift_month_id):
                suffix = (
                    " (最新版)"
                    if entry.version == confirmations.latest_version(self._month.shift_month_id)
                    else ""
                )
                self.target_combo.addItem(
                    f"確定版 版 {entry.version}{suffix}",
                    f"version:{entry.version}",
                )
        if self._month.status in {"drafting", "revising"}:
            version = (
                confirmations.latest_version(self._month.shift_month_id)
                if self._month.status == "revising"
                else None
            )
            text = f"案・未確定 (版 {version} の変更案)" if version is not None else "案・未確定"
            self.target_combo.addItem(text, "draft")
            self.target_combo.setCurrentIndex(self.target_combo.count() - 1)

    def _load_staff(self) -> None:
        last_staff_id = self._service.get_last_confirmation_staff_id()
        for item in self._service.list_staff():
            self.staff_combo.addItem(item.display_name, item.staff_id)
            if item.staff_id == last_staff_id:
                self.staff_combo.setCurrentIndex(self.staff_combo.count() - 1)

    def _load_history(self) -> None:
        try:
            history = self._exporter.history(self._month.shift_month_id)
        except Exception:
            logger.exception("シフト出力履歴を読み込めませんでした。")
            self.status_label.setText("出力履歴を読み込めませんでした。")
            return
        self.history_table.setRowCount(len(history))
        for row, item in enumerate(history):
            values = (
                "確定版" if item.export_kind == "confirmed" else "案",
                "" if item.version is None else str(item.version),
                item.format,
                item.exported_at,
                item.exported_by_name_snapshot,
                item.file_name,
                item.file_sha256,
            )
            for column, value in enumerate(values):
                self.history_table.setItem(row, column, QTableWidgetItem(value))

    def _save(self) -> None:
        selected_target = self.target_combo.currentData()
        selected_format = self.format_combo.currentData()
        staff_id = self.staff_combo.currentData()
        if not isinstance(selected_target, str) or not isinstance(selected_format, str):
            QMessageBox.warning(self, "出力できません", "出力対象と形式を選択してください。")
            return
        if not isinstance(staff_id, str):
            QMessageBox.warning(self, "出力できません", "有効な出力者を選択してください。")
            return
        version = (
            None
            if selected_target == "draft"
            else int(selected_target.removeprefix("version:"))
            if selected_target.startswith("version:")
            else -1
        )
        if version == -1:
            QMessageBox.warning(self, "出力できません", "出力対象が不正です。")
            return
        if selected_format == "csv":
            export_format: ExportFormat = "csv"
        elif selected_format == "xlsx":
            export_format = "xlsx"
        elif selected_format == "pdf":
            export_format = "pdf"
        else:
            QMessageBox.warning(self, "出力できません", "出力形式が不正です。")
            return
        try:
            initial_name = self._exporter.default_filename(
                self._month.shift_month_id, version, export_format
            )
            filter_text = {
                "csv": "CSV ファイル (*.csv)",
                "xlsx": "Excel ブック (*.xlsx)",
                "pdf": "PDF ファイル (*.pdf)",
            }[export_format]
            file_name, _ = QFileDialog.getSaveFileName(
                self, "シフト表の保存先", initial_name, filter_text
            )
            if not file_name:
                return
            destination = Path(file_name)
            if destination.suffix.casefold() != f".{export_format}":
                destination = destination.with_suffix(f".{export_format}")
            document = self._exporter.prepare(
                self._month.shift_month_id,
                version=version,
                exported_by_staff_id=staff_id,
            )
            if export_format in {"xlsx", "pdf"}:
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                try:
                    output = self._exporter.render(
                        document,
                        format=export_format,
                        exported_by_staff_id=staff_id,
                    )
                finally:
                    QApplication.restoreOverrideCursor()
            else:
                output = self._exporter.render(
                    document,
                    format=export_format,
                    exported_by_staff_id=staff_id,
                )
            result = self._exporter.save(output, destination)
        except ValueError as error:
            QMessageBox.warning(self, "出力できません", str(error))
            return
        except Exception:
            logger.exception("シフト表の出力に失敗しました。")
            QMessageBox.critical(self, "出力できません", "出力または履歴の保存に失敗しました。")
            return
        message = f"出力と履歴を保存しました: {result.file_name}"
        if result.warning is not None:
            message = f"{message}\n注意: {result.warning}"
        self.status_label.setText(message)
        QMessageBox.information(
            self,
            "出力しました",
            f"シフト表を保存し、出力履歴に記録しました。\n{result.file_name}"
            + (f"\n{result.warning}" if result.warning is not None else ""),
        )
        self._load_history()
