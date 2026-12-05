from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from building_manager_mini.core.backup_bundle import (
    BackupBundleError,
    BundleLineageChoiceRequired,
    classify_restore_source,
)
from building_manager_mini.core.backup_restore_service import (
    BackupRestoreService,
    BackupRestoreSession,
    LegacyRestoreSession,
    RestoreSession,
)
from building_manager_mini.core.legacy_restore import (
    AddNewStaff,
    LegacyRestoreChoices,
    LegacyRestorePlanError,
    LegacySeriesChoice,
    MatchExistingStaff,
    build_legacy_restore_plan,
    unresolved_legacy_staff,
)
from building_manager_mini.core.settings_contracts import CommonSettingsError

logger = logging.getLogger(__name__)


class BackupRestoreDialog(QDialog):
    def __init__(
        self,
        service: BackupRestoreService,
        *,
        request_restore: Callable[[RestoreSession], None],
        restore_only_reason: str | None = None,
        restore_only_required_database_ids: frozenset[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._request_restore = request_restore
        self._session: BackupRestoreSession | None = None
        self._restore_only = restore_only_reason is not None
        self._restore_only_required_database_ids = restore_only_required_database_ids
        self.setWindowTitle("バックアップ・復元")
        self.resize(760, 580)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("共通設定 DB と登録アプリ DB のバックアップ・復元を行います。"))
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        if restore_only_reason is not None:
            self.status_label.setText(
                f"DB 状態に問題があります。バックアップ作成は無効です。\n{restore_only_reason}"
            )
            layout.addWidget(self.status_label)

        self.backup_button = QPushButton("ZIP バックアップを保存")
        self.backup_button.setEnabled(restore_only_reason is None)
        layout.addWidget(self.backup_button)

        layout.addWidget(QLabel("復元元 ZIP または旧検針 DB (.db)"))
        source_row = QHBoxLayout()
        self.source_edit = QLineEdit(self)
        self.source_edit.setObjectName("bundleRestoreSource")
        self.source_edit.setPlaceholderText("バックアップ ZIP または旧検針 DB のパス")
        self.browse_button = QPushButton("参照", self)
        source_row.addWidget(self.source_edit, stretch=1)
        source_row.addWidget(self.browse_button)
        layout.addLayout(source_row)

        self.inspect_button = QPushButton("復元候補を検査", self)
        layout.addWidget(self.inspect_button)
        layout.addWidget(QLabel("検査結果と警告"))
        self.preview_text = QPlainTextEdit(self)
        self.preview_text.setObjectName("bundleRestorePreview")
        self.preview_text.setReadOnly(True)
        layout.addWidget(self.preview_text, stretch=1)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.restore_button = QPushButton("内容を確認して復元", self)
        self.restore_button.setEnabled(False)
        self.close_button = QPushButton("閉じる", self)
        buttons.addWidget(self.restore_button)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        self.backup_button.clicked.connect(lambda: self._run_guarded(self._save_backup))
        self.browse_button.clicked.connect(lambda: self._run_guarded(self._choose_source))
        self.inspect_button.clicked.connect(lambda: self._run_guarded(self._inspect_source))
        self.source_edit.textChanged.connect(self._source_changed)
        self.restore_button.clicked.connect(lambda: self._run_guarded(self._confirm_restore))
        self.close_button.clicked.connect(self.close)

    def _run_guarded(self, operation: Callable[[], None]) -> None:
        try:
            operation()
        except CommonSettingsError as error:
            QMessageBox.warning(self, "バックアップ・復元", str(error))
        except Exception:
            logger.exception("バックアップ・復元の処理に失敗しました")
            QMessageBox.critical(
                self,
                "バックアップ・復元",
                "予期しないエラーが発生しました。詳細はログを確認してください。",
            )

    def _source_changed(self, _text: str) -> None:
        self._run_guarded(self._discard_preview)

    def _set_busy(self, busy: bool) -> None:
        self.backup_button.setEnabled(not busy and not self._restore_only)
        self.source_edit.setEnabled(not busy)
        self.browse_button.setEnabled(not busy)
        self.inspect_button.setEnabled(not busy)
        self.restore_button.setEnabled(not busy and self._session is not None)
        self.close_button.setEnabled(not busy)
        if busy:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        else:
            QApplication.restoreOverrideCursor()

    def _save_backup(self) -> None:
        if self._restore_only:
            raise BackupBundleError("DB 異常時はバックアップを作成できません。")
        default_path = self._service.backup_root / self._service.default_backup_filename()
        selected, _ = QFileDialog.getSaveFileName(
            self,
            "ZIP バックアップを保存",
            str(default_path),
            "ZIP バックアップ (*.zip);;すべてのファイル (*)",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not selected:
            return
        path = Path(selected)
        if not path.suffix:
            path = path.with_suffix(".zip")
        if path.suffix.lower() != ".zip":
            raise BackupBundleError("バックアップの保存先には ZIP ファイルを指定してください。")
        self._set_busy(True)
        try:
            self._service.create_user_backup(path)
        finally:
            self._set_busy(False)
        QMessageBox.information(self, "バックアップ", f"ZIP を保存しました。\n{path}")

    def _discard_preview(self) -> None:
        session = self._session
        self._session = None
        self.preview_text.clear()
        self.restore_button.setEnabled(False)
        if session is not None:
            self._service.discard_preview(session)

    def _choose_source(self) -> None:
        self._discard_preview()
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "復元元 ZIP または旧検針 DB を選択",
            self.source_edit.text() or "",
            "バックアップ・復元元 (*.zip *.db);;ZIP バックアップ (*.zip);;"
            "旧検針 DB (*.db);;すべてのファイル (*)",
        )
        if selected:
            self.source_edit.setText(selected)

    def _inspect_source(self) -> None:
        self._discard_preview()
        source_text = self.source_edit.text().strip()
        if not source_text:
            raise BackupBundleError("復元元の ZIP または旧検針 DB を選択してください。")
        source = Path(source_text)
        source_kind = classify_restore_source(source)
        if self._restore_only and source_kind == "legacy_database":
            raise BackupBundleError(
                "DB 異常時は共通 DB・業務日誌 DB と既存の登録アプリ DB を含む "
                "完全なバックアップ ZIP のみ復元できます。"
            )
        if source_kind == "legacy_database":
            wizard = LegacyRestoreDialog(
                self._service,
                source,
                request_restore=self._request_restore,
                parent=self,
            )
            wizard.exec()
            return
        self._set_busy(True)
        try:
            try:
                session = self._service.prepare_restore(source)
            except BundleLineageChoiceRequired as error:
                lineage_choice = self._choose_bundle_lineage(error)
                if lineage_choice is None:
                    return
                session = self._service.prepare_restore(
                    source,
                    lineage_choice=(
                        error.database_id,
                        lineage_choice,
                        error.archive_sha256,
                    ),
                )
        finally:
            self._set_busy(False)
        if self._restore_only and (
            self._restore_only_required_database_ids is None
            or set(session.preview.replacement_database_ids)
            != set(self._restore_only_required_database_ids)
        ):
            self._service.discard_preview(session)
            raise BackupBundleError(
                "DB 異常時は共通 DB・業務日誌 DB と既存の登録アプリ DB を含む "
                "完全なバックアップ ZIP のみ復元できます。"
            )
        self._session = session
        preview = session.preview
        rows: list[str] = [
            f"種別: {'利用者用' if preview.kind == 'user' else '自動保全'}",
            f"作成時刻 (UTC): {preview.created_at}",
            f"アプリ版: {preview.app_version}",
            f"ZIP SHA-256: {preview.archive_sha256}",
            "",
        ]
        rows.extend(
            f"系統 UUID を付与: {database_id} → {series_id}"
            for database_id, series_id in preview.lineage_assignments
        )
        if preview.lineage_assignments:
            rows.append("")
        for database in preview.databases:
            action = "置換" if database.will_replace else "保持"
            rows.extend(
                [
                    f"{database.database_id}: {action}",
                    f"  スキーマ: v{database.source_schema_version} → "
                    f"v{database.candidate_schema_version}",
                    f"  サイズ: {database.size} bytes",
                ]
            )
            rows.extend(f"  {table}: {count} 件" for table, count in database.record_counts)
            rows.extend(f"  警告: {warning}" for warning in database.warnings)
        destination = self._service.automatic_backup_destination(session)
        rows.extend(
            [
                "",
                f"自動保全先: {destination if destination is not None else '作成しません'}",
                "復元後はアプリを再起動します。",
            ]
        )
        self.preview_text.setPlainText("\n".join(rows))
        self.restore_button.setEnabled(True)

    def _choose_bundle_lineage(
        self, error: BundleLineageChoiceRequired
    ) -> Literal["same", "separate"] | None:
        message = (
            f"{error.database_id} のバックアップには系統 UUID がありません。\n"
            "同一系統か別系統かを自動判定できません。"
        )
        if error.current_lineage_id is not None:
            message += f"\n現行系統 UUID: {error.current_lineage_id}"
        box = QMessageBox(self)
        box.setWindowTitle("復元する系統の確認")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(message)
        same_button = None
        if error.current_lineage_id is not None:
            same_button = box.addButton("同じ系統として復元", QMessageBox.ButtonRole.AcceptRole)
        separate_button = box.addButton("別系統として復元", QMessageBox.ButtonRole.DestructiveRole)
        cancel_button = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is same_button and same_button is not None:
            return "same"
        if clicked is separate_button:
            return "separate"
        return None

    def _confirm_restore(self) -> None:
        session = self._session
        if session is None:
            raise BackupBundleError("復元候補を検査してください。")
        preview = session.preview
        destination = self._service.automatic_backup_destination(session)
        replacements = "、".join(preview.replacement_database_ids)
        preserved = "、".join(preview.preserved_database_ids) or "なし"
        lineage_assignments = (
            "\n".join(
                f"{database_id}: {series_id}"
                for database_id, series_id in preview.lineage_assignments
            )
            or "なし"
        )
        answer = QMessageBox.question(
            self,
            "復元の最終確認",
            f"置換する DB: {replacements}\n"
            f"置換しない DB: {preserved}\n"
            f"系統 UUID を付与する DB: {lineage_assignments}\n"
            f"自動保全先: {destination if destination is not None else '作成しません'}\n\n"
            "復元を確定するとアプリを終了し、共通入口から再起動します。\n"
            "復元を実行しますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self._discard_preview()
            return
        self._request_restore(session)
        self._session = None
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        try:
            self._discard_preview()
        except Exception:
            logger.exception("復元候補を破棄できませんでした")
            event.ignore()
            return
        super().closeEvent(event)


class LegacyRestoreDialog(QDialog):
    def __init__(
        self,
        service: BackupRestoreService,
        source: Path,
        *,
        request_restore: Callable[[RestoreSession], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._source = source
        self._request_restore = request_restore
        self._context = service.inspect_legacy_restore_source(source)
        self._session: LegacyRestoreSession | None = None
        self.setWindowTitle("旧検針 DB の復元")
        self.resize(900, 600)

        layout = QVBoxLayout(self)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.pages = QStackedWidget(self)
        layout.addWidget(self.pages, stretch=1)
        self._create_series_page()
        self._create_staff_page()
        self._create_timezone_page()
        self._create_final_page()

        buttons = QDialogButtonBox(self)
        self.previous_button = buttons.addButton("戻る", QDialogButtonBox.ButtonRole.ActionRole)
        self.next_button = buttons.addButton("次へ", QDialogButtonBox.ButtonRole.ActionRole)
        self.restore_button = buttons.addButton(
            "復元を実行", QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.cancel_button = buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        self.restore_button.setEnabled(False)
        layout.addWidget(buttons)
        self.previous_button.clicked.connect(self._previous)
        self.next_button.clicked.connect(lambda: self._run_guarded(self._next))
        self.restore_button.clicked.connect(lambda: self._run_guarded(self._confirm))
        self.cancel_button.clicked.connect(self.reject)
        self.series_combo.currentIndexChanged.connect(self._series_changed)
        self._show_page(0)

    def _create_series_page(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("復元元を現行と同じ系統として扱うか選択してください。"))
        self.series_combo = QComboBox(page)
        self.series_combo.addItem("系統の扱いを選択", None)
        if self._context.current_series_id is not None:
            self.series_combo.addItem("同じ系統として復元", "same")
        self.series_combo.addItem("別系統として復元", "separate")
        layout.addWidget(self.series_combo)
        layout.addStretch()
        self.pages.addWidget(page)

    def _create_staff_page(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.addWidget(
            QLabel(
                "旧担当者ごとに対応付けまたは新規追加を選びます。"
                "担当者名が一致しても自動では選択されません。"
            )
        )
        self.staff_table = QTableWidget(page)
        self.staff_table.setObjectName("legacyRestoreStaffTable")
        self.staff_table.setColumnCount(7)
        self.staff_table.setHorizontalHeaderLabels(
            ["旧 ID", "旧氏名", "状態", "参照件数", "照合先", "新規氏名", "理由"]
        )
        self.staff_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.staff_table)
        self.pages.addWidget(page)

    def _create_timezone_page(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        self.timezone_label = QLabel(page)
        self.timezone_label.setWordWrap(True)
        layout.addWidget(self.timezone_label)
        self.timezone_checkbox = QCheckBox("旧 DB の業務タイムゾーンを採用する", page)
        layout.addWidget(self.timezone_checkbox)
        layout.addStretch()
        self.pages.addWidget(page)
        self.timezone_checkbox.toggled.connect(self._timezone_changed)

    def _create_final_page(self) -> None:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        self.final_preview = QPlainTextEdit(page)
        self.final_preview.setObjectName("legacyRestorePreview")
        self.final_preview.setReadOnly(True)
        layout.addWidget(self.final_preview)
        self.pages.addWidget(page)

    def _run_guarded(self, operation: Callable[[], None]) -> None:
        try:
            operation()
        except CommonSettingsError as error:
            self.status_label.setText(str(error))
            QMessageBox.warning(self, "旧検針 DB の復元", str(error))
        except Exception:
            logger.exception("旧検針 DB の復元処理に失敗しました")
            QMessageBox.critical(
                self,
                "旧検針 DB の復元",
                "予期しないエラーが発生しました。詳細はログを確認してください。",
            )

    def _series_choice(self) -> LegacySeriesChoice:
        choice = self.series_combo.currentData()
        if choice not in ("same", "separate"):
            raise LegacyRestorePlanError("系統の選択が不正です。")
        return choice

    def _populate_staff_table(self) -> None:
        choice = self._series_choice()
        unresolved = {
            staff.legacy_staff_id for staff in unresolved_legacy_staff(self._context, choice)
        }
        mapping: Mapping[int, str] = self._context.legacy_staff_id_map if choice == "same" else {}
        self.staff_table.setRowCount(len(self._context.legacy_staff))
        for row, staff in enumerate(self._context.legacy_staff):
            for column, value in enumerate(
                (
                    str(staff.legacy_staff_id),
                    staff.display_name,
                    "有効" if staff.is_active else "無効",
                    str(staff.correction_reference_count),
                )
            ):
                item = QTableWidgetItem(value)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.staff_table.setItem(row, column, item)
            resolution = QComboBox(self.staff_table)
            name_edit = QLineEdit(self.staff_table)
            name_edit.setPlaceholderText("追加する担当者名")
            reason = QTableWidgetItem("")
            reason.setFlags(reason.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.staff_table.setCellWidget(row, 4, resolution)
            self.staff_table.setCellWidget(row, 5, name_edit)
            self.staff_table.setItem(row, 6, reason)
            if staff.legacy_staff_id not in unresolved:
                staff_id = mapping[staff.legacy_staff_id]
                common_staff = next(
                    item for item in self._context.common_staff if item.staff_id == staff_id
                )
                resolution.addItem(f"再利用: {common_staff.display_name}", staff_id)
                resolution.setEnabled(False)
                resolution.setToolTip(f"担当者 UUID: {staff_id}")
                name_edit.setEnabled(False)
            else:
                resolution.addItem("照合方法を選択", None)
                for common_staff in self._context.common_staff:
                    resolution.addItem(common_staff.display_name, common_staff.staff_id)
                    resolution.setItemData(
                        resolution.count() - 1,
                        f"担当者 UUID: {common_staff.staff_id}",
                        Qt.ItemDataRole.ToolTipRole,
                    )
                resolution.addItem("新規追加", "new")
                name_edit.setEnabled(False)

                def resolution_changed(
                    _index: int,
                    combo: QComboBox = resolution,
                    editor: QLineEdit = name_edit,
                ) -> None:
                    editor.setEnabled(combo.currentData() == "new")

                resolution.currentIndexChanged.connect(resolution_changed)
                resolution.currentIndexChanged.connect(self._staff_changed)
                name_edit.textChanged.connect(self._staff_changed)
            self.staff_table.setRowHeight(row, 34)

    def _staff_changed(self, *_args: object) -> None:
        if self._session is not None:
            self._discard_session()
        self._validate_staff_rows()
        self._update_navigation()

    def _series_changed(self, _index: int) -> None:
        if not hasattr(self, "staff_table"):
            return
        self._discard_session()
        if self.series_combo.currentData() not in ("same", "separate"):
            self.staff_table.setRowCount(0)
            self._update_navigation()
            return
        self._populate_staff_table()
        self._validate_staff_rows()
        self._update_navigation()

    def _validate_staff_rows(self) -> bool:
        choice = self._series_choice()
        unresolved = {
            staff.legacy_staff_id for staff in unresolved_legacy_staff(self._context, choice)
        }
        errors: dict[int, str] = {}
        selected_ids: dict[str, int] = {}
        if choice == "same":
            selected_ids.update(
                (staff_id, legacy_id)
                for legacy_id, staff_id in self._context.legacy_staff_id_map.items()
            )
        existing_names = {staff.display_name for staff in self._context.common_staff}
        new_names: dict[str, int] = {}
        for row, staff in enumerate(self._context.legacy_staff):
            if staff.legacy_staff_id not in unresolved:
                continue
            combo = self.staff_table.cellWidget(row, 4)
            name_edit = self.staff_table.cellWidget(row, 5)
            if not isinstance(combo, QComboBox) or not isinstance(name_edit, QLineEdit):
                errors[staff.legacy_staff_id] = "照合欄を読み取れません。"
                continue
            selection = combo.currentData()
            if selection is None:
                errors[staff.legacy_staff_id] = "照合方法を選択してください。"
            elif selection == "new":
                name = name_edit.text().strip()
                if not name:
                    errors[staff.legacy_staff_id] = "新規担当者名を入力してください。"
                elif name in existing_names:
                    errors[staff.legacy_staff_id] = "既存担当者と同名です。改名してください。"
                elif name in new_names:
                    errors[staff.legacy_staff_id] = "他の新規担当者と同名です。改名してください。"
                    errors[new_names[name]] = "他の新規担当者と同名です。改名してください。"
                else:
                    new_names[name] = staff.legacy_staff_id
            elif isinstance(selection, str):
                if selection in selected_ids:
                    errors[staff.legacy_staff_id] = "対応先が他の旧担当者と重複しています。"
                    previous_id = selected_ids[selection]
                    errors[previous_id] = "対応先が他の旧担当者と重複しています。"
                else:
                    selected_ids[selection] = staff.legacy_staff_id
            else:
                errors[staff.legacy_staff_id] = "照合方法が不正です。"

        for row, staff in enumerate(self._context.legacy_staff):
            item = self.staff_table.item(row, 6)
            if item is not None:
                item.setText(errors.get(staff.legacy_staff_id, ""))
        return not errors

    def _timezone_changed(self, _checked: bool) -> None:
        if self._session is not None:
            self._discard_session()
        self._update_navigation()

    def _show_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        self.previous_button.setEnabled(index > 0 and index < 3)
        self.next_button.setVisible(index < 3)
        self.restore_button.setVisible(index == 3)
        self.restore_button.setEnabled(index == 3 and self._session is not None)
        self._update_navigation()

    def _update_navigation(self) -> None:
        index = self.pages.currentIndex()
        if index == 1:
            self.next_button.setEnabled(self._validate_staff_rows())
        elif index == 2:
            self.next_button.setEnabled(
                self._context.business_date_dependencies is False
                and self.timezone_checkbox.isChecked()
            )
        elif index == 0:
            self.next_button.setEnabled(self.series_combo.currentData() in ("same", "separate"))
        else:
            self.next_button.setEnabled(True)

    def _next(self) -> None:
        page = self.pages.currentIndex()
        if page == 0:
            self._series_choice()
            self._show_page(1)
            return
        if page == 1:
            if not self._validate_staff_rows():
                return
            if self._context.legacy_timezone != self._context.current_timezone:
                self.timezone_label.setText(
                    f"現行: {self._context.current_timezone}\n"
                    f"旧 DB: {self._context.legacy_timezone}"
                )
                self.timezone_checkbox.setChecked(False)
                if self._context.business_date_dependencies is not False:
                    self.timezone_checkbox.setEnabled(False)
                    self.status_label.setText(
                        "業務日依存データがある、または判定できないため変更できません。"
                    )
                else:
                    self.timezone_checkbox.setEnabled(True)
                    self.status_label.clear()
                self._show_page(2)
            else:
                self._prepare_final_preview(confirm_timezone_change=False)
            return
        if page == 2:
            if self._context.business_date_dependencies is not False:
                raise LegacyRestorePlanError(
                    "業務日依存データがある、または判定できないためタイムゾーンを変更できません。"
                )
            if not self.timezone_checkbox.isChecked():
                raise LegacyRestorePlanError("旧 DB の業務タイムゾーンの採用を確認してください。")
            self._prepare_final_preview(confirm_timezone_change=True)

    def _staff_choices(self) -> tuple[MatchExistingStaff | AddNewStaff, ...]:
        choice = self._series_choice()
        unresolved = {
            staff.legacy_staff_id for staff in unresolved_legacy_staff(self._context, choice)
        }
        choices: list[MatchExistingStaff | AddNewStaff] = []
        for row, staff in enumerate(self._context.legacy_staff):
            if staff.legacy_staff_id not in unresolved:
                continue
            combo = self.staff_table.cellWidget(row, 4)
            name_edit = self.staff_table.cellWidget(row, 5)
            if not isinstance(combo, QComboBox) or not isinstance(name_edit, QLineEdit):
                raise LegacyRestorePlanError("担当者の照合欄が不正です。")
            selected = combo.currentData()
            if selected == "new":
                choices.append(AddNewStaff(staff.legacy_staff_id, name_edit.text()))
            elif isinstance(selected, str):
                choices.append(MatchExistingStaff(staff.legacy_staff_id, selected))
            else:
                raise LegacyRestorePlanError(
                    f"旧担当者 ID {staff.legacy_staff_id} の照合方法を選択してください。"
                )
        return tuple(choices)

    def _prepare_final_preview(self, *, confirm_timezone_change: bool) -> None:
        choices = LegacyRestoreChoices(
            self._series_choice(),
            self._staff_choices(),
            confirm_timezone_change=confirm_timezone_change,
        )
        plan = build_legacy_restore_plan(self._context, choices)
        self._discard_session()
        session = self._service.prepare_legacy_restore(self._source, plan)
        self._session = session
        preview = session.preview
        destination = self._service.automatic_backup_destination(session)
        lines = [
            f"旧 DB スキーマ: v{preview.source_schema_version}",
            f"旧 DB SHA-256: {preview.source_sha256}",
            f"旧タイムゾーン: {preview.source_timezone}",
            f"系統: {'同じ系統' if plan.series_choice == 'same' else '別系統'}",
            "",
            "担当者の照合:",
        ]
        for match in plan.staff_matches:
            disposition = {
                "reused": "再利用",
                "matched": "既存担当者へ対応付け",
                "added": "新規追加",
            }[match.disposition]
            lines.append(
                f"  旧 ID {match.legacy_staff_id}: {match.legacy_display_name} → "
                f"{disposition} (UUID: {match.common_staff_id})"
            )
        lines.extend(
            [
                "",
                f"置換する DB: {'、'.join(plan.replacement_database_ids)}",
                f"旧 DB の件数: {preview.source_record_counts}",
                f"自動保全先: {destination if destination is not None else '作成しません'}",
                "復元後は共通入口から再起動します。",
            ]
        )
        self.final_preview.setPlainText("\n".join(lines))
        self.status_label.clear()
        self._show_page(3)

    def _previous(self) -> None:
        page = self.pages.currentIndex()
        if page == 3:
            self._discard_session()
            self._show_page(
                2 if self._context.legacy_timezone != self._context.current_timezone else 1
            )
        elif page > 0:
            self._show_page(page - 1)

    def _discard_session(self) -> None:
        session = self._session
        self._session = None
        self.restore_button.setEnabled(False)
        self.final_preview.clear()
        if session is not None:
            self._service.discard_preview(session)

    def _confirm(self) -> None:
        session = self._session
        if session is None:
            raise BackupBundleError("旧 DB の復元プレビューを作成してください。")
        plan = session.preview.plan
        destination = self._service.automatic_backup_destination(session)
        answer = QMessageBox.question(
            self,
            "旧検針 DB の最終確認",
            f"置換する DB: {'、'.join(plan.replacement_database_ids)}\n"
            f"自動保全先: {destination if destination is not None else '作成しません'}\n\n"
            "復元を確定するとアプリを終了し、共通入口から再起動します。\n"
            "復元を実行しますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self._discard_session()
            return
        # 終了要求で reject が呼ばれても、ホストへ渡す候補は破棄しない。
        self._session = None
        self._request_restore(session)
        self.accept()

    def reject(self) -> None:
        try:
            self._discard_session()
        except Exception:
            logger.exception("旧復元候補を取消時に破棄できませんでした")
            QMessageBox.critical(
                self,
                "旧検針 DB の復元",
                "一時候補を破棄できませんでした。詳細はログを確認してください。",
            )
            return
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        try:
            self._discard_session()
        except Exception:
            logger.exception("旧復元候補を破棄できませんでした")
            event.ignore()
            return
        super().closeEvent(event)
