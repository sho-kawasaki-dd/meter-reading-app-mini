from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from building_manager_mini.core.backup_bundle import BackupBundleError
from building_manager_mini.core.backup_restore_service import (
    BackupRestoreService,
    BackupRestoreSession,
    RestoreSession,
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
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._request_restore = request_restore
        self._session: BackupRestoreSession | None = None
        self._restore_only = restore_only_reason is not None
        self.setWindowTitle("バックアップ・復元")
        self.resize(760, 580)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("共通設定 DB と検針 DB のバックアップ・復元を行います。"))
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

        layout.addWidget(QLabel("復元元 ZIP"))
        source_row = QHBoxLayout()
        self.source_edit = QLineEdit(self)
        self.source_edit.setObjectName("bundleRestoreSource")
        self.source_edit.setPlaceholderText("バックアップ ZIP のパス")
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
            "復元元 ZIP を選択",
            self.source_edit.text() or "",
            "ZIP バックアップ (*.zip);;すべてのファイル (*)",
        )
        if selected:
            self.source_edit.setText(selected)

    def _inspect_source(self) -> None:
        self._discard_preview()
        source_text = self.source_edit.text().strip()
        if not source_text:
            raise BackupBundleError("復元元の ZIP を選択してください。")
        source = Path(source_text)
        if source.suffix.lower() != ".zip":
            raise BackupBundleError(
                "単体 DB の復元は未対応です。ZIP を選択してください。"
                "旧検針 DB v1〜v6 の単体復元は後続対応です。"
            )
        self._set_busy(True)
        try:
            session = self._service.prepare_restore(source)
        finally:
            self._set_busy(False)
        self._session = session
        preview = session.preview
        rows: list[str] = [
            f"種別: {'利用者用' if preview.kind == 'user' else '自動保全'}",
            f"作成時刻 (UTC): {preview.created_at}",
            f"アプリ版: {preview.app_version}",
            f"ZIP SHA-256: {preview.archive_sha256}",
            "",
        ]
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

    def _confirm_restore(self) -> None:
        session = self._session
        if session is None:
            raise BackupBundleError("復元候補を検査してください。")
        preview = session.preview
        destination = self._service.automatic_backup_destination(session)
        replacements = "、".join(preview.replacement_database_ids)
        preserved = "、".join(preview.preserved_database_ids) or "なし"
        answer = QMessageBox.question(
            self,
            "復元の最終確認",
            f"置換する DB: {replacements}\n"
            f"置換しない DB: {preserved}\n"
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
