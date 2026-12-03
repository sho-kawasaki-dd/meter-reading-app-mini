from __future__ import annotations

import logging
from datetime import date, time, timedelta

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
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
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import (
    IncidentInput,
    IncidentRecord,
    JournalFieldInput,
    JournalFieldRecord,
    JournalRecord,
    WorkLogPageService,
)
from work_log_mini.core.errors import IncidentConfirmationRequired, WorkLogError
from work_log_mini.ui.handover_dialog import HandoverDialog
from work_log_mini.ui.incident_dialog import IncidentEditorDialog
from work_log_mini.ui.settings_dialog import WorkLogSettingsDialog
from work_log_mini.ui.template_dialog import TemplateEditorDialog

logger = logging.getLogger(__name__)
_CLIENT_ACTIVE_ROLE = Qt.ItemDataRole.UserRole + 1
_JOURNAL_DATE_ROLE = Qt.ItemDataRole.UserRole + 2
_INCIDENT_ID_ROLE = Qt.ItemDataRole.UserRole + 3
_ATTENTION_STYLE = (
    "QLabel { background: #fff4ce; color: #5c3c00; border: 1px solid #d39e00; "
    "padding: 6px; font-weight: bold; }"
)
_NORMAL_NOTICE_STYLE = "QLabel { padding: 6px; }"
_ERROR_STYLE = (
    "QLabel { background: #fde7e9; color: #8a1f11; border: 1px solid #c50f1f; "
    "padding: 6px; font-weight: bold; }"
)


class WorkLogPage(QWidget):
    def __init__(self, service: WorkLogPageService) -> None:
        super().__init__()
        self._service = service
        self._journal: JournalRecord | None = None
        self._baseline: dict[str, tuple[str | None, str | None]] = {}
        self._value_edits: dict[str, QLineEdit | QPlainTextEdit] = {}
        self._note_edits: dict[str, QPlainTextEdit] = {}
        self._previous_client_id: str | None = None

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
        self.staff_warning_label = QLabel(
            "操作・保存担当者を選択してください。日誌・個別対応事項・申し送りの変更に必要です。",
            self,
        )
        self.staff_warning_label.setWordWrap(True)
        self.staff_warning_label.setStyleSheet(_ERROR_STYLE)
        self.open_button = QPushButton("表示・作成", self)
        self.template_button = QPushButton("クライアント別テンプレート設定", self)
        self.template_button.setToolTip(
            "選択中のクライアントの記入欄を設定します。他のクライアントには影響しません。"
        )
        self.settings_button = QPushButton("業務日誌設定", self)
        self.save_button = QPushButton("保存", self)
        self.journal_list = QListWidget(self)
        self.incident_list = QListWidget(self)
        self.add_incident_button = QPushButton("追加", self)
        self.edit_incident_button = QPushButton("編集", self)
        self.delete_incident_button = QPushButton("削除", self)
        self.handover_viewer_combo = QComboBox(self)
        self.handover_summary_label = QLabel(self)
        self.handover_summary_label.setWordWrap(True)
        self.open_handover_button = QPushButton("申し送りを開く", self)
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
        self.handover_viewer_combo.currentIndexChanged.connect(self._handover_viewer_changed)
        self.staff_combo.currentIndexChanged.connect(self._staff_changed)
        self.open_handover_button.clicked.connect(self._open_handover_dialog)

        selectors = QHBoxLayout()
        selectors.addWidget(QLabel("クライアント", self))
        selectors.addWidget(self.client_combo, 1)
        selectors.addWidget(self.template_button)
        selectors.addWidget(QLabel("業務日", self))
        selectors.addWidget(self.business_date_edit)
        selectors.addWidget(self.open_button)

        saver_layout = QHBoxLayout()
        saver_layout.addWidget(QLabel("操作・保存担当者 (値・備考は提出対象)", self))
        saver_layout.addWidget(self.staff_combo)
        saver_layout.addStretch(1)
        saver_layout.addWidget(self.settings_button)
        saver_layout.addWidget(self.save_button)

        handover_notice = QFrame(self)
        handover_notice.setFrameShape(QFrame.Shape.StyledPanel)
        handover_notice_layout = QHBoxLayout(handover_notice)
        handover_title = QLabel("申し送り", handover_notice)
        handover_title.setStyleSheet("font-weight: bold;")
        handover_notice_layout.addWidget(handover_title)
        handover_notice_layout.addWidget(QLabel("閲覧担当者", handover_notice))
        handover_notice_layout.addWidget(self.handover_viewer_combo)
        handover_notice_layout.addWidget(self.handover_summary_label, 1)
        handover_notice_layout.addWidget(self.open_handover_button)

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
        layout.addLayout(saver_layout)
        layout.addWidget(self.staff_warning_label)
        layout.addWidget(handover_notice)
        layout.addLayout(selectors)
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
        self.staff_combo.blockSignals(True)
        self.staff_combo.clear()
        for item in staff:
            self.staff_combo.addItem(item.display_name, item.staff_id)
        preferred_staff_id = self._service.get_last_saved_staff_id()
        staff_index = self.staff_combo.findData(
            selected_staff_id if selected_staff_id is not None else preferred_staff_id
        )
        self.staff_combo.setCurrentIndex(staff_index)
        self.staff_combo.blockSignals(False)
        self._staff_changed(staff_index)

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
        self._refresh_handover_summary()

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

    def _refresh_handover_summary(self) -> None:
        viewer_id = self.handover_viewer_combo.currentData()
        viewer_id = viewer_id if isinstance(viewer_id, str) else None
        try:
            notes = self._service.list_handover_notes(viewer_id, include_completed=False)
            today = self._service.business_date_today()
            overdue_count = sum(
                note.due_date is not None and note.due_date < today for note in notes
            )
            unread_count = (
                self._service.count_unread_handover_notes(viewer_id)
                if viewer_id is not None
                else None
            )
            unread_label = (
                f"未読 {unread_count} 件"
                if unread_count is not None
                else "未読件数は閲覧担当者を選択すると表示"
            )
            self.handover_summary_label.setText(
                f"未完了 {len(notes)} 件・期限切れ {overdue_count} 件・{unread_label}"
            )
            needs_attention = overdue_count > 0 or bool(unread_count)
            self.handover_summary_label.setStyleSheet(
                _ATTENTION_STYLE if needs_attention else _NORMAL_NOTICE_STYLE
            )
        except WorkLogError as error:
            self.handover_summary_label.setText(error.message)
            self.handover_summary_label.setStyleSheet(_ERROR_STYLE)
            logger.warning("申し送りを読み込めませんでした: %s", error.message)
        except Exception:
            logger.exception("申し送りを読み込めませんでした")
            self.handover_summary_label.setText("申し送りの読み込みに失敗しました。")
            self.handover_summary_label.setStyleSheet(_ERROR_STYLE)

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
        self._refresh_handover_summary()

    def _staff_changed(self, _index: int) -> None:
        self.staff_warning_label.setVisible(not isinstance(self.staff_combo.currentData(), str))

    def _open_handover_dialog(self) -> None:
        actor_id = self.staff_combo.currentData()
        viewer_id = self.handover_viewer_combo.currentData()
        dialog = HandoverDialog(
            self._service,
            actor_id=actor_id if isinstance(actor_id, str) else None,
            actor_name=self.staff_combo.currentText(),
            viewer_id=viewer_id if isinstance(viewer_id, str) else None,
            viewer_name=self.handover_viewer_combo.currentText(),
            parent=self,
        )
        try:
            dialog.exec()
        finally:
            self._refresh_handover_summary()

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
                client_name=self.client_combo.currentText(),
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
