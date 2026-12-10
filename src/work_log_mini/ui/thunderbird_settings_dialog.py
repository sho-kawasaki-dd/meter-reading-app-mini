from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import StaffRecord
from work_log_mini.mail_compose.thunderbird import ThunderbirdComposer
from work_log_mini.mail_compose.thunderbird_profile import ProfileError

logger = logging.getLogger(__name__)


class ThunderbirdSettingsDialog(QDialog):
    def __init__(
        self,
        composer: ThunderbirdComposer,
        executable: str | None,
        profile: str | None,
        staff: list[StaffRecord],
        selected_staff_id: str | None,
        save: Callable[[Path | None, Path | None], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._composer = composer
        self._save = save
        self.setWindowTitle("Thunderbird の設定")
        self.resize(700, 500)
        self.executable = QLineEdit(executable or "", self)
        self.profile = QLineEdit(profile or "", self)
        self.staff = QComboBox(self)
        self._staff = staff
        for item in staff:
            self.staff.addItem(item.display_name, item.staff_id)
        self.staff.setCurrentIndex(self.staff.findData(selected_staff_id))
        self.executable_status = QLabel(self)
        self.profile_status = QLabel(self)
        self.sender_status = QLabel(self)
        for label in (self.executable_status, self.profile_status, self.sender_status):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
        self.identities = QListWidget(self)
        self.refresh_button = QPushButton("検出・差出人を確認", self)
        self.save_button = QPushButton("保存", self)
        self.cancel_button = QPushButton("取消", self)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        executable_row = QHBoxLayout()
        executable_row.addWidget(self.executable)
        browse_executable = QPushButton("参照", self)
        clear_executable = QPushButton("指定解除", self)
        executable_row.addWidget(browse_executable)
        executable_row.addWidget(clear_executable)
        form.addRow("実行ファイル (空欄は自動検出)", executable_row)
        profile_row = QHBoxLayout()
        profile_row.addWidget(self.profile)
        browse_profile = QPushButton("参照", self)
        clear_profile = QPushButton("指定解除", self)
        profile_row.addWidget(browse_profile)
        profile_row.addWidget(clear_profile)
        form.addRow("プロファイル (空欄は自動検出)", profile_row)
        form.addRow("送付担当者", self.staff)
        layout.addLayout(form)
        layout.addWidget(self.refresh_button)
        layout.addWidget(self.executable_status)
        layout.addWidget(self.profile_status)
        layout.addWidget(QLabel("選択プロファイルの ID (アドレス)", self))
        layout.addWidget(self.identities, 1)
        layout.addWidget(self.sender_status)
        layout.addWidget(self.save_button)
        layout.addWidget(self.cancel_button)
        browse_executable.clicked.connect(self._browse_executable)
        clear_executable.clicked.connect(self.executable.clear)
        browse_profile.clicked.connect(self._browse_profile)
        clear_profile.clicked.connect(self.profile.clear)
        self.refresh_button.clicked.connect(self._refresh)
        self.staff.currentIndexChanged.connect(self._refresh)
        self.executable.textChanged.connect(self._invalidate)
        self.profile.textChanged.connect(self._invalidate)
        self.save_button.clicked.connect(self._save_settings)
        self.cancel_button.clicked.connect(self.reject)
        self._refresh()

    def _invalidate(self) -> None:
        self.executable_status.setText("指定が変更されました。検出を再確認してください。")
        self.profile_status.clear()
        self.sender_status.clear()
        self.identities.clear()

    def _paths(self) -> tuple[Path | None, Path | None]:
        executable = self.executable.text().strip()
        profile = self.profile.text().strip()
        return Path(executable) if executable else None, Path(profile) if profile else None

    def _browse_executable(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Thunderbird を選択", "", "実行ファイル (*.exe)"
        )
        if path:
            self.executable.setText(path)
            self._refresh()

    def _browse_profile(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "プロファイルを選択")
        if path:
            self.profile.setText(path)
            self._refresh()

    def _refresh(self, _index: int = -1) -> None:
        executable, profile = self._paths()
        composer = self._composer.configured(executable, profile)
        detected = composer.executable_path()
        self.executable_status.setText(
            "Thunderbird 連携は Windows 以外に対応していません。"
            if not composer.is_supported()
            else f"実行ファイル: {detected}"
            if detected
            else "Thunderbird を検出できません。"
        )
        self.identities.clear()
        try:
            resolved = composer.profile_path()
            self.profile_status.setText(f"プロファイル: {resolved}")
            self.identities.addItems(composer.identity_addresses())
        except ProfileError as error:
            self.profile_status.setText(str(error))
        staff_id = self.staff.currentData()
        staff = next((item for item in self._staff if item.staff_id == staff_id), None)
        if staff is None or not staff.sender_address:
            self.sender_status.setText("差出人アドレスを共通設定で登録してください。")
        else:
            verification = composer.verify_sender(staff.sender_address)
            self.sender_status.setText(
                "差出人と一致する ID があります。"
                if verification.failure is None and verification.identity_address is not None
                else (
                    "差出人と一致する ID を確認できません。"
                    "実行ファイル・プロファイルを確認してください。"
                )
            )

    def _save_settings(self) -> None:
        executable, profile = self._paths()
        composer = self._composer.configured(executable, profile)
        if executable is not None and composer.executable_path() is None:
            QMessageBox.warning(self, "保存できません", "実行ファイルの指定が不正です。")
            return
        if profile is not None:
            try:
                composer.profile_path()
            except ProfileError as error:
                QMessageBox.warning(self, "保存できません", str(error))
                return
        try:
            self._save(executable, profile)
        except Exception:
            logger.error("Thunderbird の設定を保存できませんでした")
            QMessageBox.critical(self, "保存できません", "Thunderbird の設定を保存できません。")
            return
        self.accept()
