from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QKeyEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

type ApplicationChoice = tuple[str, str] | tuple[str, str, Path | None]

_TILE_COLUMNS = 3
_TILE_SIZE = QSize(176, 176)
_TILE_ICON_SIZE = QSize(112, 112)


def _normalize_choices(
    applications: Sequence[ApplicationChoice],
) -> list[tuple[str, str, Path | None]]:
    if not applications:
        raise ValueError("選択できるアプリがありません。")
    normalized: list[tuple[str, str, Path | None]] = []
    seen_ids: set[str] = set()
    for choice in applications:
        application_id, label = choice[0], choice[1]
        icon_path = choice[2] if len(choice) > 2 else None
        if not application_id or not label:
            raise ValueError("アプリ識別子と表示名は空にできません。")
        if application_id in seen_ids:
            raise ValueError(f"アプリ識別子が重複しています: {application_id}")
        seen_ids.add(application_id)
        normalized.append((application_id, label, icon_path))
    return normalized


class _ApplicationTile(QToolButton):
    def __init__(self, label: str, icon_path: Path | None, parent: QWidget) -> None:
        super().__init__(parent)
        self.setText(label)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setCheckable(True)
        self.setFixedSize(_TILE_SIZE)
        self.setIconSize(_TILE_ICON_SIZE)
        self.setToolTip(f"{label}を開く")
        if icon_path is not None:
            icon = QIcon(str(icon_path))
            if not icon.isNull():
                self.setIcon(icon)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return
        super().keyPressEvent(event)


class ApplicationSelectionWidget(QWidget):
    open_requested = Signal(str)
    common_settings_requested = Signal()
    backup_restore_requested = Signal()

    def __init__(
        self,
        applications: Sequence[ApplicationChoice],
        *,
        last_application: str | None = None,
    ) -> None:
        super().__init__()
        choices = _normalize_choices(applications)

        self._tiles: dict[str, _ApplicationTile] = {}
        self._tile_group = QButtonGroup(self)
        self._tile_group.setExclusive(True)
        tile_grid = QGridLayout()
        tile_grid.setSpacing(16)
        for position, (application_id, label, icon_path) in enumerate(choices):
            tile = _ApplicationTile(label, icon_path, self)
            tile.clicked.connect(
                lambda _checked=False, selected=application_id: self.open_requested.emit(selected)
            )
            self._tile_group.addButton(tile)
            self._tiles[application_id] = tile
            tile_grid.addWidget(tile, position // _TILE_COLUMNS, position % _TILE_COLUMNS)
        initial = last_application if last_application in self._tiles else choices[0][0]
        self._tiles[initial].setChecked(True)
        self._tiles[initial].setFocus()

        tile_row = QHBoxLayout()
        tile_row.addStretch(1)
        tile_row.addLayout(tile_grid)
        tile_row.addStretch(1)

        self.common_settings_button = QPushButton("共通設定", self)
        self.common_settings_button.clicked.connect(self.common_settings_requested.emit)
        self.backup_restore_button = QPushButton("バックアップ・復元", self)
        self.backup_restore_button.clicked.connect(self.backup_restore_requested.emit)
        button_row = QHBoxLayout()
        button_row.addStretch(1)
        button_row.addWidget(self.common_settings_button)
        button_row.addWidget(self.backup_restore_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        title = QLabel("起動するアプリを選択してください。", self)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        layout.addLayout(tile_row)
        layout.addStretch(1)
        layout.addLayout(button_row)

    @property
    def application_buttons(self) -> dict[str, QToolButton]:
        return dict(self._tiles)

    @property
    def selected_application(self) -> str:
        for application_id, tile in self._tiles.items():
            if tile.isChecked():
                return application_id
        raise RuntimeError("選択中のアプリを確認できません。")

    def set_selected_application(self, application_id: str) -> None:
        tile = self._tiles.get(application_id)
        if tile is None:
            raise LookupError(f"未登録のアプリです: {application_id}")
        tile.setChecked(True)


class ApplicationSelectionDialog(QDialog):
    def __init__(
        self,
        applications: Sequence[ApplicationChoice],
        *,
        last_application: str | None = None,
    ) -> None:
        super().__init__()
        choices = _normalize_choices(applications)

        self.setWindowTitle("アプリを選択")
        self.application_combo = QComboBox(self)
        for application_id, label, _icon_path in choices:
            self.application_combo.addItem(label, application_id)
        if last_application is not None:
            index = self.application_combo.findData(last_application)
            if index >= 0:
                self.application_combo.setCurrentIndex(index)

        self.button_box = QDialogButtonBox(self)
        self.open_button = self.button_box.addButton("開く", QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel_button = self.button_box.addButton(
            "終了", QDialogButtonBox.ButtonRole.RejectRole
        )
        self.open_button.setDefault(True)
        self.button_box.accepted.connect(self.accept)
        self.button_box.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("起動するアプリを選択してください。", self))
        layout.addWidget(self.application_combo)
        layout.addWidget(self.button_box)

    @property
    def selected_application(self) -> str:
        selected = self.application_combo.currentData()
        if not isinstance(selected, str):
            raise RuntimeError("選択中のアプリを確認できません。")
        return selected


def select_application(
    applications: Sequence[ApplicationChoice],
    *,
    last_application: str | None = None,
) -> str | None:
    dialog = ApplicationSelectionDialog(
        applications,
        last_application=last_application,
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.selected_application
