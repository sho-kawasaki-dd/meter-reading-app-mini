from __future__ import annotations

import logging
from datetime import date

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QDateEdit,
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
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import HandoverNoteRecord, WorkLogPageService
from work_log_mini.core.errors import WorkLogError

logger = logging.getLogger(__name__)
_HANDOVER_ID_ROLE = Qt.ItemDataRole.UserRole + 4


class HandoverDialog(QDialog):
    def __init__(
        self,
        service: WorkLogPageService,
        *,
        actor_id: str | None,
        actor_name: str,
        viewer_id: str | None,
        viewer_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._actor_id = actor_id
        self._viewer_id = viewer_id
        self._handover_notes: dict[str, HandoverNoteRecord] = {}

        self.setWindowTitle("申し送り事項")
        actor_text = actor_name if actor_id is not None else "未選択 (閲覧・既読のみ可能)"
        viewer_text = viewer_name if viewer_id is not None else "未選択 (既読操作は不可)"
        self.actor_label = QLabel(f"操作担当者: {actor_text}", self)
        self.viewer_label = QLabel(f"閲覧担当者: {viewer_text}", self)
        self.handover_unread_label = QLabel(self)
        self.handover_search_edit = QLineEdit(self)
        self.handover_search_edit.setPlaceholderText("申し送り内容を検索")
        self.show_completed_handovers = QCheckBox("完了済みも表示", self)
        self.handover_list = QListWidget(self)
        self.handover_read_button = QPushButton("既読にする", self)
        self.handover_content_edit = QPlainTextEdit(self)
        self.handover_content_edit.setMaximumHeight(120)
        self.handover_due_check = QCheckBox("期限", self)
        self.handover_due_date_edit = QDateEdit(self)
        self.handover_due_date_edit.setCalendarPopup(True)
        self.handover_due_date_edit.setDisplayFormat("yyyy-MM-dd")
        today = service.business_date_today()
        self.handover_due_date_edit.setDate(QDate(today.year, today.month, today.day))
        self.handover_due_date_edit.setEnabled(False)
        self.handover_history_view = QPlainTextEdit(self)
        self.handover_history_view.setReadOnly(True)
        self.handover_new_button = QPushButton("新規作成", self)
        self.handover_add_button = QPushButton("登録", self)
        self.handover_update_button = QPushButton("内容・期限を保存", self)
        self.handover_complete_button = QPushButton("完了", self)
        self.handover_delete_button = QPushButton("論理削除", self)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)

        self.handover_search_edit.textChanged.connect(lambda _text: self._refresh_handover_list())
        self.show_completed_handovers.toggled.connect(
            lambda _checked: self._refresh_handover_list()
        )
        self.handover_list.currentItemChanged.connect(self._handover_selection_changed)
        self.handover_due_check.toggled.connect(self.handover_due_date_edit.setEnabled)
        self.handover_read_button.clicked.connect(self._mark_handover_read)
        self.handover_new_button.clicked.connect(self._new_handover)
        self.handover_add_button.clicked.connect(self._add_handover)
        self.handover_update_button.clicked.connect(self._update_handover)
        self.handover_complete_button.clicked.connect(self._toggle_handover_completion)
        self.handover_delete_button.clicked.connect(self._delete_handover)
        buttons.rejected.connect(self.reject)

        people = QHBoxLayout()
        people.addWidget(self.actor_label)
        people.addWidget(self.viewer_label)
        people.addWidget(self.handover_unread_label, 1)
        people.addWidget(self.handover_read_button)
        handover_filter = QHBoxLayout()
        handover_filter.addWidget(self.handover_search_edit, 1)
        handover_filter.addWidget(self.show_completed_handovers)
        handover_form = QFormLayout()
        handover_form.addRow("内容", self.handover_content_edit)
        due_layout = QHBoxLayout()
        due_layout.addWidget(self.handover_due_check)
        due_layout.addWidget(self.handover_due_date_edit)
        due_layout.addStretch(1)
        handover_form.addRow("期限", due_layout)
        handover_form.addRow("変更履歴", self.handover_history_view)
        handover_actions = QHBoxLayout()
        for button in (
            self.handover_new_button,
            self.handover_add_button,
            self.handover_update_button,
            self.handover_complete_button,
            self.handover_delete_button,
        ):
            handover_actions.addWidget(button)

        layout = QVBoxLayout(self)
        layout.addLayout(people)
        layout.addLayout(handover_filter)
        layout.addWidget(self.handover_list, 1)
        layout.addLayout(handover_form)
        layout.addLayout(handover_actions)
        layout.addWidget(buttons)
        self._refresh_handover_list()
        self._resize_to_available_screen()

    def _resize_to_available_screen(self) -> None:
        width, height = 900, 680
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            width = min(width, int(available.width() * 0.9))
            height = min(height, int(available.height() * 0.9))
        self.resize(width, height)

    def _refresh_handover_list(self) -> None:
        selected_note_id = self._selected_handover_id()
        self._handover_notes.clear()
        self.handover_list.clear()
        try:
            notes = self._service.list_handover_notes(
                self._viewer_id,
                include_completed=self.show_completed_handovers.isChecked(),
                search_text=self.handover_search_edit.text(),
            )
            for note in notes:
                self._handover_notes[note.note_id] = note
                due_label = (
                    f"期限: {note.due_date.isoformat()}"
                    if note.due_date is not None
                    else "期限なし"
                )
                state_label = "完了" if note.state == "completed" else "未完了"
                unread_label = (
                    "　未読"
                    if note.state == "open" and self._viewer_id is not None and note.read_at is None
                    else ""
                )
                item = QListWidgetItem(
                    f"{state_label}{unread_label}　{due_label}　"
                    f"{note.content}　登録: {note.created_by_name}"
                )
                item.setData(_HANDOVER_ID_ROLE, note.note_id)
                item.setToolTip(
                    f"登録日時: {note.created_at} UTC"
                    + (
                        f"\n完了: {note.completed_by_name} ({note.completed_at} UTC)"
                        if note.completed_at is not None
                        else ""
                    )
                )
                self.handover_list.addItem(item)
            if selected_note_id is not None:
                self._select_note(selected_note_id)
            if self._viewer_id is None:
                self.handover_unread_label.setText("未読件数は閲覧担当者の選択後に表示します。")
            else:
                unread_count = self._service.count_unread_handover_notes(self._viewer_id)
                self.handover_unread_label.setText(f"未読 {unread_count} 件")
            self._handover_selection_changed(self.handover_list.currentItem(), None)
        except WorkLogError as error:
            self.handover_unread_label.setText(error.message)
            logger.warning("申し送りを読み込めませんでした: %s", error.message)
            self._update_handover_controls(None)
        except Exception:
            logger.exception("申し送りを読み込めませんでした")
            self.handover_unread_label.setText("申し送りの読み込みに失敗しました。")
            self._update_handover_controls(None)

    def _handover_selection_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        note_id = current.data(_HANDOVER_ID_ROLE) if current is not None else None
        note = self._handover_notes.get(note_id) if isinstance(note_id, str) else None
        if note is None:
            self.handover_content_edit.clear()
            self.handover_due_check.setChecked(False)
            self.handover_history_view.clear()
            self._update_handover_controls(None)
            return

        self.handover_content_edit.setPlainText(note.content)
        self.handover_due_check.setChecked(note.due_date is not None)
        selected_date = note.due_date or self._service.business_date_today()
        self.handover_due_date_edit.setDate(
            QDate(selected_date.year, selected_date.month, selected_date.day)
        )
        self.handover_history_view.setPlainText(
            "\n".join(
                f"版 {entry.revision}・変更前 ({entry.state})・"
                f"{entry.changed_by_name}・{entry.changed_at} UTC"
                f"{'・期限: ' + entry.due_date.isoformat() if entry.due_date else ''}\n"
                f"{entry.content}"
                for entry in note.history
            )
        )
        self._update_handover_controls(note)

    def _update_handover_controls(self, note: HandoverNoteRecord | None) -> None:
        actor_selected = self._actor_id is not None
        is_open = note is not None and note.state == "open"
        is_completed = note is not None and note.state == "completed"
        self.handover_content_edit.setReadOnly(
            not actor_selected or (note is not None and not is_open)
        )
        self.handover_due_check.setEnabled(actor_selected and (note is None or is_open))
        self.handover_due_date_edit.setEnabled(
            actor_selected and (note is None or is_open) and self.handover_due_check.isChecked()
        )
        self.handover_new_button.setEnabled(actor_selected)
        self.handover_add_button.setEnabled(note is None and actor_selected)
        self.handover_update_button.setEnabled(is_open and actor_selected)
        self.handover_complete_button.setEnabled((is_open or is_completed) and actor_selected)
        self.handover_complete_button.setText("完了を取り消す" if is_completed else "完了")
        self.handover_delete_button.setEnabled(note is not None and actor_selected)
        self.handover_read_button.setEnabled(
            is_open and self._viewer_id is not None and note is not None and note.read_at is None
        )

    def _new_handover(self) -> None:
        self.handover_list.clearSelection()
        self.handover_list.setCurrentRow(-1)
        self.handover_content_edit.clear()
        self.handover_due_check.setChecked(False)
        self.handover_history_view.clear()
        self._update_handover_controls(None)

    def _handover_form(self) -> tuple[str, date | None, str] | None:
        if self._actor_id is None:
            QMessageBox.warning(self, "保存できません", "操作・保存担当者を選択してください。")
            return None
        due_date = (
            self._date_from_qdate(self.handover_due_date_edit.date())
            if self.handover_due_check.isChecked()
            else None
        )
        return self.handover_content_edit.toPlainText(), due_date, self._actor_id

    def _add_handover(self) -> None:
        form = self._handover_form()
        if form is None:
            return
        content, due_date, staff_id = form
        try:
            self._service.set_last_saved_staff_id(staff_id)
            note = self._service.create_handover_note(content, due_date, staff_id)
            self._refresh_handover_list()
            self._select_note(note.note_id)
        except WorkLogError as error:
            QMessageBox.warning(self, "申し送りを登録できません", error.message)
        except Exception:
            logger.exception("申し送りを登録できませんでした")
            QMessageBox.critical(self, "申し送りを登録できません", "登録に失敗しました。")

    def _update_handover(self) -> None:
        note_id = self._selected_handover_id()
        form = self._handover_form()
        if note_id is None or form is None:
            return
        content, due_date, staff_id = form
        try:
            self._service.set_last_saved_staff_id(staff_id)
            self._service.update_handover_note(note_id, content, due_date, staff_id)
            self._refresh_handover_list()
        except WorkLogError as error:
            QMessageBox.warning(self, "申し送りを保存できません", error.message)
        except Exception:
            logger.exception("申し送りを保存できませんでした")
            QMessageBox.critical(self, "申し送りを保存できません", "保存に失敗しました。")

    def _toggle_handover_completion(self) -> None:
        note = self._selected_handover_note()
        if note is None or self._actor_id is None:
            return
        completing = note.state == "open"
        message = "選択した申し送りを完了にしますか？" if completing else "完了を取り消しますか？"
        answer = QMessageBox.question(
            self,
            "申し送りの状態変更",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._service.set_last_saved_staff_id(self._actor_id)
            if completing:
                self._service.complete_handover_note(note.note_id, self._actor_id)
            else:
                self._service.reopen_handover_note(note.note_id, self._actor_id)
            self._refresh_handover_list()
        except WorkLogError as error:
            QMessageBox.warning(self, "申し送りを変更できません", error.message)
        except Exception:
            logger.exception("申し送りの状態を変更できませんでした")
            QMessageBox.critical(self, "申し送りを変更できません", "状態変更に失敗しました。")

    def _delete_handover(self) -> None:
        note = self._selected_handover_note()
        if note is None or self._actor_id is None:
            return
        answer = QMessageBox.question(
            self,
            "申し送りの論理削除",
            "選択した申し送りを一覧から削除しますか。変更履歴は保持されます。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._service.set_last_saved_staff_id(self._actor_id)
            self._service.delete_handover_note(note.note_id, self._actor_id)
            self._refresh_handover_list()
        except WorkLogError as error:
            QMessageBox.warning(self, "申し送りを削除できません", error.message)
        except Exception:
            logger.exception("申し送りを削除できませんでした")
            QMessageBox.critical(self, "申し送りを削除できません", "削除に失敗しました。")

    def _mark_handover_read(self) -> None:
        note = self._selected_handover_note()
        if note is None or self._viewer_id is None:
            return
        try:
            self._service.set_last_viewed_staff_id(self._viewer_id)
            self._service.mark_handover_note_read(note.note_id, self._viewer_id)
            self._refresh_handover_list()
        except WorkLogError as error:
            QMessageBox.warning(self, "既読にできません", error.message)
        except Exception:
            logger.exception("申し送りを既読にできませんでした")
            QMessageBox.critical(self, "既読にできません", "既読の記録に失敗しました。")

    def _select_note(self, note_id: str) -> None:
        for index in range(self.handover_list.count()):
            item = self.handover_list.item(index)
            if item.data(_HANDOVER_ID_ROLE) == note_id:
                self.handover_list.setCurrentItem(item)
                return

    def _selected_handover_id(self) -> str | None:
        item = self.handover_list.currentItem()
        note_id = item.data(_HANDOVER_ID_ROLE) if item is not None else None
        return note_id if isinstance(note_id, str) else None

    def _selected_handover_note(self) -> HandoverNoteRecord | None:
        note_id = self._selected_handover_id()
        return self._handover_notes.get(note_id) if note_id is not None else None

    @staticmethod
    def _date_from_qdate(selected: QDate) -> date:
        return date(selected.year(), selected.month(), selected.day())
