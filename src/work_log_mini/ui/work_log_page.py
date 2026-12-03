from __future__ import annotations

import logging
from datetime import date, time, timedelta

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import (
    HandoverNoteRecord,
    IncidentInput,
    IncidentRecord,
    JournalFieldInput,
    JournalFieldRecord,
    JournalRecord,
    WorkLogPageService,
)
from work_log_mini.core.errors import IncidentConfirmationRequired, WorkLogError
from work_log_mini.ui.incident_dialog import IncidentEditorDialog
from work_log_mini.ui.settings_dialog import WorkLogSettingsDialog
from work_log_mini.ui.template_dialog import TemplateEditorDialog

logger = logging.getLogger(__name__)
_CLIENT_ACTIVE_ROLE = Qt.ItemDataRole.UserRole + 1
_JOURNAL_DATE_ROLE = Qt.ItemDataRole.UserRole + 2
_INCIDENT_ID_ROLE = Qt.ItemDataRole.UserRole + 3
_HANDOVER_ID_ROLE = Qt.ItemDataRole.UserRole + 4


class WorkLogPage(QWidget):
    def __init__(self, service: WorkLogPageService) -> None:
        super().__init__()
        self._service = service
        self._journal: JournalRecord | None = None
        self._baseline: dict[str, tuple[str | None, str | None]] = {}
        self._value_edits: dict[str, QLineEdit | QPlainTextEdit] = {}
        self._note_edits: dict[str, QPlainTextEdit] = {}
        self._previous_client_id: str | None = None
        self._handover_notes: dict[str, HandoverNoteRecord] = {}

        self.setWindowTitle("業務日誌")
        self.client_combo = QComboBox(self)
        self.business_date_edit = QDateEdit(self)
        self.business_date_edit.setCalendarPopup(True)
        self.business_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.list_start_date_edit = QDateEdit(self)
        self.list_end_date_edit = QDateEdit(self)
        for date_edit in (self.list_start_date_edit, self.list_end_date_edit):
            date_edit.setCalendarPopup(True)
            date_edit.setDisplayFormat("yyyy-MM-dd")
            date_edit.setDateRange(QDate(1, 1, 1), QDate(9999, 12, 31))
        self.list_start_date_edit.setDate(QDate(1, 1, 1))
        self.list_end_date_edit.setDate(QDate(9999, 12, 31))
        self.search_journals_button = QPushButton("期間で検索", self)
        business_date = service.business_date_today()
        self.business_date_edit.setDate(
            QDate(business_date.year, business_date.month, business_date.day)
        )
        self.staff_combo = QComboBox(self)
        self.open_button = QPushButton("表示・作成", self)
        self.template_button = QPushButton("テンプレート設定", self)
        self.settings_button = QPushButton("業務日誌設定", self)
        self.save_button = QPushButton("保存", self)
        self.journal_list = QListWidget(self)
        self.incident_list = QListWidget(self)
        self.add_incident_button = QPushButton("追加", self)
        self.edit_incident_button = QPushButton("編集", self)
        self.delete_incident_button = QPushButton("削除", self)
        self.handover_search_edit = QLineEdit(self)
        self.handover_search_edit.setPlaceholderText("申し送り内容を検索")
        self.show_completed_handovers = QCheckBox("完了済みも表示", self)
        self.handover_list = QListWidget(self)
        self.handover_list.setMaximumHeight(110)
        self.handover_viewer_combo = QComboBox(self)
        self.handover_unread_label = QLabel(self)
        self.handover_read_button = QPushButton("既読にする", self)
        self.handover_content_edit = QPlainTextEdit(self)
        self.handover_content_edit.setMaximumHeight(60)
        self.handover_due_check = QCheckBox("期限", self)
        self.handover_due_date_edit = QDateEdit(self)
        self.handover_due_date_edit.setCalendarPopup(True)
        self.handover_due_date_edit.setDisplayFormat("yyyy-MM-dd")
        today = service.business_date_today()
        self.handover_due_date_edit.setDate(QDate(today.year, today.month, today.day))
        self.handover_due_date_edit.setEnabled(False)
        self.handover_history_view = QPlainTextEdit(self)
        self.handover_history_view.setReadOnly(True)
        self.handover_history_view.setMaximumHeight(75)
        self.handover_new_button = QPushButton("新規作成", self)
        self.handover_add_button = QPushButton("登録", self)
        self.handover_update_button = QPushButton("内容・期限を保存", self)
        self.handover_complete_button = QPushButton("完了", self)
        self.handover_delete_button = QPushButton("論理削除", self)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)

        self.field_container = QWidget(self)
        self.field_form = QFormLayout(self.field_container)
        self.field_scroll = QScrollArea(self)
        self.field_scroll.setWidgetResizable(True)
        self.field_scroll.setWidget(self.field_container)

        self.client_combo.currentIndexChanged.connect(self._client_changed)
        self.business_date_edit.dateChanged.connect(self._business_date_changed)
        self.search_journals_button.clicked.connect(self._refresh_journal_list)
        self.open_button.clicked.connect(self._open_selected_date)
        self.template_button.clicked.connect(self._edit_template)
        self.settings_button.clicked.connect(self._edit_settings)
        self.save_button.clicked.connect(self._save_clicked)
        self.journal_list.itemActivated.connect(self._open_listed_journal)
        self.add_incident_button.clicked.connect(self._add_incident)
        self.edit_incident_button.clicked.connect(self._edit_incident)
        self.delete_incident_button.clicked.connect(self._delete_incident)
        self.incident_list.currentRowChanged.connect(self._incident_selection_changed)
        self.handover_search_edit.textChanged.connect(lambda _text: self._refresh_handover_list())
        self.show_completed_handovers.toggled.connect(
            lambda _checked: self._refresh_handover_list()
        )
        self.handover_viewer_combo.currentIndexChanged.connect(self._handover_viewer_changed)
        self.staff_combo.currentIndexChanged.connect(
            lambda _index: self._update_handover_controls(self._selected_handover_note())
        )
        self.handover_list.currentItemChanged.connect(self._handover_selection_changed)
        self.handover_due_check.toggled.connect(self.handover_due_date_edit.setEnabled)
        self.handover_read_button.clicked.connect(self._mark_handover_read)
        self.handover_new_button.clicked.connect(self._new_handover)
        self.handover_add_button.clicked.connect(self._add_handover)
        self.handover_update_button.clicked.connect(self._update_handover)
        self.handover_complete_button.clicked.connect(self._toggle_handover_completion)
        self.handover_delete_button.clicked.connect(self._delete_handover)

        selectors = QHBoxLayout()
        selectors.addWidget(QLabel("クライアント", self))
        selectors.addWidget(self.client_combo, 1)
        selectors.addWidget(QLabel("業務日", self))
        selectors.addWidget(self.business_date_edit)
        selectors.addWidget(self.open_button)

        saver_layout = QHBoxLayout()
        saver_layout.addWidget(QLabel("操作・保存担当者 (値・備考は提出対象)", self))
        saver_layout.addWidget(self.staff_combo)
        saver_layout.addStretch(1)
        saver_layout.addWidget(self.template_button)
        saver_layout.addWidget(self.settings_button)
        saver_layout.addWidget(self.save_button)

        journal_search = QHBoxLayout()
        journal_search.addWidget(QLabel("業務日", self))
        journal_search.addWidget(self.list_start_date_edit)
        journal_search.addWidget(QLabel("〜", self))
        journal_search.addWidget(self.list_end_date_edit)
        journal_search.addWidget(self.search_journals_button)

        incident_actions = QHBoxLayout()
        incident_actions.addWidget(self.add_incident_button)
        incident_actions.addWidget(self.edit_incident_button)
        incident_actions.addWidget(self.delete_incident_button)
        incident_actions.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addLayout(selectors)
        handover_group = QGroupBox("申し送り事項 (未完了を常時表示)", self)
        handover_layout = QVBoxLayout(handover_group)
        handover_filter = QHBoxLayout()
        handover_filter.addWidget(self.handover_search_edit, 1)
        handover_filter.addWidget(self.show_completed_handovers)
        handover_layout.addLayout(handover_filter)
        handover_layout.addWidget(self.handover_list)
        handover_reader = QHBoxLayout()
        handover_reader.addWidget(QLabel("閲覧担当者", handover_group))
        handover_reader.addWidget(self.handover_viewer_combo)
        handover_reader.addWidget(self.handover_unread_label, 1)
        handover_reader.addWidget(self.handover_read_button)
        handover_layout.addLayout(handover_reader)
        handover_form = QFormLayout()
        handover_form.addRow("内容", self.handover_content_edit)
        due_layout = QHBoxLayout()
        due_layout.addWidget(self.handover_due_check)
        due_layout.addWidget(self.handover_due_date_edit)
        due_layout.addStretch(1)
        handover_form.addRow("期限", due_layout)
        handover_layout.addLayout(handover_form)
        handover_layout.addWidget(self.handover_history_view)
        handover_actions = QHBoxLayout()
        for button in (
            self.handover_new_button,
            self.handover_add_button,
            self.handover_update_button,
            self.handover_complete_button,
            self.handover_delete_button,
        ):
            handover_actions.addWidget(button)
        handover_layout.addLayout(handover_actions)
        layout.addWidget(handover_group)
        layout.addLayout(saver_layout)
        layout.addWidget(QLabel("日誌一覧", self))
        layout.addLayout(journal_search)
        layout.addWidget(self.journal_list, 1)
        layout.addWidget(QLabel("個別対応事項 (選択中の業務日と重なる事項)", self))
        layout.addWidget(self.incident_list, 1)
        layout.addLayout(incident_actions)
        layout.addWidget(self.field_scroll, 2)
        layout.addWidget(self.status_label)
        self.reload()

    def reload(self) -> None:
        selected_client_id = self.client_combo.currentData()
        clients = self._service.list_clients()
        self.client_combo.blockSignals(True)
        self.client_combo.clear()
        for client in clients:
            label = client.display_name if client.is_active else f"{client.display_name} (無効)"
            self.client_combo.addItem(label, client.client_id)
            index = self.client_combo.count() - 1
            self.client_combo.setItemData(index, client.is_active, _CLIENT_ACTIVE_ROLE)
        selected_index = self.client_combo.findData(selected_client_id)
        if selected_index < 0 and self.client_combo.count():
            selected_index = 0
        self.client_combo.setCurrentIndex(selected_index)
        self.client_combo.blockSignals(False)
        self._previous_client_id = self.client_combo.currentData()

        selected_staff_id = self.staff_combo.currentData()
        staff = self._service.list_staff()
        self.staff_combo.clear()
        for item in staff:
            self.staff_combo.addItem(item.display_name, item.staff_id)
        preferred_staff_id = self._service.get_last_saved_staff_id()
        staff_index = self.staff_combo.findData(
            selected_staff_id if selected_staff_id is not None else preferred_staff_id
        )
        self.staff_combo.setCurrentIndex(staff_index)

        selected_viewer_id = self.handover_viewer_combo.currentData()
        self.handover_viewer_combo.blockSignals(True)
        self.handover_viewer_combo.clear()
        for item in staff:
            self.handover_viewer_combo.addItem(item.display_name, item.staff_id)
        preferred_viewer_id = self._service.get_last_viewed_staff_id()
        viewer_index = self.handover_viewer_combo.findData(
            selected_viewer_id if selected_viewer_id is not None else preferred_viewer_id
        )
        self.handover_viewer_combo.setCurrentIndex(viewer_index)
        self.handover_viewer_combo.blockSignals(False)
        self._refresh_handover_list()

        if not clients:
            self._clear_journal()
            self.incident_list.clear()
            self.client_combo.setEnabled(False)
            self.template_button.setEnabled(False)
            self.open_button.setEnabled(False)
            self.add_incident_button.setEnabled(False)
            self.edit_incident_button.setEnabled(False)
            self.delete_incident_button.setEnabled(False)
            self.status_label.setText(
                "クライアントが登録されていません。共通設定から登録してください。"
            )
            return
        self.client_combo.setEnabled(True)
        self.open_button.setEnabled(True)
        self._refresh_client_view()

    def has_unsaved_changes(self) -> bool:
        if self._journal is None:
            return False
        return any(
            self._current_field_value(field_id) != values
            for field_id, values in self._baseline.items()
        )

    def _refresh_handover_list(self) -> None:
        selected_note_id = self._selected_handover_id()
        viewer_id = self.handover_viewer_combo.currentData()
        viewer_id = viewer_id if isinstance(viewer_id, str) else None
        self._handover_notes.clear()
        self.handover_list.clear()
        try:
            notes = self._service.list_handover_notes(
                viewer_id,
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
                    if note.state == "open" and viewer_id is not None and note.read_at is None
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
                for index in range(self.handover_list.count()):
                    item = self.handover_list.item(index)
                    if item.data(_HANDOVER_ID_ROLE) == selected_note_id:
                        self.handover_list.setCurrentItem(item)
                        break
            if viewer_id is None:
                self.handover_unread_label.setText("閲覧担当者を選択してください。")
            else:
                unread_count = self._service.count_unread_handover_notes(viewer_id)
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

    def _handover_viewer_changed(self, _index: int) -> None:
        staff_id = self.handover_viewer_combo.currentData()
        if isinstance(staff_id, str):
            try:
                self._service.set_last_viewed_staff_id(staff_id)
            except WorkLogError as error:
                QMessageBox.warning(self, "閲覧担当者を選択できません", error.message)
            except Exception:
                logger.exception("閲覧担当者を保存できませんでした")
                QMessageBox.critical(
                    self, "閲覧担当者を保存できません", "選択の保存に失敗しました。"
                )
        self._refresh_handover_list()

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
        actor_id = self.staff_combo.currentData()
        actor_selected = isinstance(actor_id, str)
        viewer_selected = isinstance(self.handover_viewer_combo.currentData(), str)
        is_open = note is not None and note.state == "open"
        is_completed = note is not None and note.state == "completed"
        self.handover_content_edit.setReadOnly(note is not None and not is_open)
        self.handover_due_check.setEnabled(note is None or is_open)
        self.handover_due_date_edit.setEnabled(
            (note is None or is_open) and self.handover_due_check.isChecked()
        )
        self.handover_new_button.setEnabled(actor_selected)
        self.handover_add_button.setEnabled(note is None and actor_selected)
        self.handover_update_button.setEnabled(is_open and actor_selected)
        self.handover_complete_button.setEnabled((is_open or is_completed) and actor_selected)
        self.handover_complete_button.setText("完了を取り消す" if is_completed else "完了")
        self.handover_delete_button.setEnabled(note is not None and actor_selected)
        self.handover_read_button.setEnabled(
            is_open and viewer_selected and note is not None and note.read_at is None
        )

    def _new_handover(self) -> None:
        self.handover_list.clearSelection()
        self.handover_list.setCurrentRow(-1)
        self.handover_content_edit.clear()
        self.handover_due_check.setChecked(False)
        self.handover_history_view.clear()
        self._update_handover_controls(None)

    def _handover_form(self) -> tuple[str, date | None, str] | None:
        staff_id = self.staff_combo.currentData()
        if not isinstance(staff_id, str):
            QMessageBox.warning(self, "保存できません", "操作担当者を選択してください。")
            return None
        due_date = (
            self._date_from_qdate(self.handover_due_date_edit.date())
            if self.handover_due_check.isChecked()
            else None
        )
        return self.handover_content_edit.toPlainText(), due_date, staff_id

    def _add_handover(self) -> None:
        form = self._handover_form()
        if form is None:
            return
        content, due_date, staff_id = form
        try:
            self._service.set_last_saved_staff_id(staff_id)
            note = self._service.create_handover_note(content, due_date, staff_id)
            self._refresh_handover_list()
            for index in range(self.handover_list.count()):
                item = self.handover_list.item(index)
                if item.data(_HANDOVER_ID_ROLE) == note.note_id:
                    self.handover_list.setCurrentItem(item)
                    break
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
        staff_id = self.staff_combo.currentData()
        if note is None or not isinstance(staff_id, str):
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
            self._service.set_last_saved_staff_id(staff_id)
            if completing:
                self._service.complete_handover_note(note.note_id, staff_id)
            else:
                self._service.reopen_handover_note(note.note_id, staff_id)
            self._refresh_handover_list()
        except WorkLogError as error:
            QMessageBox.warning(self, "申し送りを変更できません", error.message)
        except Exception:
            logger.exception("申し送りの状態を変更できませんでした")
            QMessageBox.critical(self, "申し送りを変更できません", "状態変更に失敗しました。")

    def _delete_handover(self) -> None:
        note = self._selected_handover_note()
        staff_id = self.staff_combo.currentData()
        if note is None or not isinstance(staff_id, str):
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
            self._service.set_last_saved_staff_id(staff_id)
            self._service.delete_handover_note(note.note_id, staff_id)
            self._refresh_handover_list()
        except WorkLogError as error:
            QMessageBox.warning(self, "申し送りを削除できません", error.message)
        except Exception:
            logger.exception("申し送りを削除できませんでした")
            QMessageBox.critical(self, "申し送りを削除できません", "削除に失敗しました。")

    def _mark_handover_read(self) -> None:
        note = self._selected_handover_note()
        staff_id = self.handover_viewer_combo.currentData()
        if note is None or not isinstance(staff_id, str):
            return
        try:
            self._service.set_last_viewed_staff_id(staff_id)
            self._service.mark_handover_note_read(note.note_id, staff_id)
            self._refresh_handover_list()
        except WorkLogError as error:
            QMessageBox.warning(self, "既読にできません", error.message)
        except Exception:
            logger.exception("申し送りを既読にできませんでした")
            QMessageBox.critical(self, "既読にできません", "既読の記録に失敗しました。")

    def _selected_handover_id(self) -> str | None:
        item = self.handover_list.currentItem()
        note_id = item.data(_HANDOVER_ID_ROLE) if item is not None else None
        return note_id if isinstance(note_id, str) else None

    def _selected_handover_note(self) -> HandoverNoteRecord | None:
        note_id = self._selected_handover_id()
        return self._handover_notes.get(note_id) if note_id is not None else None

    def save_changes(self) -> None:
        if not self.has_unsaved_changes():
            return
        if self._journal is None:
            raise WorkLogError("保存する日誌がありません。")
        staff_id = self.staff_combo.currentData()
        if not isinstance(staff_id, str):
            raise WorkLogError("保存担当者を選択してください。")
        self._service.set_last_saved_staff_id(staff_id)
        fields = [
            JournalFieldInput(
                field_id,
                self._editor_text(self._value_edits[field_id]) or None,
                self._editor_text(self._note_edits[field_id]) or None,
            )
            for field_id in self._value_edits
        ]
        self._journal = self._service.save_journal(self._journal.journal_id, fields, staff_id)
        self._populate_journal(self._journal)
        self._refresh_journal_list()
        self.status_label.setText(f"版 {self._journal.revision} を保存しました。")

    def _client_changed(self, _index: int) -> None:
        new_client_id = self.client_combo.currentData()
        if new_client_id == self._previous_client_id:
            return
        if not self._confirm_pending_changes():
            self.client_combo.blockSignals(True)
            old_index = self.client_combo.findData(self._previous_client_id)
            self.client_combo.setCurrentIndex(old_index)
            self.client_combo.blockSignals(False)
            return
        self._previous_client_id = new_client_id
        self._refresh_client_view()

    def _business_date_changed(self, selected: QDate) -> None:
        if self._journal is None:
            self._refresh_incident_list()
            return
        if self._date_from_qdate(selected) == self._journal.business_date:
            return
        if not self._confirm_pending_changes():
            self.business_date_edit.blockSignals(True)
            self.business_date_edit.setDate(
                QDate(
                    self._journal.business_date.year,
                    self._journal.business_date.month,
                    self._journal.business_date.day,
                )
            )
            self.business_date_edit.blockSignals(False)
            return
        self._clear_journal()
        self.status_label.setText("選択した業務日を表示・作成してください。")
        self._refresh_incident_list()

    def _confirm_pending_changes(self) -> bool:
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
            try:
                self.save_changes()
            except WorkLogError as error:
                QMessageBox.warning(self, "保存できません", error.message)
                return False
            except Exception:
                logger.exception("業務日誌を保存できませんでした")
                QMessageBox.critical(self, "保存できません", "業務日誌の保存に失敗しました。")
                return False
            return True
        return answer == QMessageBox.StandardButton.Discard

    def _open_selected_date(self) -> None:
        if not self._confirm_pending_changes():
            return
        client_id = self.client_combo.currentData()
        if not isinstance(client_id, str):
            self.status_label.setText("クライアントを選択してください。")
            return
        business_date = self._selected_date()
        try:
            journal = self._service.get_journal(client_id, business_date)
            if journal is None:
                if not self._selected_client_is_active():
                    raise WorkLogError("無効化済みクライアントに新しい日誌は作成できません。")
                staff_id = self.staff_combo.currentData()
                if not isinstance(staff_id, str):
                    raise WorkLogError("保存担当者を選択してください。")
                self._service.set_last_saved_staff_id(staff_id)
                journal = self._service.create_journal(client_id, business_date, staff_id)
                self.status_label.setText("日誌を作成しました。")
            self._populate_journal(journal)
            self._refresh_journal_list(select_date=business_date)
            self._refresh_incident_list()
        except WorkLogError as error:
            QMessageBox.warning(self, "日誌を開けません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("業務日誌を開けませんでした")
            QMessageBox.critical(self, "日誌を開けません", "業務日誌の読み込みに失敗しました。")

    def _open_listed_journal(self, item: QListWidgetItem) -> None:
        business_date = item.data(_JOURNAL_DATE_ROLE)
        if not isinstance(business_date, date) or not self._confirm_pending_changes():
            return
        self._clear_journal()
        self.business_date_edit.blockSignals(True)
        self.business_date_edit.setDate(
            QDate(business_date.year, business_date.month, business_date.day)
        )
        self.business_date_edit.blockSignals(False)
        self._open_selected_date()

    def _edit_template(self) -> None:
        client_id = self.client_combo.currentData()
        if not isinstance(client_id, str) or not self._selected_client_is_active():
            return
        try:
            dialog = TemplateEditorDialog(
                self._service.list_template_fields(client_id),
                self,
            )
            if dialog.exec() != TemplateEditorDialog.DialogCode.Accepted:
                return
            self._service.replace_template_fields(client_id, dialog.fields())
            self.status_label.setText(
                "テンプレートを保存しました。作成済みの日誌には反映されません。"
            )
            self._refresh_journal_list()
        except WorkLogError as error:
            QMessageBox.warning(self, "保存できません", error.message)
        except Exception:
            logger.exception("テンプレートを保存できませんでした")
            QMessageBox.critical(self, "保存できません", "テンプレートの保存に失敗しました。")

    def _edit_settings(self) -> None:
        try:
            dialog = WorkLogSettingsDialog(self._service.get_max_photo_count(), self)
            if dialog.exec() != WorkLogSettingsDialog.DialogCode.Accepted:
                return
            self._service.set_max_photo_count(dialog.photo_count_limit())
            self.status_label.setText("業務日誌の設定を保存しました。")
        except WorkLogError as error:
            QMessageBox.warning(self, "設定を保存できません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("業務日誌の設定を保存できませんでした")
            QMessageBox.critical(self, "設定を保存できません", "設定の保存に失敗しました。")

    def _save_clicked(self) -> None:
        try:
            self.save_changes()
        except WorkLogError as error:
            QMessageBox.warning(self, "保存できません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("業務日誌を保存できませんでした")
            QMessageBox.critical(self, "保存できません", "業務日誌の保存に失敗しました。")

    def _refresh_client_view(self) -> None:
        client_id = self.client_combo.currentData()
        if not isinstance(client_id, str):
            self.journal_list.clear()
            self.template_button.setEnabled(False)
            self.incident_list.clear()
            self.add_incident_button.setEnabled(False)
            self.edit_incident_button.setEnabled(False)
            self.delete_incident_button.setEnabled(False)
            return
        self.template_button.setEnabled(self._selected_client_is_active())
        self._refresh_journal_list()
        self._refresh_incident_list()
        current_date = self._selected_date()
        self._journal = self._service.get_journal(client_id, current_date)
        if self._journal is None:
            self._clear_journal()
            self.status_label.setText("業務日を選択して「表示・作成」を押してください。")
        else:
            self._populate_journal(self._journal)

    def _refresh_journal_list(self, *, select_date: date | None = None) -> None:
        client_id = self.client_combo.currentData()
        self.journal_list.clear()
        if not isinstance(client_id, str):
            return
        start_date = self._date_from_qdate(self.list_start_date_edit.date())
        end_date = self._date_from_qdate(self.list_end_date_edit.date())
        if start_date > end_date:
            self.status_label.setText("検索期間の開始日は終了日以前にしてください。")
            return
        selected_item: QListWidgetItem | None = None
        for journal in self._service.list_journals(client_id):
            if not start_date <= journal.business_date <= end_date:
                continue
            item = QListWidgetItem(
                f"{journal.business_date.isoformat()}　版 {journal.revision}　"
                f"最終変更: {journal.updated_by_name}"
            )
            item.setData(Qt.ItemDataRole.UserRole, journal.journal_id)
            item.setData(_JOURNAL_DATE_ROLE, journal.business_date)
            item.setToolTip(f"最終変更日時: {journal.updated_at}")
            self.journal_list.addItem(item)
            if select_date == journal.business_date:
                selected_item = item
        if selected_item is not None:
            self.journal_list.setCurrentItem(selected_item)

    def _refresh_incident_list(self) -> None:
        self.incident_list.clear()
        client_id = self.client_combo.currentData()
        active = isinstance(client_id, str) and self._selected_client_is_active()
        self.add_incident_button.setEnabled(active)
        self.edit_incident_button.setEnabled(False)
        self.delete_incident_button.setEnabled(False)
        if not isinstance(client_id, str):
            return
        try:
            for incident in self._service.list_incidents(client_id, self._selected_date()):
                labels: list[str] = []
                selected_date = self._selected_date()
                if incident.starts_at.date() < selected_date:
                    labels.append("前日から継続")
                if incident.ends_at.date() > selected_date and (
                    incident.ends_at.date() > selected_date + timedelta(days=1)
                    or incident.ends_at.time() != time.min
                ):
                    labels.append("翌日へ継続")
                date_label = (
                    f"{incident.starts_at:%Y-%m-%d %H:%M} ～ {incident.ends_at:%Y-%m-%d %H:%M}"
                )
                continuation = f" ({'、'.join(labels)})" if labels else ""
                staff_names = "、".join(item.staff_name for item in incident.staff)
                item = QListWidgetItem(
                    f"{date_label}{continuation}　{incident.content}　担当: {staff_names}"
                )
                item.setData(_INCIDENT_ID_ROLE, incident.incident_id)
                self.incident_list.addItem(item)
        except WorkLogError as error:
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("個別対応事項を読み込めませんでした")
            self.status_label.setText("個別対応事項の読み込みに失敗しました。")

    def _incident_selection_changed(self, _row: int) -> None:
        can_edit = (
            self.incident_list.currentItem() is not None and self._selected_client_is_active()
        )
        self.edit_incident_button.setEnabled(can_edit)
        self.delete_incident_button.setEnabled(can_edit)

    def _add_incident(self) -> None:
        if not self._confirm_pending_changes():
            return
        try:
            dialog = IncidentEditorDialog(
                self._service.list_incident_staff(),
                business_date=self._selected_date(),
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
        item = self.incident_list.currentItem()
        if item is None or not self._confirm_pending_changes():
            return
        incident_id = item.data(_INCIDENT_ID_ROLE)
        client_id = self.client_combo.currentData()
        if not isinstance(incident_id, str) or not isinstance(client_id, str):
            return
        try:
            incident = next(
                (
                    value
                    for value in self._service.list_incidents(client_id, self._selected_date())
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
                business_date=self._selected_date(),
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
        client_id = self.client_combo.currentData()
        staff_id = self.staff_combo.currentData()
        if not isinstance(client_id, str) or not isinstance(staff_id, str):
            QMessageBox.warning(self, "保存できません", "保存担当者を選択してください。")
            return
        try:
            self._service.set_last_saved_staff_id(staff_id)
            saved = self._save_incident_with_confirmation(
                client_id, incident, staff_id, incident_id=incident_id
            )
            if saved is None:
                return
            self._refresh_client_view()
            self.status_label.setText("個別対応事項を保存しました。")
        except WorkLogError as error:
            QMessageBox.warning(self, "保存できません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("個別対応事項を保存できませんでした")
            QMessageBox.critical(self, "保存できません", "個別対応事項の保存に失敗しました。")

    def _save_incident_with_confirmation(
        self,
        client_id: str,
        incident: IncidentInput,
        staff_id: str,
        *,
        incident_id: str | None,
    ) -> IncidentRecord | None:
        def save(*, confirmed: bool = False) -> IncidentRecord:
            if incident_id is None:
                return self._service.create_incident(
                    client_id,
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
        item = self.incident_list.currentItem()
        if item is None or not self._confirm_pending_changes():
            return
        incident_id = item.data(_INCIDENT_ID_ROLE)
        client_id = self.client_combo.currentData()
        staff_id = self.staff_combo.currentData()
        if (
            not isinstance(incident_id, str)
            or not isinstance(client_id, str)
            or not isinstance(staff_id, str)
        ):
            QMessageBox.warning(self, "削除できません", "保存担当者を選択してください。")
            return
        try:
            incident = next(
                (
                    value
                    for value in self._service.list_incidents(client_id, self._selected_date())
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
            self._refresh_client_view()
            self.status_label.setText("個別対応事項を削除しました。")
        except WorkLogError as error:
            QMessageBox.warning(self, "削除できません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("個別対応事項を削除できませんでした")
            QMessageBox.critical(self, "削除できません", "個別対応事項の削除に失敗しました。")

    def _populate_journal(self, journal: JournalRecord) -> None:
        self._journal = journal
        self.business_date_edit.setDate(
            QDate(
                journal.business_date.year,
                journal.business_date.month,
                journal.business_date.day,
            )
        )
        self._clear_field_widgets()
        editable = self._selected_client_is_active()
        for field in journal.fields:
            self._add_journal_field(field, editable)
        self._baseline = {field.field_id: (field.value, field.note) for field in journal.fields}
        self.save_button.setEnabled(editable and bool(journal.fields))
        self.status_label.setText(
            f"{journal.business_date.isoformat()}　版 {journal.revision}　"
            f"最終変更: {journal.updated_by_name} ({journal.updated_at} UTC)"
        )

    def _add_journal_field(self, field: JournalFieldRecord, editable: bool) -> None:
        if field.input_type == "text":
            value_edit: QLineEdit | QPlainTextEdit = QPlainTextEdit(
                field.value or "", self.field_container
            )
            value_edit.setMaximumHeight(90)
        else:
            value_edit = QLineEdit(field.value or "", self.field_container)
        note_edit = QPlainTextEdit(field.note or "", self.field_container)
        note_edit.setMaximumHeight(70)
        value_edit.setReadOnly(not editable)
        note_edit.setReadOnly(not editable)
        value_label = f"{field.label} ({self._input_type_name(field.input_type)})"
        self.field_form.addRow(value_label, value_edit)
        self.field_form.addRow("備考 (提出対象)", note_edit)
        self._value_edits[field.field_id] = value_edit
        self._note_edits[field.field_id] = note_edit

    def _clear_journal(self) -> None:
        self._journal = None
        self._baseline.clear()
        self._clear_field_widgets()
        self.staff_combo.setEnabled(True)
        self.save_button.setEnabled(False)

    def _clear_field_widgets(self) -> None:
        while self.field_form.rowCount():
            self.field_form.removeRow(0)
        self._value_edits.clear()
        self._note_edits.clear()

    def _current_field_value(self, field_id: str) -> tuple[str | None, str | None]:
        value = self._editor_text(self._value_edits[field_id]) or None
        note = self._editor_text(self._note_edits[field_id]) or None
        return value, note

    @staticmethod
    def _editor_text(editor: QLineEdit | QPlainTextEdit) -> str:
        return editor.text() if isinstance(editor, QLineEdit) else editor.toPlainText()

    def _selected_date(self) -> date:
        return self._date_from_qdate(self.business_date_edit.date())

    @staticmethod
    def _date_from_qdate(selected: QDate) -> date:
        return date(selected.year(), selected.month(), selected.day())

    def _selected_client_is_active(self) -> bool:
        index = self.client_combo.currentIndex()
        return index >= 0 and bool(self.client_combo.itemData(index, _CLIENT_ACTIVE_ROLE))

    @staticmethod
    def _input_type_name(input_type: str) -> str:
        return {"time": "時刻", "text": "テキスト", "number": "数値"}.get(input_type, input_type)
