from __future__ import annotations

import html
import logging
from collections.abc import Callable
from datetime import date
from pathlib import Path

from PySide6.QtCore import QDate, QModelIndex, QPersistentModelIndex, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import (
    JournalListRecord,
    JournalRecord,
    JournalSearchHit,
    JournalSearchMatch,
    JournalSearchQuery,
    MeterSettingsService,
    WorkLogPageService,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.journal_search import parse_search_terms
from work_log_mini.core.mail_service import MailService
from work_log_mini.core.output_service import JournalOutputService
from work_log_mini.core.shift_contracts import ShiftSettingsService
from work_log_mini.core.weather_contracts import WeatherStationSettingsService
from work_log_mini.mail_compose.thunderbird import ThunderbirdComposer
from work_log_mini.ui.handover_dialog import HandoverDialog
from work_log_mini.ui.journal_editor_dialog import JournalEditorDialog
from work_log_mini.ui.mail_history_dialog import MailHistoryDialog
from work_log_mini.ui.mail_settings_dialog import MailSettingsDialog
from work_log_mini.ui.meter_settings_dialog import MeterSettingsDialog
from work_log_mini.ui.output_dialog import OutputDialog, OutputDirectory, mail_status_text
from work_log_mini.ui.settings_dialog import WorkLogSettingsDialog
from work_log_mini.ui.shift_settings_dialog import ShiftSettingsDialog
from work_log_mini.ui.template_dialog import TemplateEditorDialog
from work_log_mini.ui.thunderbird_settings_dialog import ThunderbirdSettingsDialog
from work_log_mini.ui.weather_settings_dialog import WeatherStationSettingsDialog

logger = logging.getLogger(__name__)
_CLIENT_ACTIVE_ROLE = Qt.ItemDataRole.UserRole + 1
_JOURNAL_DATE_ROLE = Qt.ItemDataRole.UserRole + 2
_JOURNAL_SEARCH_HIT_ROLE = Qt.ItemDataRole.UserRole + 4
_ERROR_STYLE = (
    "QLabel { background: #fde7e9; color: #8a1f11; border: 1px solid #c50f1f; "
    "padding: 6px; font-weight: bold; }"
)
_ATTENTION_STYLE = (
    "QLabel { background: #fff4ce; color: #5c3c00; border: 1px solid #d39e00; "
    "padding: 6px; font-weight: bold; }"
)
_NORMAL_NOTICE_STYLE = "QLabel { padding: 6px; }"


class _JournalSearchDelegate(QStyledItemDelegate):
    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        hit = index.data(_JOURNAL_SEARCH_HIT_ROLE)
        if not isinstance(hit, JournalSearchHit):
            super().paint(painter, option, index)
            return

        item_option = QStyleOptionViewItem(option)
        self.initStyleOption(item_option, index)
        display_text = item_option.text
        item_option.text = ""
        style = item_option.widget.style() if item_option.widget else None
        if style is None:
            super().paint(painter, option, index)
            return
        style.drawControl(
            QStyle.ControlElement.CE_ItemViewItem,
            item_option,
            painter,
            item_option.widget,
        )
        text_rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemText,
            item_option,
            item_option.widget,
        )
        painter.save()
        painter.setClipRect(text_rect)
        selected = bool(item_option.state & QStyle.StateFlag.State_Selected)
        color_role = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        painter.setPen(item_option.palette.color(color_role))
        painter.setFont(item_option.font)
        line_height = item_option.fontMetrics.height()
        first_baseline = text_rect.top() + max(
            line_height, (text_rect.height() - line_height) // 2 + line_height // 2
        )
        first_line = item_option.fontMetrics.elidedText(
            display_text,
            Qt.TextElideMode.ElideRight,
            text_rect.width(),
        )
        painter.drawText(text_rect.left(), first_baseline, first_line)

        second_line, prefix_length, highlight_ranges = _search_hit_display_line(hit)
        suffix = f"　ほか {len(hit.matches) - 1} 件" if len(hit.matches) > 1 else ""
        content_line = second_line[: -len(suffix)] if suffix else second_line
        suffix_width = item_option.fontMetrics.horizontalAdvance(suffix)
        content_width = max(0, text_rect.width() - suffix_width)
        elided_line = item_option.fontMetrics.elidedText(
            content_line,
            Qt.TextElideMode.ElideRight,
            content_width,
        )
        visible_length = (
            len(elided_line) if elided_line == content_line else max(0, len(elided_line) - 1)
        )
        second_baseline = first_baseline + line_height
        _draw_search_line(
            painter,
            text_rect.left(),
            second_baseline,
            elided_line[:visible_length],
            prefix_length=prefix_length,
            highlight_ranges=highlight_ranges,
            color=item_option.palette.color(color_role),
        )
        if elided_line != content_line:
            painter.setFont(item_option.font)
            painter.drawText(
                text_rect.left()
                + item_option.fontMetrics.horizontalAdvance(elided_line[:visible_length]),
                second_baseline,
                "…",
            )
        if suffix:
            painter.setFont(item_option.font)
            painter.drawText(
                text_rect.right() - suffix_width + 1,
                second_baseline,
                suffix,
            )
        painter.restore()

    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> QSize:
        if isinstance(index.data(_JOURNAL_SEARCH_HIT_ROLE), JournalSearchHit):
            return QSize(option.rect.width(), option.fontMetrics.height() * 2 + 8)
        return super().sizeHint(option, index)


def _search_hit_display_line(
    hit: JournalSearchHit,
) -> tuple[str, int, tuple[tuple[int, int], ...]]:
    first_match = hit.matches[0]
    prefix = f"{first_match.display_name}: "
    extra_count = len(hit.matches) - 1
    suffix = f"　ほか {extra_count} 件" if extra_count else ""
    return prefix + first_match.excerpt + suffix, len(prefix), first_match.highlight_ranges


def _draw_search_line(
    painter: QPainter,
    x: int,
    baseline: int,
    text: str,
    *,
    prefix_length: int,
    highlight_ranges: tuple[tuple[int, int], ...],
    color: QColor,
) -> None:
    base_font = QFont(painter.font())
    highlighted_font = QFont(base_font)
    highlighted_font.setBold(True)
    highlight_ranges = tuple(
        (prefix_length + start, prefix_length + end) for start, end in highlight_ranges
    )
    index = 0
    while index < len(text):
        highlighted = any(start <= index < end for start, end in highlight_ranges)
        end = index + 1
        while (
            end < len(text)
            and any(start <= end < stop for start, stop in highlight_ranges) == highlighted
        ):
            end += 1
        segment = text[index:end]
        painter.setFont(highlighted_font if highlighted else base_font)
        metrics = painter.fontMetrics()
        if highlighted:
            width = metrics.horizontalAdvance(segment)
            painter.fillRect(
                x,
                baseline - metrics.ascent(),
                width,
                metrics.height(),
                QColor("#fff2a8"),
            )
        painter.setPen(color)
        painter.drawText(x, baseline, segment)
        x += metrics.horizontalAdvance(segment)
        index = end
    painter.setFont(base_font)


def _search_match_tooltip(hit: JournalSearchHit) -> str:
    lines = [f"最終変更日時: {html.escape(hit.updated_at)}"]
    for match in hit.matches[:20]:
        escaped_excerpt = _highlighted_excerpt_html(match)
        lines.append(f"<b>{html.escape(match.display_name)}</b>: {escaped_excerpt}")
    if len(hit.matches) > 20:
        lines.append(f"ほか {len(hit.matches) - 20} 件")
    return "<br>".join(lines)


def _highlighted_excerpt_html(match: JournalSearchMatch) -> str:
    parts: list[str] = []
    position = 0
    for start, end in match.highlight_ranges:
        parts.append(html.escape(match.excerpt[position:start]))
        parts.append(
            f'<span style="background-color:#fff2a8;font-weight:700;">'
            f"{html.escape(match.excerpt[start:end])}</span>"
        )
        position = end
    parts.append(html.escape(match.excerpt[position:]))
    return "".join(parts)


class WorkLogPage(QWidget):
    def __init__(
        self,
        service: WorkLogPageService,
        *,
        meter_settings_service: MeterSettingsService | None = None,
        weather_settings_service: WeatherStationSettingsService | None = None,
    ) -> None:
        super().__init__()
        self._service = service
        self._meter_settings_service = meter_settings_service
        self._weather_settings_service = weather_settings_service
        self._shift_settings_service: ShiftSettingsService | None = None
        self._output_service: JournalOutputService | None = None
        self._mail_service: MailService | None = None
        self._thunderbird_composer: ThunderbirdComposer | None = None
        self._read_thunderbird_settings: Callable[[], tuple[Path | None, Path | None]] | None = None
        self._save_thunderbird_settings: Callable[[Path | None, Path | None], None] | None = None
        self._output_directory = OutputDirectory()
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
        business_date = service.business_date_today()
        today = QDate(business_date.year, business_date.month, business_date.day)
        self.business_date_edit.setDate(today)
        self.list_start_date_edit.setDate(today.addMonths(-1))
        self.list_end_date_edit.setDate(today)
        self.all_period_checkbox = QCheckBox("全期間", self)
        self.journal_search_edit = QLineEdit(self)
        self.journal_search_edit.setPlaceholderText("記載事項")
        self.search_journals_button = QPushButton("検索", self)
        self.search_result_label = QLabel(self)
        self.search_result_label.setWordWrap(True)
        self.search_result_label.setTextFormat(Qt.TextFormat.PlainText)
        self.search_notice_label = QLabel("保存済みの内容を検索します。", self)
        self._applied_start_date = self._date_from_qdate(self.list_start_date_edit.date())
        self._applied_end_date = self._date_from_qdate(self.list_end_date_edit.date())
        self._applied_search_text = ""
        self._applied_all_period = False
        self.staff_combo = QComboBox(self)
        self.staff_warning_label = QLabel(
            "操作・保存担当者を選択してください。日誌・個別対応事項・申し送りの変更に必要です。",
            self,
        )
        self.staff_warning_label.setWordWrap(True)
        self.staff_warning_label.setStyleSheet(_ERROR_STYLE)
        self.open_button = QPushButton("表示・作成", self)
        self.month_edit = QDateEdit(self)
        self.month_edit.setDisplayFormat("yyyy-MM")
        self.month_edit.setDate(today.addMonths(-1))
        self.monthly_output_button = QPushButton("月次 PDF 出力", self)
        self.monthly_output_button.setEnabled(False)
        self.template_button = QPushButton("クライアント別テンプレート設定", self)
        self.template_button.setToolTip(
            "選択中のクライアントの記入欄を設定します。他のクライアントには影響しません。"
        )
        self.settings_button = QPushButton("業務日誌設定", self)
        self.shift_settings_button = QPushButton("日報シフト設定", self)
        self.shift_settings_button.setVisible(False)
        self.mail_history_button = QPushButton("メール送付履歴", self)
        self.mail_history_button.setEnabled(False)
        self.mail_history_button.setVisible(False)
        self.journal_list = QListWidget(self)
        self.handover_viewer_combo = QComboBox(self)
        self.handover_summary_label = QLabel(self)
        self.handover_summary_label.setWordWrap(True)
        self.open_handover_button = QPushButton("申し送りを開く", self)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)

        self.client_combo.currentIndexChanged.connect(self._client_changed)
        self.search_journals_button.clicked.connect(self._apply_journal_search)
        self.journal_search_edit.returnPressed.connect(self._apply_journal_search)
        self.all_period_checkbox.toggled.connect(self._all_period_toggled)
        self.open_button.clicked.connect(self._open_selected_date)
        self.monthly_output_button.clicked.connect(self._output_monthly)
        self.template_button.clicked.connect(self._edit_template)
        self.settings_button.clicked.connect(self._edit_settings)
        self.shift_settings_button.clicked.connect(self._edit_shift_settings)
        self.mail_history_button.clicked.connect(self._open_mail_history)
        self.journal_list.itemActivated.connect(self._open_listed_journal)
        self.handover_viewer_combo.currentIndexChanged.connect(self._handover_viewer_changed)
        self.staff_combo.currentIndexChanged.connect(self._staff_changed)
        self.open_handover_button.clicked.connect(self._open_handover_dialog)

        client_selector = QHBoxLayout()
        client_selector.addWidget(QLabel("クライアント", self))
        client_selector.addWidget(self.client_combo, 1)
        client_selector.addWidget(self.template_button)

        business_date_label = QLabel("表示・作成する業務日", self)
        business_date_label.setBuddy(self.business_date_edit)
        journal_opener = QHBoxLayout()
        journal_opener.addWidget(business_date_label)
        journal_opener.addWidget(self.business_date_edit)
        journal_opener.addWidget(self.open_button)
        journal_opener.addWidget(QLabel("出力対象月", self))
        journal_opener.addWidget(self.month_edit)
        journal_opener.addWidget(self.monthly_output_button)
        journal_opener.addStretch(1)

        saver_layout = QHBoxLayout()
        saver_layout.addWidget(QLabel("操作・保存担当者 (値・備考は提出対象)", self))
        saver_layout.addWidget(self.staff_combo)
        saver_layout.addStretch(1)
        saver_layout.addWidget(self.mail_history_button)
        saver_layout.addWidget(self.shift_settings_button)
        saver_layout.addWidget(self.settings_button)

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

        search_period_label = QLabel("一覧・検索の期間", self)
        search_period_label.setBuddy(self.list_start_date_edit)
        journal_search = QHBoxLayout()
        journal_search.addWidget(search_period_label)
        journal_search.addWidget(self.list_start_date_edit)
        journal_search.addWidget(QLabel("〜", self))
        journal_search.addWidget(self.list_end_date_edit)
        journal_search.addWidget(self.all_period_checkbox)
        journal_search.addWidget(QLabel("記載事項", self))
        journal_search.addWidget(self.journal_search_edit, 1)
        journal_search.addWidget(self.search_journals_button)

        layout = QVBoxLayout(self)
        layout.addLayout(saver_layout)
        layout.addWidget(self.staff_warning_label)
        layout.addWidget(handover_notice)
        layout.addLayout(client_selector)
        layout.addLayout(journal_opener)
        layout.addWidget(QLabel("日誌一覧", self))
        layout.addLayout(journal_search)
        layout.addWidget(self.search_notice_label)
        layout.addWidget(self.search_result_label)
        layout.addWidget(self.journal_list, 1)
        layout.addWidget(self.status_label)
        self.journal_list.setItemDelegate(_JournalSearchDelegate(self.journal_list))
        self.reload()

    def set_output_service(self, service: JournalOutputService) -> None:
        self._output_service = service
        self.monthly_output_button.setEnabled(self.client_combo.currentIndex() >= 0)
        self._refresh_journal_list()

    def set_shift_settings_service(self, service: ShiftSettingsService | None) -> None:
        self._shift_settings_service = service
        self.shift_settings_button.setVisible(service is not None)
        self.shift_settings_button.setEnabled(service is not None)

    def set_mail_service(self, service: MailService | None) -> None:
        self._mail_service = service
        self.mail_history_button.setVisible(service is not None)
        self.mail_history_button.setEnabled(service is not None)
        self._refresh_mail_history_count()
        self._refresh_journal_list()

    def set_thunderbird_settings(
        self,
        composer: ThunderbirdComposer,
        read: Callable[[], tuple[Path | None, Path | None]],
        save: Callable[[Path | None, Path | None], None],
    ) -> None:
        self._thunderbird_composer = composer
        self._read_thunderbird_settings = read
        self._save_thunderbird_settings = save

    def _refresh_mail_history_count(self) -> None:
        if self._mail_service is None:
            return
        try:
            count = len(self._mail_service.list_dispatches(unconfirmed_only=True))
            self.mail_history_button.setText(f"メール送付履歴 (未確認 {count})")
        except WorkLogError as error:
            self.mail_history_button.setText("メール送付履歴 (件数確認不可)")
            self.status_label.setText(error.message)
        except Exception:
            logger.error("メール送付履歴の件数を確認できませんでした")
            self.mail_history_button.setText("メール送付履歴 (件数確認不可)")
            QMessageBox.critical(self, "履歴を確認できません", "未確認件数の確認に失敗しました。")

    def _open_mail_history(self) -> None:
        if self._mail_service is None or self._mail_service.is_launching():
            return
        staff_id = self.staff_combo.currentData()
        try:
            dialog = MailHistoryDialog(
                self._mail_service,
                self._service,
                staff_id if isinstance(staff_id, str) else None,
                self,
            )
            dialog.exec()
        except WorkLogError as error:
            QMessageBox.warning(self, "履歴を開けません", error.message)
        except Exception:
            logger.error("メール送付履歴を開けませんでした")
            QMessageBox.critical(self, "履歴を開けません", "メール送付履歴を開けませんでした。")
        finally:
            self._refresh_mail_history_count()
            self._refresh_journal_list()

    def reload(self) -> None:
        self._refresh_mail_history_count()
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
            self.client_combo.setEnabled(False)
            self._update_journal_search_widgets()
            self.template_button.setEnabled(False)
            self.open_button.setEnabled(False)
            self.monthly_output_button.setEnabled(False)
            self.status_label.setText(
                "クライアントが登録されていません。共通設定から登録してください。"
            )
            return
        self.client_combo.setEnabled(True)
        self.open_button.setEnabled(True)
        self.monthly_output_button.setEnabled(self._output_service is not None)
        self._refresh_client_view()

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

    def _client_changed(self, _index: int) -> None:
        new_client_id = self.client_combo.currentData()
        if new_client_id == self._previous_client_id:
            return
        self._previous_client_id = new_client_id
        self._refresh_client_view()

    def _open_selected_date(self) -> None:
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
            self._show_journal_dialog(journal)
        except WorkLogError as error:
            QMessageBox.warning(self, "日誌を開けません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("業務日誌を開けませんでした")
            QMessageBox.critical(self, "日誌を開けません", "業務日誌の読み込みに失敗しました。")
        finally:
            self._refresh_journal_list(select_date=business_date)

    def _open_listed_journal(self, item: QListWidgetItem) -> None:
        business_date = item.data(_JOURNAL_DATE_ROLE)
        client_id = self.client_combo.currentData()
        if not isinstance(business_date, date) or not isinstance(client_id, str):
            return
        self.business_date_edit.blockSignals(True)
        self.business_date_edit.setDate(
            QDate(business_date.year, business_date.month, business_date.day)
        )
        self.business_date_edit.blockSignals(False)
        try:
            journal = self._service.get_journal(client_id, business_date)
            if journal is None:
                raise WorkLogError("日誌が見つかりません。画面を再読み込みしてください。")
            self._show_journal_dialog(journal)
        except WorkLogError as error:
            QMessageBox.warning(self, "日誌を開けません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("業務日誌を開けませんでした")
            QMessageBox.critical(self, "日誌を開けません", "業務日誌の読み込みに失敗しました。")
        finally:
            self._refresh_journal_list(select_date=business_date)

    def _show_journal_dialog(self, journal: JournalRecord) -> None:
        selected_staff_id = self.staff_combo.currentData()
        shift_integration_enabled = bool(getattr(self._service, "shift_integration_enabled", False))
        client_id = self.client_combo.currentData()
        shift_auto_import_enabled = (
            self._service.get_client_shift_setting(client_id)
            if shift_integration_enabled and isinstance(client_id, str)
            else False
        )
        dialog = JournalEditorDialog(
            self._service,
            journal,
            client_name=self.client_combo.currentText(),
            client_is_active=self._selected_client_is_active(),
            staff=self._service.list_staff(),
            selected_staff_id=(selected_staff_id if isinstance(selected_staff_id, str) else None),
            output_service=self._output_service,
            output_directory=self._output_directory,
            mail_service=self._mail_service,
            shift_integration_enabled=shift_integration_enabled,
            shift_auto_import_enabled=shift_auto_import_enabled,
            parent=self,
        )
        try:
            dialog.exec()
        finally:
            staff_id = dialog.selected_staff_id()
            staff_index = self.staff_combo.findData(staff_id)
            if staff_index >= 0:
                self.staff_combo.setCurrentIndex(staff_index)
            self._refresh_mail_history_count()

    def _output_monthly(self) -> None:
        service = self._output_service
        client_id = self.client_combo.currentData()
        staff_id = self.staff_combo.currentData()
        if service is None or not isinstance(client_id, str):
            return
        if not isinstance(staff_id, str):
            QMessageBox.warning(self, "出力できません", "出力担当者を選択してください。")
            return
        month = self.month_edit.date()
        dialog = OutputDialog(
            service,
            client_id,
            date(month.year(), month.month(), 1),
            "monthly_pdf",
            staff_id,
            self._output_directory,
            self,
        )
        dialog.exec()
        self._refresh_journal_list()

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
        except WorkLogError as error:
            QMessageBox.warning(self, "保存できません", error.message)
        except Exception:
            logger.exception("テンプレートを保存できませんでした")
            QMessageBox.critical(self, "保存できません", "テンプレートの保存に失敗しました。")

    def _edit_settings(self) -> None:
        try:
            available_time = (
                self._weather_settings_service.get_weather_available_time()
                if self._weather_settings_service is not None
                else "06:00"
            )
            dialog = WorkLogSettingsDialog(
                self._service.get_max_photo_count(),
                self,
                weather_available_time=available_time,
            )
            client_id = self.client_combo.currentData()
            dialog.meter_settings_button.setEnabled(
                isinstance(client_id, str) and self._meter_settings_service is not None
            )
            dialog.weather_settings_button.setEnabled(
                isinstance(client_id, str) and self._weather_settings_service is not None
            )
            dialog.mail_settings_button.setEnabled(self._mail_service is not None)
            dialog.thunderbird_settings_button.setEnabled(self._thunderbird_composer is not None)
            dialog.mail_settings_button.setVisible(self._mail_service is not None)
            dialog.thunderbird_settings_button.setVisible(self._thunderbird_composer is not None)
            dialog.meter_settings_button.clicked.connect(self._edit_meter_settings)
            dialog.weather_settings_button.clicked.connect(self._edit_weather_settings)
            dialog.mail_settings_button.clicked.connect(self._edit_mail_settings)
            dialog.thunderbird_settings_button.clicked.connect(self._edit_thunderbird_settings)
            if dialog.exec() != WorkLogSettingsDialog.DialogCode.Accepted:
                return
            self._service.set_max_photo_count(dialog.photo_count_limit())
            if self._weather_settings_service is not None:
                self._weather_settings_service.set_weather_available_time(
                    dialog.weather_available_time()
                )
            self.status_label.setText("業務日誌の設定を保存しました。")
        except WorkLogError as error:
            QMessageBox.warning(self, "設定を保存できません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("業務日誌の設定を保存できませんでした")
            QMessageBox.critical(self, "設定を保存できません", "設定の保存に失敗しました。")

    def _edit_mail_settings(self) -> None:
        if self._mail_service is None:
            return
        client_id = self.client_combo.currentData()
        staff_id = self.staff_combo.currentData()
        try:
            dialog = MailSettingsDialog(
                self._mail_service,
                self._service,
                client_id if isinstance(client_id, str) else None,
                staff_id if isinstance(staff_id, str) else None,
                self,
            )
            dialog.exec()
        except WorkLogError as error:
            QMessageBox.warning(self, "メール設定を開けません", error.message)
        except Exception:
            logger.error("メール設定を開けませんでした")
            QMessageBox.critical(self, "メール設定を開けません", "メール設定を開けませんでした。")

    def _edit_thunderbird_settings(self) -> None:
        composer = self._thunderbird_composer
        read = self._read_thunderbird_settings
        save = self._save_thunderbird_settings
        if composer is None or read is None or save is None:
            return
        try:
            executable, profile = read()
            staff_id = self.staff_combo.currentData()
            dialog = ThunderbirdSettingsDialog(
                composer,
                str(executable) if executable is not None else None,
                str(profile) if profile is not None else None,
                self._service.list_staff(),
                staff_id if isinstance(staff_id, str) else None,
                save,
                self,
            )
            dialog.exec()
        except Exception:
            logger.error("Thunderbird の設定を開けませんでした")
            QMessageBox.critical(self, "設定を開けません", "Thunderbird の設定を開けませんでした。")

    def _edit_weather_settings(self) -> None:
        client_id = self.client_combo.currentData()
        if not isinstance(client_id, str) or self._weather_settings_service is None:
            return
        try:
            dialog = WeatherStationSettingsDialog(
                self._weather_settings_service,
                client_id,
                self.client_combo.currentText(),
                self._selected_client_is_active(),
                self,
            )
            if dialog.exec() == WeatherStationSettingsDialog.DialogCode.Accepted:
                self.status_label.setText("観測地点の設定を保存しました。")
        except WorkLogError as error:
            QMessageBox.warning(self, "観測地点を開けません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("観測地点の設定を開けませんでした")
            QMessageBox.critical(
                self, "観測地点を開けません", "観測地点の設定を読み込めませんでした。"
            )

    def _edit_meter_settings(self) -> None:
        client_id = self.client_combo.currentData()
        if not isinstance(client_id, str) or self._meter_settings_service is None:
            return
        try:
            dialog = MeterSettingsDialog(
                self._meter_settings_service,
                client_id,
                self.client_combo.currentText(),
                self._selected_client_is_active(),
                self,
            )
            dialog.exec()
            self.status_label.setText("検針項目の設定を確認しました。")
        except WorkLogError as error:
            QMessageBox.warning(self, "検針項目を開けません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("検針項目の設定を開けませんでした")
            QMessageBox.critical(
                self, "検針項目を開けません", "検針項目の設定を読み込めませんでした。"
            )

    def _edit_shift_settings(self) -> None:
        service = self._shift_settings_service
        if service is None:
            return
        try:
            dialog = ShiftSettingsDialog(service.list_client_shift_settings(), self)
            if dialog.exec() == ShiftSettingsDialog.DialogCode.Accepted:
                service.save_client_shift_settings(dialog.settings())
                self.status_label.setText("日報シフト設定を保存しました。")
        except WorkLogError as error:
            QMessageBox.warning(self, "日報シフト設定を保存できません", error.message)
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("日報シフト設定を保存できませんでした")
            QMessageBox.critical(
                self, "日報シフト設定を保存できません", "日報シフト設定の保存に失敗しました。"
            )

    def _refresh_client_view(self) -> None:
        client_id = self.client_combo.currentData()
        self._update_journal_search_widgets()
        if not isinstance(client_id, str):
            self.journal_list.clear()
            self.search_result_label.clear()
            self.template_button.setEnabled(False)
            return
        self.template_button.setEnabled(self._selected_client_is_active())
        self._refresh_journal_list()
        self.status_label.setText("業務日を選択して「表示・作成」を押してください。")

    def _all_period_toggled(self, _checked: bool) -> None:
        self._update_journal_search_widgets()

    def _update_journal_search_widgets(self) -> None:
        has_client = isinstance(self.client_combo.currentData(), str)
        self.all_period_checkbox.setEnabled(has_client)
        self.journal_search_edit.setEnabled(has_client)
        self.search_journals_button.setEnabled(has_client)
        date_enabled = has_client and not self.all_period_checkbox.isChecked()
        self.list_start_date_edit.setEnabled(date_enabled)
        self.list_end_date_edit.setEnabled(date_enabled)

    def _apply_journal_search(self) -> None:
        if not isinstance(self.client_combo.currentData(), str):
            return
        all_period = self.all_period_checkbox.isChecked()
        start_date = self._date_from_qdate(self.list_start_date_edit.date())
        end_date = self._date_from_qdate(self.list_end_date_edit.date())
        if not all_period and start_date > end_date:
            self.journal_list.clear()
            self.search_result_label.setText("検索期間の開始日は終了日以前にしてください。")
            self.status_label.setText("検索期間の開始日は終了日以前にしてください。")
            return

        self._applied_all_period = all_period
        self._applied_start_date = None if all_period else start_date
        self._applied_end_date = None if all_period else end_date
        self._applied_search_text = self.journal_search_edit.text()
        self._refresh_journal_list()

    def _refresh_journal_list(self, *, select_date: date | None = None) -> None:
        client_id = self.client_combo.currentData()
        current_item = self.journal_list.currentItem()
        preserve_date = current_item.data(_JOURNAL_DATE_ROLE) if current_item is not None else None
        self.journal_list.clear()
        if not isinstance(client_id, str):
            self.search_result_label.clear()
            return

        try:
            search_terms = parse_search_terms(self._applied_search_text)
        except WorkLogError as error:
            self.search_result_label.setText(f"検索できません: {error.message}")
            return
        search_text = self._applied_search_text.strip()
        hits_by_date: dict[date, JournalSearchHit] = {}
        if search_terms:
            try:
                hits = self._service.search_journals(
                    JournalSearchQuery(
                        client_id,
                        self._applied_start_date,
                        self._applied_end_date,
                        self._applied_search_text,
                    )
                )
            except WorkLogError as error:
                self.search_result_label.setText(f"検索できません: {error.message}")
                return
            except Exception:
                logger.exception("業務日誌を検索できませんでした")
                self.search_result_label.setText("記載事項の検索に失敗しました。")
                QMessageBox.critical(
                    self,
                    "検索できません",
                    "記載事項の検索に失敗しました。",
                )
                return
            hits_by_date = {hit.business_date: hit for hit in hits}
            result_count = len(hits)
            period_label = (
                "全期間"
                if self._applied_all_period
                else f"{self._applied_start_date} ～ {self._applied_end_date}"
            )
            self.search_result_label.setText(
                f"{'該当なし' if result_count == 0 else f'該当 {result_count} 件'}"
                f"　({period_label}・記載事項: 「{search_text}」)"
            )
            journals = [
                JournalListRecord(
                    hit.journal_id,
                    hit.business_date,
                    hit.revision,
                    hit.updated_at,
                    hit.updated_by_name,
                )
                for hit in hits
            ]
        else:
            journals = self._service.list_journals(client_id)
            if not self._applied_all_period:
                journals = [
                    journal
                    for journal in journals
                    if self._applied_start_date is not None
                    and self._applied_end_date is not None
                    and self._applied_start_date <= journal.business_date <= self._applied_end_date
                ]
            period_label = (
                "全期間"
                if self._applied_all_period
                else f"{self._applied_start_date} ～ {self._applied_end_date}"
            )
            self.search_result_label.setText(f"表示 {len(journals)} 件　({period_label})")

        selected_item: QListWidgetItem | None = None
        selected_date = select_date if select_date is not None else preserve_date
        output_error_shown = False
        mail_error_shown = False
        for journal in journals:
            output_status = ""
            if self._output_service is not None:
                try:
                    latest, newer = self._output_service.latest_pdf(journal.journal_id)
                    output_status = (
                        "未出力"
                        if latest is None
                        else f"v{latest.revision} 出力済み"
                        if not newer
                        else f"出力済み v{latest.revision} より新しい"
                    )
                except WorkLogError as error:
                    output_status = f"出力状況を確認できません: {error.message}"
                except Exception:
                    logger.error("日誌の出力状況を確認できませんでした")
                    output_status = "出力状況を確認できません"
                    if not output_error_shown:
                        QMessageBox.critical(self, "出力状況を確認できません", output_status)
                        output_error_shown = True
            mail_status = ""
            if self._mail_service is not None:
                try:
                    status = self._mail_service.dispatch_status(
                        journal.journal_id, journal.revision
                    )
                    mail_status = mail_status_text(status)
                except WorkLogError as error:
                    mail_status = f"送付状況を確認できません: {error.message}"
                except Exception:
                    logger.error("日誌の送付状況を確認できませんでした")
                    mail_status = "送付状況を確認できません"
                    if not mail_error_shown:
                        QMessageBox.critical(self, "送付状況を確認できません", mail_status)
                        mail_error_shown = True
            item = QListWidgetItem(
                f"{journal.business_date.isoformat()}　版 {journal.revision}　"
                f"最終変更: {journal.updated_by_name}"
                + (f"　{output_status}" if output_status else "")
                + (f"　{mail_status}" if mail_status else "")
            )
            item.setData(Qt.ItemDataRole.UserRole, journal.journal_id)
            item.setData(_JOURNAL_DATE_ROLE, journal.business_date)
            hit = hits_by_date.get(journal.business_date)
            if hit is not None:
                item.setData(_JOURNAL_SEARCH_HIT_ROLE, hit)
                item.setToolTip(_search_match_tooltip(hit))
            else:
                item.setToolTip(f"最終変更日時: {journal.updated_at}")
            self.journal_list.addItem(item)
            if selected_date == journal.business_date:
                selected_item = item
        if selected_item is not None:
            self.journal_list.setCurrentItem(selected_item)

    def _selected_date(self) -> date:
        return self._date_from_qdate(self.business_date_edit.date())

    @staticmethod
    def _date_from_qdate(selected: QDate) -> date:
        return date(selected.year(), selected.month(), selected.day())

    def _selected_client_is_active(self) -> bool:
        index = self.client_combo.currentIndex()
        return index >= 0 and bool(self.client_combo.itemData(index, _CLIENT_ACTIVE_ROLE))
