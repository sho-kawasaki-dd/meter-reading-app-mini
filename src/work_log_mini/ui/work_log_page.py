from __future__ import annotations

import html
import json
import logging
from datetime import date, time, timedelta

from PySide6.QtCore import QDate, QModelIndex, QPersistentModelIndex, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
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
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import (
    IncidentInput,
    IncidentRecord,
    JournalFieldInput,
    JournalFieldRecord,
    JournalListRecord,
    JournalMeterComparisonState,
    JournalMeterItemComparison,
    JournalMeterItemRecord,
    JournalMeterItemReviewInput,
    JournalRecord,
    JournalSearchHit,
    JournalSearchMatch,
    JournalSearchQuery,
    MeterImportPreviewItem,
    MeterSettingsService,
    WorkLogPageService,
)
from work_log_mini.core.errors import IncidentConfirmationRequired, WorkLogError
from work_log_mini.core.journal_search import parse_search_terms
from work_log_mini.ui.handover_dialog import HandoverDialog
from work_log_mini.ui.incident_dialog import IncidentEditorDialog
from work_log_mini.ui.meter_settings_dialog import MeterSettingsDialog
from work_log_mini.ui.settings_dialog import WorkLogSettingsDialog
from work_log_mini.ui.template_dialog import TemplateEditorDialog

logger = logging.getLogger(__name__)
_CLIENT_ACTIVE_ROLE = Qt.ItemDataRole.UserRole + 1
_JOURNAL_DATE_ROLE = Qt.ItemDataRole.UserRole + 2
_INCIDENT_ID_ROLE = Qt.ItemDataRole.UserRole + 3
_JOURNAL_SEARCH_HIT_ROLE = Qt.ItemDataRole.UserRole + 4
_METER_ITEM_ROLE = Qt.ItemDataRole.UserRole + 5
_METER_PURPOSE = {"operational": "業務", "billing": "請求", "audit": "監査"}
_ATTENTION_STYLE = (
    "QLabel { background: #fff4ce; color: #5c3c00; border: 1px solid #d39e00; "
    "padding: 6px; font-weight: bold; }"
)
_NORMAL_NOTICE_STYLE = "QLabel { padding: 6px; }"
_ERROR_STYLE = (
    "QLabel { background: #fde7e9; color: #8a1f11; border: 1px solid #c50f1f; "
    "padding: 6px; font-weight: bold; }"
)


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
        selected: list[MeterImportPreviewItem] = []
        for index in range(self.items.count()):
            row = self.items.item(index)
            if row.checkState() == Qt.CheckState.Checked:
                selected.append(self._preview[index])
        return tuple(selected)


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
    ) -> None:
        super().__init__()
        self._service = service
        self._meter_settings_service = meter_settings_service
        self._journal: JournalRecord | None = None
        self._baseline: dict[str, tuple[str | None, str | None]] = {}
        self._value_edits: dict[str, QLineEdit | QPlainTextEdit] = {}
        self._note_edits: dict[str, QPlainTextEdit] = {}
        self._previous_client_id: str | None = None
        self._meter_items: list[JournalMeterItemRecord] = []
        self._meter_baseline: list[JournalMeterItemRecord] = []
        self._meter_comparisons: dict[str, JournalMeterItemComparison] = {}
        self._pending_meter_reviews: list[JournalMeterItemReviewInput] = []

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

        self.field_container = QWidget(self)
        self.field_form = QFormLayout(self.field_container)
        self.field_scroll = QScrollArea(self)
        self.field_scroll.setWidgetResizable(True)
        self.field_scroll.setWidget(self.field_container)

        self.client_combo.currentIndexChanged.connect(self._client_changed)
        self.business_date_edit.dateChanged.connect(self._business_date_changed)
        self.search_journals_button.clicked.connect(self._apply_journal_search)
        self.journal_search_edit.returnPressed.connect(self._apply_journal_search)
        self.all_period_checkbox.toggled.connect(self._all_period_toggled)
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
        self.meter_import_button.clicked.connect(self._import_meter)
        self.meter_recompare_button.clicked.connect(self._recompare_meter_items)
        self.meter_update_button.clicked.connect(self._update_meter_item)
        self.meter_keep_button.clicked.connect(self._keep_meter_item)
        self.meter_remove_button.clicked.connect(self._remove_meter_item)
        self.meter_show_hidden.toggled.connect(self._render_meter_items)
        self.meter_list.currentRowChanged.connect(self._meter_selection_changed)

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
        journal_search.addWidget(self.all_period_checkbox)
        journal_search.addWidget(QLabel("記載事項", self))
        journal_search.addWidget(self.journal_search_edit, 1)
        journal_search.addWidget(self.search_journals_button)

        incident_actions = QHBoxLayout()
        incident_actions.addWidget(self.add_incident_button)
        incident_actions.addWidget(self.edit_incident_button)
        incident_actions.addWidget(self.delete_incident_button)
        incident_actions.addStretch(1)

        meter_actions = QHBoxLayout()
        meter_actions.addWidget(QLabel("検針データ", self))
        meter_actions.addWidget(self.meter_import_button)
        meter_actions.addWidget(self.meter_recompare_button)
        meter_actions.addWidget(self.meter_update_button)
        meter_actions.addWidget(self.meter_keep_button)
        meter_actions.addWidget(self.meter_remove_button)
        meter_actions.addWidget(self.meter_show_hidden)
        meter_actions.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addLayout(saver_layout)
        layout.addWidget(self.staff_warning_label)
        layout.addWidget(handover_notice)
        layout.addLayout(selectors)
        layout.addWidget(QLabel("日誌一覧", self))
        layout.addLayout(journal_search)
        layout.addWidget(self.search_notice_label)
        layout.addWidget(self.search_result_label)
        layout.addWidget(self.journal_list, 1)
        layout.addWidget(QLabel("個別対応事項 (選択中の業務日と重なる事項)", self))
        layout.addWidget(self.incident_list, 1)
        layout.addLayout(incident_actions)
        layout.addLayout(meter_actions)
        layout.addWidget(self.meter_summary)
        layout.addWidget(self.meter_list, 1)
        layout.addWidget(self.field_scroll, 2)
        layout.addWidget(self.status_label)
        self.journal_list.setItemDelegate(_JournalSearchDelegate(self.journal_list))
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
            self._update_journal_search_widgets()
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
        return (
            any(
                self._current_field_value(field_id) != values
                for field_id, values in self._baseline.items()
            )
            or self._meter_items != self._meter_baseline
            or bool(self._pending_meter_reviews)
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
        self._refresh_meter_actions()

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
        self._journal = self._service.save_journal(
            self._journal.journal_id,
            fields,
            staff_id,
            self._meter_items,
            self._pending_meter_reviews,
        )
        self._populate_journal(self._journal)
        self._refresh_journal_list(select_date=self._journal.business_date)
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

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._journal is not None:
            self._recompare_meter_items()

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
            created = journal is None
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
            if created:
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
        except WorkLogError as error:
            QMessageBox.warning(self, "保存できません", error.message)
        except Exception:
            logger.exception("テンプレートを保存できませんでした")
            QMessageBox.critical(self, "保存できません", "テンプレートの保存に失敗しました。")

    def _edit_settings(self) -> None:
        try:
            dialog = WorkLogSettingsDialog(self._service.get_max_photo_count(), self)
            client_id = self.client_combo.currentData()
            dialog.meter_settings_button.setEnabled(
                isinstance(client_id, str) and self._meter_settings_service is not None
            )
            dialog.meter_settings_button.clicked.connect(self._edit_meter_settings)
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
        self._update_journal_search_widgets()
        if not isinstance(client_id, str):
            self.journal_list.clear()
            self.search_result_label.clear()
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
        for journal in journals:
            item = QListWidgetItem(
                f"{journal.business_date.isoformat()}　版 {journal.revision}　"
                f"最終変更: {journal.updated_by_name}"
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
        self._meter_items = self._service.get_journal_meter_items(journal.journal_id)
        self._meter_baseline = list(self._meter_items)
        self._pending_meter_reviews.clear()
        self.meter_import_button.setEnabled(editable)
        self.meter_remove_button.setEnabled(editable)
        self.meter_recompare_button.setEnabled(bool(self._meter_items))
        self._recompare_meter_items()
        self._render_meter_items()
        for field in journal.fields:
            self._add_journal_field(field, editable)
        self._baseline = {field.field_id: (field.value, field.note) for field in journal.fields}
        self.save_button.setEnabled(editable)
        self.status_label.setText(
            f"{journal.business_date.isoformat()}　版 {journal.revision}　"
            f"最終変更: {journal.updated_by_name} ({journal.updated_at} UTC)"
        )

    def _render_meter_items(self, _checked: bool = False) -> None:
        self.meter_list.clear()
        hidden_count = 0
        try:
            for item in self._meter_items:
                value: dict[str, object] = json.loads(item.value_json)
                is_hidden = value.get("status") == "検針日以外"
                hidden_count += int(is_hidden)
                comparison = self._meter_comparisons.get(item.journal_meter_item_id)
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
                    f"{item.label} / {_METER_PURPOSE[item.purpose]} / "
                    f"{item.period_start_date}〜{item.period_end_date} (終了日を除く)\n"
                    + "\n".join(lines)
                )
                row.setData(_METER_ITEM_ROLE, item.journal_meter_item_id)
                row.setToolTip("\n".join(lines))
                self.meter_list.addItem(row)
        except (ValueError, KeyError, TypeError):
            logger.exception("検針データの写しを表示できませんでした")
            QMessageBox.critical(self, "表示できません", "検針データの写しを表示できません。")
            return
        self.meter_summary.setText(f"検針日以外: {hidden_count} 件")
        self._refresh_meter_actions()

    def _recompare_meter_items(self) -> None:
        if self._journal is None:
            self._meter_comparisons.clear()
            self._render_meter_items()
            return
        try:
            comparisons = self._service.recompare_journal_meter_items(self._journal.journal_id)
            self._meter_comparisons = {
                item.item.journal_meter_item_id: item for item in comparisons
            }
        except WorkLogError as error:
            self._meter_comparisons.clear()
            self.status_label.setText(error.message)
        except Exception:
            logger.exception("検針データを再確認できませんでした")
            self._meter_comparisons.clear()
            self.status_label.setText("検針データの再確認に失敗しました。")
        self._render_meter_items()

    def _refresh_meter_actions(self) -> None:
        row = self.meter_list.currentItem()
        item_id = row.data(_METER_ITEM_ROLE) if row is not None else None
        comparison = self._meter_comparisons.get(item_id) if isinstance(item_id, str) else None
        editable = self._journal is not None and self._selected_client_is_active()
        has_saver = isinstance(self.staff_combo.currentData(), str)
        self.meter_recompare_button.setEnabled(bool(self._meter_items))
        self.meter_update_button.setEnabled(
            editable and comparison is not None and comparison.can_update
        )
        self.meter_keep_button.setEnabled(
            editable
            and has_saver
            and comparison is not None
            and comparison.state is not JournalMeterComparisonState.RETRIEVAL_FAILED
            and comparison.state is not JournalMeterComparisonState.MATCH
            and not comparison.confirmed
        )

    def _meter_selection_changed(self, _row: int) -> None:
        self._refresh_meter_actions()

    def _update_meter_item(self) -> None:
        if self._journal is None or not self._selected_client_is_active():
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
            QMessageBox.warning(self, "更新できません", error.message)
        except Exception:
            logger.exception("検針データを最新値に更新できませんでした")
            QMessageBox.critical(self, "更新できません", "最新値への更新に失敗しました。")

    def _keep_meter_item(self) -> None:
        if self._journal is None or not self._selected_client_is_active():
            return
        row = self.meter_list.currentItem()
        item_id = row.data(_METER_ITEM_ROLE) if row is not None else None
        comparison = self._meter_comparisons.get(item_id) if isinstance(item_id, str) else None
        staff_id = self.staff_combo.currentData()
        if comparison is None or not isinstance(staff_id, str):
            return
        try:
            self._service.keep_journal_meter_item(self._journal.journal_id, comparison, staff_id)
            self._recompare_meter_items()
            self.status_label.setText("現状維持を確認済みとして記録しました。")
        except WorkLogError as error:
            QMessageBox.warning(self, "確認できません", error.message)
        except Exception:
            logger.exception("検針データの確認を記録できませんでした")
            QMessageBox.critical(self, "確認できません", "確認記録の保存に失敗しました。")

    def _import_meter(self) -> None:
        if self._journal is None or not self._selected_client_is_active():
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
            QMessageBox.warning(self, "取込できません", error.message)
        except Exception:
            logger.exception("検針データを取り込めませんでした")
            QMessageBox.critical(self, "取込できません", "検針データの取込に失敗しました。")

    def _remove_meter_item(self) -> None:
        if self._journal is None or not self._selected_client_is_active():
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
        self._meter_items.clear()
        self._meter_baseline.clear()
        self._meter_comparisons.clear()
        self._pending_meter_reviews.clear()
        self.meter_list.clear()
        self.meter_summary.clear()
        self.meter_import_button.setEnabled(False)
        self.meter_recompare_button.setEnabled(False)
        self.meter_update_button.setEnabled(False)
        self.meter_keep_button.setEnabled(False)
        self.meter_remove_button.setEnabled(False)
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
