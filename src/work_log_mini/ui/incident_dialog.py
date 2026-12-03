from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, datetime, time
from pathlib import Path

from PySide6.QtCore import QDate, QObject, QRunnable, Qt, QThreadPool, QTime, Signal, Slot
from PySide6.QtGui import QCloseEvent, QDragEnterEvent, QDropEvent, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import (
    IncidentInput,
    IncidentPhotoInput,
    IncidentRecord,
    ProcessedPhoto,
    StaffRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.photos import process_photo, rotate_processed_photo

_STAFF_ID_ROLE = Qt.ItemDataRole.UserRole
logger = logging.getLogger(__name__)


class _PhotoProcessingSignals(QObject):
    succeeded = Signal(str, object)
    failed = Signal(str, str)
    finished = Signal()


class _PhotoProcessor(QRunnable):
    def __init__(self, paths: list[Path]) -> None:
        super().__init__()
        self._paths = paths
        self.signals = _PhotoProcessingSignals()

    @Slot()
    def run(self) -> None:
        try:
            for path in self._paths:
                try:
                    self.signals.succeeded.emit(str(path), process_photo(path))
                except WorkLogError as error:
                    self.signals.failed.emit(str(path), error.message)
                except Exception:
                    logger.exception("写真を変換できませんでした: %s", path)
                    self.signals.failed.emit(str(path), "写真の変換に失敗しました。")
        finally:
            self.signals.finished.emit()


class IncidentEditorDialog(QDialog):
    def __init__(
        self,
        staff: list[StaffRecord],
        *,
        incident: IncidentRecord | None = None,
        business_date: date,
        max_photo_count: int = 10,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("個別対応事項")
        self._max_photo_count = max_photo_count
        self._photos: list[IncidentPhotoInput] = []
        self._processing = False
        self._photo_worker: _PhotoProcessor | None = None
        self._photo_errors: list[str] = []
        self._photo_successes = 0
        self._omitted_photo_count = 0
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
            self._photos = [
                IncidentPhotoInput(
                    photo.processed_photo,
                    photo.description,
                    photo.include_in_submission,
                    photo.display_order,
                    photo.photo_id,
                )
                for photo in incident.photos
            ]
        # 回転を重ねても再符号化は元画像から 1 回だけにするため、元画像と回転数を保持する。
        self._rotation_bases: list[tuple[ProcessedPhoto, int]] = [
            (photo.processed_photo, 0) for photo in self._photos
        ]
        incident_staff = (
            {item.staff_id: item for item in incident.staff} if incident is not None else {}
        )

        self.start_date_edit = self._date_edit(starts_at)
        self.start_time_edit = self._time_edit(starts_at)
        self.end_date_edit = self._date_edit(ends_at)
        self.end_time_edit = self._time_edit(ends_at)
        self.content_edit = QPlainTextEdit(content, self)
        self.content_edit.setMaximumHeight(120)
        # ファイルのドロップを本文へのパス挿入ではなく写真追加として扱う。
        self.content_edit.setAcceptDrops(False)
        self.staff_list = QListWidget(self)
        self.staff_list.setMaximumHeight(110)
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

        self.photo_list = QListWidget(self)
        self.photo_list.setMaximumHeight(120)
        self.photo_preview = QLabel("写真を選択してください", self)
        self.photo_preview.setFixedSize(240, 160)
        self.photo_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.photo_preview.setStyleSheet("border: 1px solid palette(mid);")
        photo_display = QHBoxLayout()
        photo_display.addWidget(self.photo_list, 1)
        photo_display.addWidget(self.photo_preview)

        self.add_photo_button = QPushButton("写真を追加", self)
        self.remove_photo_button = QPushButton("写真を削除", self)
        self.move_photo_up_button = QPushButton("上へ", self)
        self.move_photo_down_button = QPushButton("下へ", self)
        self.rotate_photo_left_button = QPushButton("左に 90° 回転", self)
        self.rotate_photo_right_button = QPushButton("右に 90° 回転", self)
        photo_actions = QHBoxLayout()
        for button in (
            self.add_photo_button,
            self.remove_photo_button,
            self.move_photo_up_button,
            self.move_photo_down_button,
            self.rotate_photo_left_button,
            self.rotate_photo_right_button,
        ):
            photo_actions.addWidget(button)
        photo_actions.addStretch(1)
        self.photo_drop_hint_label = QLabel(
            "写真ファイルをこの画面へドラッグ＆ドロップしても追加できます。", self
        )
        self.photo_description_edit = QLineEdit(self)
        self.photo_description_edit.setAcceptDrops(False)
        self.photo_description_edit.setPlaceholderText("説明文 (任意)")
        self.photo_submission_check = QCheckBox("提出に含める", self)
        self.photo_info_label = QLabel(self)
        self.photo_info_label.setWordWrap(True)
        self.photo_status_label = QLabel(self)
        self.photo_status_label.setWordWrap(True)

        form = QFormLayout()
        form.addRow("開始日", self.start_date_edit)
        form.addRow("開始時刻", self.start_time_edit)
        form.addRow("終了日", self.end_date_edit)
        form.addRow("終了時刻", self.end_time_edit)
        form.addRow("内容", self.content_edit)
        form.addRow("対応した担当者 (1 名以上)", self.staff_list)
        form.addRow("写真", photo_display)
        form.addRow("", photo_actions)
        form.addRow("", self.photo_drop_hint_label)
        form.addRow("写真の説明", self.photo_description_edit)
        form.addRow("", self.photo_submission_check)
        form.addRow("", self.photo_info_label)
        form.addRow("", self.photo_status_label)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self._processing_widgets = (
            self.start_date_edit,
            self.start_time_edit,
            self.end_date_edit,
            self.end_time_edit,
            self.content_edit,
            self.staff_list,
            self.photo_list,
            buttons,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.add_photo_button.clicked.connect(self._select_photos)
        self.remove_photo_button.clicked.connect(self._remove_selected_photo)
        self.move_photo_up_button.clicked.connect(lambda: self._move_selected_photo(-1))
        self.move_photo_down_button.clicked.connect(lambda: self._move_selected_photo(1))
        self.rotate_photo_left_button.clicked.connect(lambda: self._rotate_selected_photo(-1))
        self.rotate_photo_right_button.clicked.connect(lambda: self._rotate_selected_photo(1))
        self.photo_list.currentRowChanged.connect(self._photo_selection_changed)
        self.photo_description_edit.textEdited.connect(self._photo_description_changed)
        self.photo_submission_check.toggled.connect(self._photo_submission_changed)

        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "日時は業務タイムゾーンの分単位で入力します。保存担当者は画面上部で選択します。",
                self,
            )
        )
        form_container = QWidget(self)
        form_container.setLayout(form)
        self.form_scroll_area = QScrollArea(self)
        self.form_scroll_area.setWidgetResizable(True)
        self.form_scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.form_scroll_area.setWidget(form_container)
        layout.addWidget(self.form_scroll_area, 1)
        layout.addWidget(buttons)
        self.setAcceptDrops(True)
        self._refresh_photo_list()
        self._update_photo_controls()
        self._resize_to_available_screen()

    def _resize_to_available_screen(self) -> None:
        width, height = 760, 720
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            width = min(width, int(available.width() * 0.9))
            height = min(height, int(available.height() * 0.9))
        self.resize(width, height)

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
            photos=tuple(
                replace(photo, display_order=index) for index, photo in enumerate(self._photos)
            ),
        )

    def _select_photos(self) -> None:
        if self._photo_limit_reached():
            return
        filenames, _ = QFileDialog.getOpenFileNames(
            self,
            "写真を選択",
            "",
            "画像 (*.jpg *.jpeg *.png *.webp)",
        )
        if not filenames:
            return
        self._start_photo_import([Path(filename) for filename in filenames])

    def _photo_limit_reached(self) -> bool:
        if len(self._photos) < self._max_photo_count:
            return False
        self.photo_status_label.setText(f"写真の上限 {self._max_photo_count} 枚に達しています。")
        return True

    @staticmethod
    def _dropped_files(event: QDragEnterEvent | QDropEvent) -> list[Path]:
        mime_data = event.mimeData()
        if not mime_data.hasUrls():
            return []
        return [
            Path(url.toLocalFile())
            for url in mime_data.urls()
            if url.isLocalFile() and Path(url.toLocalFile()).is_file()
        ]

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if not self._processing and self._dropped_files(event):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = self._dropped_files(event)
        if self._processing or not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        if self._photo_limit_reached():
            return
        self._start_photo_import(paths)

    def _start_photo_import(self, paths: list[Path]) -> None:
        remaining = self._max_photo_count - len(self._photos)
        self._omitted_photo_count = max(0, len(paths) - remaining)
        selected = paths[:remaining]
        self._photo_errors.clear()
        self._photo_successes = 0
        self._processing = True
        self._update_photo_controls()
        self.photo_status_label.setText("写真を変換しています。完了するまで操作できません。")

        worker = _PhotoProcessor(selected)
        self._photo_worker = worker
        worker.signals.succeeded.connect(self._photo_processed)
        worker.signals.failed.connect(self._photo_processing_failed)
        worker.signals.finished.connect(self._photo_processing_finished)
        QThreadPool.globalInstance().start(worker)

    @Slot(str, object)
    def _photo_processed(self, filename: str, result: object) -> None:
        if not isinstance(result, ProcessedPhoto):
            self._photo_errors.append(f"{filename}: 変換結果が不正です。")
            return
        self._photos.append(
            IncidentPhotoInput(
                result,
                display_order=len(self._photos),
            )
        )
        self._rotation_bases.append((result, 0))
        self._photo_successes += 1
        self._refresh_photo_list(len(self._photos) - 1)

    @Slot(str, str)
    def _photo_processing_failed(self, filename: str, message: str) -> None:
        self._photo_errors.append(f"{Path(filename).name}: {message}")

    @Slot()
    def _photo_processing_finished(self) -> None:
        self._processing = False
        self._photo_worker = None
        self._update_photo_controls()
        status = f"写真を {self._photo_successes} 枚取り込みました。"
        if self._omitted_photo_count:
            status += f" 上限により {self._omitted_photo_count} 件は選択されませんでした。"
        if self._photo_errors:
            status += f" {len(self._photo_errors)} 件を取り込めませんでした。"
            QMessageBox.warning(
                self,
                "写真を取り込めません",
                "\n".join(self._photo_errors),
            )
        self.photo_status_label.setText(status)

    def _remove_selected_photo(self) -> None:
        row = self.photo_list.currentRow()
        if row < 0:
            return
        answer = QMessageBox.question(
            self,
            "写真の削除",
            f"「{self._photos[row].processed_photo.original_filename}」を削除しますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._photos.pop(row)
        self._rotation_bases.pop(row)
        self._refresh_photo_list(min(row, len(self._photos) - 1))
        self.photo_status_label.setText("写真を削除しました。保存すると反映されます。")

    def _rotate_selected_photo(self, quarter_turns: int) -> None:
        row = self.photo_list.currentRow()
        if self._processing or not 0 <= row < len(self._photos):
            return
        base, turns = self._rotation_bases[row]
        turns = (turns + quarter_turns) % 4
        try:
            rotated = rotate_processed_photo(base, turns)
        except WorkLogError as error:
            self.photo_status_label.setText(error.message)
            return
        self._rotation_bases[row] = (base, turns)
        self._photos[row] = replace(self._photos[row], processed_photo=rotated)
        self._refresh_photo_list(row)
        self.photo_status_label.setText("写真を回転しました。保存すると反映されます。")

    def _move_selected_photo(self, offset: int) -> None:
        row = self.photo_list.currentRow()
        target = row + offset
        if not 0 <= row < len(self._photos) or not 0 <= target < len(self._photos):
            return
        self._photos[row], self._photos[target] = self._photos[target], self._photos[row]
        self._rotation_bases[row], self._rotation_bases[target] = (
            self._rotation_bases[target],
            self._rotation_bases[row],
        )
        self._refresh_photo_list(target)

    def _photo_selection_changed(self, row: int) -> None:
        if 0 <= row < len(self._photos):
            photo = self._photos[row]
            self.photo_description_edit.setText(photo.description)
            self.photo_submission_check.blockSignals(True)
            self.photo_submission_check.setChecked(photo.include_in_submission)
            self.photo_submission_check.blockSignals(False)
            self.photo_info_label.setText(
                f"元ファイル: {photo.processed_photo.original_filename}　"
                f"撮影日時: {photo.processed_photo.captured_at or '記録なし'}\n"
                "元ファイル名と撮影日時は社内表示のみで、提出物には含まれません。"
            )
            pixmap = QPixmap()
            pixmap.loadFromData(photo.processed_photo.image_data, "JPEG")
            if pixmap.isNull():
                self.photo_preview.setPixmap(QPixmap())
                self.photo_preview.setText("プレビューを表示できません")
            else:
                self.photo_preview.setPixmap(
                    pixmap.scaled(
                        self.photo_preview.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
        else:
            self.photo_description_edit.clear()
            self.photo_submission_check.setChecked(False)
            self.photo_info_label.setText(
                "元ファイル名と撮影日時は社内表示のみで、提出物には含まれません。"
            )
            self.photo_preview.setPixmap(QPixmap())
            self.photo_preview.setText("写真を選択してください")
        self._update_photo_controls()

    def _photo_description_changed(self, description: str) -> None:
        row = self.photo_list.currentRow()
        if 0 <= row < len(self._photos):
            self._photos[row] = replace(self._photos[row], description=description)
            self._update_photo_item(row)

    def _photo_submission_changed(self, included: bool) -> None:
        row = self.photo_list.currentRow()
        if 0 <= row < len(self._photos):
            self._photos[row] = replace(self._photos[row], include_in_submission=included)
            self._update_photo_item(row)

    def _refresh_photo_list(self, selected_row: int = -1) -> None:
        self.photo_list.blockSignals(True)
        self.photo_list.clear()
        for index in range(len(self._photos)):
            self.photo_list.addItem(QListWidgetItem())
            self._update_photo_item(index)
        if self._photos:
            self.photo_list.setCurrentRow(max(0, min(selected_row, len(self._photos) - 1)))
        self.photo_list.blockSignals(False)
        self._photo_selection_changed(self.photo_list.currentRow())

    def _update_photo_item(self, index: int) -> None:
        photo = self._photos[index]
        status = "提出" if photo.include_in_submission else "社内のみ"
        description = f"　{photo.description}" if photo.description else ""
        self.photo_list.item(index).setText(
            f"{index + 1}. {photo.processed_photo.original_filename} [{status}]{description}"
        )

    def _update_photo_controls(self) -> None:
        for widget in self._processing_widgets:
            widget.setEnabled(not self._processing)
        row = self.photo_list.currentRow()
        has_selection = 0 <= row < len(self._photos)
        self.add_photo_button.setEnabled(
            not self._processing and len(self._photos) < self._max_photo_count
        )
        self.remove_photo_button.setEnabled(not self._processing and has_selection)
        self.rotate_photo_left_button.setEnabled(not self._processing and has_selection)
        self.rotate_photo_right_button.setEnabled(not self._processing and has_selection)
        self.move_photo_up_button.setEnabled(not self._processing and row > 0)
        self.move_photo_down_button.setEnabled(
            not self._processing and has_selection and row < len(self._photos) - 1
        )
        self.photo_description_edit.setEnabled(not self._processing and has_selection)
        self.photo_submission_check.setEnabled(not self._processing and has_selection)
        if not self._processing and len(self._photos) >= self._max_photo_count:
            self.photo_status_label.setText(
                f"写真の上限 {self._max_photo_count} 枚に達しています。"
            )

    def accept(self) -> None:
        if self._processing:
            self.photo_status_label.setText("写真の変換完了後に保存できます。")
            return
        message = self._validation_message()
        if message is not None:
            # 入力内容を失わないよう、ダイアログを閉じずに不足項目を知らせる。
            QMessageBox.warning(self, "保存できません", message)
            return
        super().accept()

    def _validation_message(self) -> str | None:
        if not self.content_edit.toPlainText().strip():
            self.content_edit.setFocus()
            return "個別対応事項の内容を入力してください。"
        if not any(
            self.staff_list.item(index).checkState() == Qt.CheckState.Checked
            for index in range(self.staff_list.count())
        ):
            self.staff_list.setFocus()
            return "個別対応事項の担当者を 1 名以上選択してください。"
        starts_at = self._datetime(self.start_date_edit.date(), self.start_time_edit.time())
        ends_at = self._datetime(self.end_date_edit.date(), self.end_time_edit.time())
        if starts_at >= ends_at:
            self.end_date_edit.setFocus()
            return "終了日時は開始日時より後にしてください。"
        return None

    def reject(self) -> None:
        if self._processing:
            self.photo_status_label.setText("写真の変換完了後に閉じられます。")
            return
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._processing:
            event.ignore()
            self.photo_status_label.setText("写真の変換完了後に閉じられます。")
            return
        super().closeEvent(event)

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
