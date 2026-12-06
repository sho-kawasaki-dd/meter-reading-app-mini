from __future__ import annotations

from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import (
    ClientMeterItemRecord,
    ClientMeterSettings,
    MeterSettingsService,
)
from work_log_mini.core.errors import WorkLogError

_ITEM_ID_ROLE = Qt.ItemDataRole.UserRole
_PERMISSION_ROLE = Qt.ItemDataRole.UserRole


class MeterItemEditorDialog(QDialog):
    def __init__(
        self,
        settings: ClientMeterSettings,
        client_id: str,
        existing: ClientMeterItemRecord | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if settings.catalog is None or settings.description is None:
            raise ValueError("検針 DB の対象一覧がありません。")
        self._settings = settings
        self._client_id = client_id
        self._existing = existing
        self.setWindowTitle("検針の記載項目")

        self.target_type_combo = QComboBox(self)
        self.target_type_combo.addItem("測定定義", "definition")
        self.target_type_combo.addItem("集計式", "formula")
        self.target_combo = QComboBox(self)
        self.value_kind_combo = QComboBox(self)
        self.label_edit = QLineEdit(self)
        self.reading_days_checkbox = QCheckBox("検針日のみ表示", self)

        if existing is not None:
            self.target_type_combo.setCurrentIndex(
                self.target_type_combo.findData(existing.target_type)
            )
        self.target_type_combo.currentIndexChanged.connect(self._load_targets)
        self.target_combo.currentIndexChanged.connect(self._load_value_kinds)
        self._load_targets()
        if existing is not None:
            target_index = self.target_combo.findData(existing.target_id)
            if target_index >= 0:
                self.target_combo.setCurrentIndex(target_index)
            self.label_edit.setText(existing.label)
            self.reading_days_checkbox.setChecked(existing.show_on_reading_days_only)
        else:
            self.label_edit.setText("")

        form = QFormLayout()
        form.addRow("対象種別", self.target_type_combo)
        form.addRow("対象", self.target_combo)
        form.addRow("値の種類", self.value_kind_combo)
        form.addRow("日誌の表示名", self.label_edit)
        form.addRow("", self.reading_days_checkbox)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.resize(520, 200)

    def item(self, display_order: int) -> ClientMeterItemRecord:
        if self._settings.description is None:
            raise RuntimeError("検針 DB の系統情報がありません。")
        return ClientMeterItemRecord(
            item_id=self._existing.item_id if self._existing is not None else str(uuid4()),
            client_id=self._client_id,
            source_series_id=self._settings.description.source_series_id,
            target_type=str(self.target_type_combo.currentData()),
            target_id=str(self.target_combo.currentData()),
            value_kind=str(self.value_kind_combo.currentData()),
            show_on_reading_days_only=self.reading_days_checkbox.isChecked(),
            label=self.label_edit.text().strip(),
            display_order=display_order,
        )

    def _load_targets(self) -> None:
        catalog = self._settings.catalog
        if catalog is None:
            return
        target_type = self.target_type_combo.currentData()
        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        if target_type == "definition":
            for definition in catalog.definitions:
                status = "" if definition.is_active else " (無効)"
                self.target_combo.addItem(
                    f"{definition.display_name} — {definition.location_name} · "
                    f"{definition.unit} · {definition.purpose.value}{status}",
                    definition.measurement_definition_id,
                )
        else:
            for formula in catalog.formulas:
                status = ""
                if (
                    formula.versions
                    and not max(
                        formula.versions, key=lambda version: version.effective_from_date
                    ).is_active
                ):
                    status = " (無効)"
                self.target_combo.addItem(
                    f"{formula.display_name} · {formula.unit} · {formula.purpose.value}{status}",
                    formula.formula_id,
                )
        if self._existing is not None and self.target_type_combo.currentData() == (
            self._existing.target_type
        ):
            target_index = self.target_combo.findData(self._existing.target_id)
            if target_index < 0:
                self.target_combo.addItem(
                    f"{self._existing.target_id} (取得元で削除・無効化)",
                    self._existing.target_id,
                )
            self.target_combo.setCurrentIndex(self.target_combo.findData(self._existing.target_id))
        self.target_combo.blockSignals(False)
        self._load_value_kinds()

    def _load_value_kinds(self) -> None:
        catalog = self._settings.catalog
        if catalog is None:
            return
        target_type = self.target_type_combo.currentData()
        target_id = self.target_combo.currentData()
        non_daily = False
        if target_type == "definition":
            definition = next(
                (
                    item
                    for item in catalog.definitions
                    if item.measurement_definition_id == target_id
                ),
                None,
            )
            kinds = ["day_readings"]
            if definition is not None:
                if definition.calculation_method.value == "delta":
                    kinds[:0] = ["period_total", "daily_usage"]
                if (
                    definition.calculation_method.value == "raw_only"
                    and definition.value_schema.value == "decimal_string"
                ) or (
                    definition.calculation_method.value == "delta"
                    and definition.reading_cycle.value in {"daily_1x", "daily_2x", "daily_3x"}
                ):
                    kinds.extend(["period_max", "period_min"])
                non_daily = definition.reading_cycle.value not in {
                    "daily_1x",
                    "daily_2x",
                    "daily_3x",
                }
            elif self._existing is not None and self._existing.target_id == target_id:
                kinds = [self._existing.value_kind]
                non_daily = self._existing.show_on_reading_days_only
        else:
            kinds = ["period_total", "daily_usage"]
            formula = next(
                (item for item in catalog.formulas if item.formula_id == target_id),
                None,
            )
            if formula is not None and formula.cycle_group.value != "daily":
                non_daily = True
        self.value_kind_combo.blockSignals(True)
        current_kind = (
            self._existing.value_kind
            if self._existing is not None and self._existing.target_id == target_id
            else None
        )
        self.value_kind_combo.clear()
        labels = {
            "period_total": "期間使用量合計",
            "daily_usage": "当日使用量",
            "day_readings": "当日の実測値",
            "period_max": "月初〜対象業務日の最大値",
            "period_min": "月初〜対象業務日の最小値",
        }
        for kind in kinds:
            self.value_kind_combo.addItem(labels[kind], kind)
        if current_kind is not None:
            index = self.value_kind_combo.findData(current_kind)
            if index < 0:
                self.value_kind_combo.addItem(
                    f"{labels.get(current_kind, current_kind)} (既存設定)",
                    current_kind,
                )
                index = self.value_kind_combo.count() - 1
            self.value_kind_combo.setCurrentIndex(index)
        self.value_kind_combo.blockSignals(False)

        self.reading_days_checkbox.setEnabled(non_daily)
        if not non_daily:
            self.reading_days_checkbox.setChecked(False)
        elif self._existing is None:
            self.reading_days_checkbox.setChecked(True)

    def _accept_if_valid(self) -> None:
        if not self.label_edit.text().strip():
            QMessageBox.warning(self, "入力内容", "日誌に表示するラベルを入力してください。")
            return
        if self.target_combo.currentIndex() < 0 or self.value_kind_combo.currentIndex() < 0:
            QMessageBox.warning(self, "入力内容", "検針対象を選択してください。")
            return
        self.accept()


class MeterSettingsDialog(QDialog):
    def __init__(
        self,
        service: MeterSettingsService,
        client_id: str,
        client_name: str,
        client_is_active: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._client_id = client_id
        self._client_is_active = client_is_active
        self._settings = service.get_client_meter_settings(client_id)
        self._draft_permission_ids = {
            (item.source_series_id, item.measurement_definition_id)
            for item in self._settings.permissions
        }
        self.setWindowTitle("検針項目の設定")

        self.client_label = QLabel(f"対象クライアント: {client_name}", self)
        self.source_label = QLabel(self)
        self.source_label.setWordWrap(True)
        self.source_label.setTextFormat(Qt.TextFormat.PlainText)
        self.permission_purpose_combo = QComboBox(self)
        self.permission_purpose_combo.addItem("運用", "operational")
        self.permission_purpose_combo.addItem("請求", "billing")
        self.permission_purpose_combo.addItem("監査", "audit")
        self.permission_purpose_combo.addItem("すべて", "all")
        self.permission_table = QTableWidget(0, 5, self)
        self.permission_table.setHorizontalHeaderLabels(
            ["提出許可", "測定定義", "場所", "単位", "状態"]
        )
        self.permission_table.horizontalHeader().setStretchLastSection(True)
        self.permission_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.legacy_permission_list = QListWidget(self)
        self.remove_permission_button = QPushButton("選択した旧系統の許可を削除", self)
        self.item_table = QTableWidget(0, 5, self)
        self.item_table.setHorizontalHeaderLabels(
            ["対象・値の種類・表示順", "検針日のみ", "日誌の表示名", "purpose", "警告"]
        )
        self.item_table.horizontalHeader().setStretchLastSection(True)
        self.item_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.item_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.add_item_button = QPushButton("記載項目を追加", self)
        self.edit_item_button = QPushButton("編集", self)
        self.remove_item_button = QPushButton("削除", self)
        self.up_item_button = QPushButton("上へ", self)
        self.down_item_button = QPushButton("下へ", self)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.permission_purpose_combo.currentIndexChanged.connect(self._populate_permissions)
        self.permission_table.itemChanged.connect(self._permission_changed)
        self.item_table.itemChanged.connect(self._items_changed)
        self.remove_permission_button.clicked.connect(self._remove_legacy_permission)
        self.add_item_button.clicked.connect(self._add_item)
        self.edit_item_button.clicked.connect(self._edit_item)
        self.remove_item_button.clicked.connect(self._remove_item)
        self.up_item_button.clicked.connect(lambda: self._move_item(-1))
        self.down_item_button.clicked.connect(lambda: self._move_item(1))

        permission_controls = QHBoxLayout()
        permission_controls.addWidget(QLabel("purpose", self))
        permission_controls.addWidget(self.permission_purpose_combo)
        permission_controls.addStretch(1)
        item_controls = QHBoxLayout()
        for button in (
            self.add_item_button,
            self.edit_item_button,
            self.remove_item_button,
            self.up_item_button,
            self.down_item_button,
        ):
            item_controls.addWidget(button)
        item_controls.addStretch(1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self.save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.client_label)
        layout.addWidget(self.source_label)
        layout.addWidget(QLabel("提出許可 (測定定義)", self))
        layout.addWidget(
            QLabel(
                "共用設備の測定定義も、対象クライアントごとに提出許可が必要です。",
                self,
            )
        )
        layout.addLayout(permission_controls)
        layout.addWidget(self.permission_table)
        layout.addWidget(QLabel("取得元にない許可・別系統の許可", self))
        layout.addWidget(self.legacy_permission_list)
        layout.addWidget(self.remove_permission_button)
        layout.addWidget(QLabel("日誌に記載する項目", self))
        layout.addWidget(self.item_table)
        layout.addLayout(item_controls)
        layout.addWidget(self.status_label)
        layout.addWidget(buttons)
        self._populate()
        self.resize(920, 680)

    def _populate(self) -> None:
        settings = self._settings
        self.permission_table.blockSignals(True)
        self.permission_table.setRowCount(0)
        self.legacy_permission_list.clear()
        current_series = (
            settings.description.source_series_id if settings.description is not None else None
        )
        definitions = (
            {item.measurement_definition_id: item for item in settings.catalog.definitions}
            if settings.catalog is not None
            else {}
        )
        known_ids = {(current_series or "", definition_id) for definition_id in definitions}
        for definition in settings.catalog.definitions if settings.catalog is not None else ():
            if (
                self.permission_purpose_combo.currentData() != "all"
                and definition.purpose.value != self.permission_purpose_combo.currentData()
            ):
                continue
            key = (
                current_series or "",
                definition.measurement_definition_id,
            )
            row = self.permission_table.rowCount()
            self.permission_table.insertRow(row)
            allowed = QTableWidgetItem()
            allowed.setFlags(
                (allowed.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                & ~Qt.ItemFlag.ItemIsEditable
            )
            allowed.setCheckState(
                Qt.CheckState.Checked
                if key in self._draft_permission_ids
                else Qt.CheckState.Unchecked
            )
            allowed.setData(_PERMISSION_ROLE, key)
            self.permission_table.setItem(row, 0, allowed)
            for column, text in (
                (1, definition.display_name),
                (2, definition.location_name),
                (3, definition.unit),
            ):
                detail = QTableWidgetItem(text)
                detail.setFlags(detail.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.permission_table.setItem(row, column, detail)
            warning = "有効" if definition.is_active else "無効"
            permission_warning = next(
                (
                    message
                    for series_id, definition_id, message in settings.permission_warnings
                    if (series_id, definition_id) == key
                ),
                "",
            )
            self.permission_table.setItem(row, 4, QTableWidgetItem(permission_warning or warning))

        for permission in settings.permissions:
            key = (permission.source_series_id, permission.measurement_definition_id)
            if key in known_ids:
                continue
            definition = definitions.get(permission.measurement_definition_id)
            name = (
                definition.display_name
                if definition is not None
                else permission.measurement_definition_id
            )
            message = next(
                (
                    warning
                    for series_id, definition_id, warning in settings.permission_warnings
                    if (series_id, definition_id) == key
                ),
                (
                    "別系統"
                    if current_series and permission.source_series_id != current_series
                    else ""
                ),
            )
            item = QListWidgetItem(
                f"{name} — {permission.source_series_id} ({message or '取得元にありません'})"
            )
            item.setData(_PERMISSION_ROLE, key)
            self.legacy_permission_list.addItem(item)

        self.permission_table.blockSignals(False)
        if settings.description is None:
            message = settings.source_error or "検針 DB を利用できません。"
            self.source_label.setText(
                f"検針 DB の読取に失敗しました: {message}\n"
                "既存設定の閲覧・削除はできますが、対象の追加・編集はできません。"
            )
        else:
            self.source_label.setText(
                f"検針の系統: {settings.description.source_series_id}  "
                f"(スキーマ v{settings.description.schema_version})"
            )

        self._populate_items()
        self._set_editability()

    def _populate_permissions(self) -> None:
        self._populate()

    def _populate_items(self) -> None:
        self.item_table.blockSignals(True)
        self.item_table.setRowCount(0)
        warnings = dict(self._settings.item_warnings)
        catalog = self._settings.catalog
        definitions = (
            {item.measurement_definition_id: item for item in catalog.definitions}
            if catalog is not None
            else {}
        )
        formulas = (
            {item.formula_id: item for item in catalog.formulas} if catalog is not None else {}
        )
        for configured in self._settings.items:
            current_series_id = (
                self._settings.description.source_series_id
                if self._settings.description is not None
                else None
            )
            target = None
            if configured.source_series_id == current_series_id:
                target = (
                    definitions.get(configured.target_id)
                    if configured.target_type == "definition"
                    else formulas.get(configured.target_id)
                )
            target_name = (
                target.display_name
                if target is not None
                else f"{configured.target_id} (取得元にありません)"
            )
            row = self.item_table.rowCount()
            self.item_table.insertRow(row)
            target_item = QTableWidgetItem(f"{target_name} / {configured.value_kind}")
            target_item.setData(_ITEM_ID_ROLE, configured.item_id)
            target_item.setFlags(target_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.item_table.setItem(row, 0, target_item)
            reading_days = QTableWidgetItem()
            reading_days.setFlags(
                (reading_days.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                & ~Qt.ItemFlag.ItemIsEditable
            )
            reading_days.setCheckState(
                Qt.CheckState.Checked
                if configured.show_on_reading_days_only
                else Qt.CheckState.Unchecked
            )
            self.item_table.setItem(row, 1, reading_days)
            label_item = QTableWidgetItem(configured.label)
            self.item_table.setItem(row, 2, label_item)
            purpose = target.purpose.value if target is not None else configured.source_series_id
            purpose_item = QTableWidgetItem(purpose)
            purpose_item.setFlags(purpose_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.item_table.setItem(row, 3, purpose_item)
            warning_item = QTableWidgetItem(
                warnings.get(configured.item_id, "")
                or (
                    "別系統"
                    if self._settings.description is not None
                    and configured.source_series_id != self._settings.description.source_series_id
                    else ""
                )
            )
            warning_item.setFlags(warning_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.item_table.setItem(row, 4, warning_item)
            if (
                (
                    self._settings.description is not None
                    and configured.source_series_id != self._settings.description.source_series_id
                )
                or self._settings.catalog is None
                or self._settings.description is None
            ):
                label_item.setFlags(label_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                reading_days.setFlags(reading_days.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            elif configured.target_type == "formula":
                formula = formulas.get(configured.target_id)
                if formula is None or formula.cycle_group.value == "daily":
                    reading_days.setFlags(reading_days.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            else:
                definition = definitions.get(configured.target_id)
                if definition is None or definition.reading_cycle.value in {
                    "daily_1x",
                    "daily_2x",
                    "daily_3x",
                }:
                    reading_days.setFlags(reading_days.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
        self.item_table.blockSignals(False)

    def _permission_changed(self, item: QTableWidgetItem) -> None:
        key = item.data(_PERMISSION_ROLE)
        if not isinstance(key, tuple) or len(key) != 2:
            return
        permission = (str(key[0]), str(key[1]))
        if item.checkState() == Qt.CheckState.Checked:
            self._draft_permission_ids.add(permission)
        else:
            self._draft_permission_ids.discard(permission)

    def _items_changed(self, _item: QTableWidgetItem | None = None) -> None:
        existing = {item.item_id: item for item in self._settings.items}
        updated: list[ClientMeterItemRecord] = []
        for row in range(self.item_table.rowCount()):
            target_item = self.item_table.item(row, 0)
            reading_days = self.item_table.item(row, 1)
            label_item = self.item_table.item(row, 2)
            if target_item is None or reading_days is None or label_item is None:
                continue
            item_id = target_item.data(_ITEM_ID_ROLE)
            current = existing.get(item_id)
            if current is None:
                continue
            updated.append(
                ClientMeterItemRecord(
                    current.item_id,
                    current.client_id,
                    current.source_series_id,
                    current.target_type,
                    current.target_id,
                    current.value_kind,
                    reading_days.checkState() == Qt.CheckState.Checked,
                    label_item.text().strip(),
                    row,
                )
            )
        if len(updated) == self.item_table.rowCount():
            self._settings = ClientMeterSettings(
                self._settings.permissions,
                tuple(updated),
                self._settings.description,
                self._settings.catalog,
                self._settings.source_error,
                self._settings.item_warnings,
                self._settings.permission_warnings,
            )

    def _set_editability(self) -> None:
        has_catalog = self._settings.catalog is not None and self._settings.description is not None
        can_change = self._client_is_active
        self.permission_table.setEnabled(can_change and has_catalog)
        self.item_table.setEnabled(can_change)
        self.permission_purpose_combo.setEnabled(can_change and has_catalog)
        self.remove_permission_button.setEnabled(
            can_change and self.legacy_permission_list.count() > 0
        )
        self.add_item_button.setEnabled(can_change and has_catalog)
        self.edit_item_button.setEnabled(can_change and has_catalog)
        self.up_item_button.setEnabled(can_change and has_catalog)
        self.down_item_button.setEnabled(can_change and has_catalog)
        self.remove_item_button.setEnabled(can_change and (self.item_table.rowCount() > 0))
        if not can_change:
            if self.save_button is not None:
                self.save_button.setEnabled(False)
            self.status_label.setText("無効化済みクライアントは閲覧専用です。")
        elif not has_catalog:
            self.status_label.setText("検針 DB が読めないため、新規追加・編集はできません。")

    def _selected_item(self) -> ClientMeterItemRecord | None:
        row = self.item_table.currentRow()
        if row < 0:
            return None
        item = self.item_table.item(row, 0)
        if item is None:
            return None
        item_id = item.data(_ITEM_ID_ROLE)
        return next((entry for entry in self._settings.items if entry.item_id == item_id), None)

    def _add_item(self) -> None:
        self._items_changed()
        dialog = MeterItemEditorDialog(self._settings, self._client_id, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._settings = ClientMeterSettings(
                self._settings.permissions,
                self._settings.items + (dialog.item(len(self._settings.items)),),
                self._settings.description,
                self._settings.catalog,
                self._settings.source_error,
                self._settings.item_warnings,
                self._settings.permission_warnings,
            )
            self._populate_items()
            self.item_table.selectRow(self.item_table.rowCount() - 1)

    def _edit_item(self) -> None:
        self._items_changed()
        existing = self._selected_item()
        if existing is None or self._settings.description is None:
            return
        if existing.source_series_id != self._settings.description.source_series_id:
            QMessageBox.warning(self, "編集できません", "別系統の記載項目は編集できません。")
            return
        dialog = MeterItemEditorDialog(self._settings, self._client_id, existing, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        updated = dialog.item(existing.display_order)
        self._settings = ClientMeterSettings(
            self._settings.permissions,
            tuple(
                updated if item.item_id == existing.item_id else item
                for item in self._settings.items
            ),
            self._settings.description,
            self._settings.catalog,
            self._settings.source_error,
            self._settings.item_warnings,
            self._settings.permission_warnings,
        )
        self._populate_items()

    def _remove_item(self) -> None:
        self._items_changed()
        existing = self._selected_item()
        if existing is None:
            return
        if self._settings.catalog is None:
            answer = QMessageBox.question(
                self,
                "記載項目の削除",
                "検針 DB が読み取れないため、この記載項目を直ちに削除します。続行しますか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            try:
                self._service.delete_client_meter_item(self._client_id, existing.item_id)
            except WorkLogError as error:
                QMessageBox.warning(self, "削除できません", error.message)
                return
            self._settings = self._service.get_client_meter_settings(self._client_id)
        else:
            remaining = tuple(
                item for item in self._settings.items if item.item_id != existing.item_id
            )
            self._settings = ClientMeterSettings(
                self._settings.permissions,
                tuple(
                    ClientMeterItemRecord(
                        item.item_id,
                        item.client_id,
                        item.source_series_id,
                        item.target_type,
                        item.target_id,
                        item.value_kind,
                        item.show_on_reading_days_only,
                        item.label,
                        order,
                    )
                    for order, item in enumerate(remaining)
                ),
                self._settings.description,
                self._settings.catalog,
                self._settings.source_error,
                self._settings.item_warnings,
                self._settings.permission_warnings,
            )
        self._populate()

    def _remove_legacy_permission(self) -> None:
        selected = self.legacy_permission_list.currentItem()
        if selected is None or not self._client_is_active:
            return
        key = selected.data(_PERMISSION_ROLE)
        if not isinstance(key, tuple) or len(key) != 2:
            raise RuntimeError("提出許可の画面状態が不正です。")
        answer = QMessageBox.question(
            self,
            "提出許可の削除",
            "取得元にない、または別系統の提出許可を削除します。続行しますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._service.delete_client_meter_permission(self._client_id, str(key[0]), str(key[1]))
        except WorkLogError as error:
            QMessageBox.warning(self, "削除できません", error.message)
            return
        self._settings = self._service.get_client_meter_settings(self._client_id)
        self._draft_permission_ids = {
            (item.source_series_id, item.measurement_definition_id)
            for item in self._settings.permissions
        }
        self._populate()

    def _move_item(self, offset: int) -> None:
        self._items_changed()
        row = self.item_table.currentRow()
        target_row = row + offset
        if row < 0 or target_row < 0 or target_row >= self.item_table.rowCount():
            return
        current = list(self._settings.items)
        current[row], current[target_row] = current[target_row], current[row]
        self._settings = ClientMeterSettings(
            self._settings.permissions,
            tuple(
                ClientMeterItemRecord(
                    item.item_id,
                    item.client_id,
                    item.source_series_id,
                    item.target_type,
                    item.target_id,
                    item.value_kind,
                    item.show_on_reading_days_only,
                    item.label,
                    order,
                )
                for order, item in enumerate(current)
            ),
            self._settings.description,
            self._settings.catalog,
            self._settings.source_error,
            self._settings.item_warnings,
            self._settings.permission_warnings,
        )
        self._populate_items()
        self.item_table.selectRow(target_row)

    def _save(self) -> None:
        if not self._client_is_active:
            self.accept()
            return
        current_series = (
            self._settings.description.source_series_id
            if self._settings.description is not None
            else None
        )
        if current_series is None:
            self.accept()
            return
        selected_permission_keys = {
            (source_series_id, definition_id)
            for source_series_id, definition_id in self._draft_permission_ids
            if source_series_id == current_series
        }
        for row in range(self.permission_table.rowCount()):
            item = self.permission_table.item(row, 0)
            if item is None:
                continue
            key = item.data(_PERMISSION_ROLE)
            if isinstance(key, tuple) and len(key) == 2 and key[0] == current_series:
                if item.checkState() == Qt.CheckState.Checked:
                    selected_permission_keys.add((str(key[0]), str(key[1])))
                else:
                    selected_permission_keys.discard((str(key[0]), str(key[1])))
        updated_items: list[ClientMeterItemRecord] = []
        for row in range(self.item_table.rowCount()):
            target_item = self.item_table.item(row, 0)
            reading_days = self.item_table.item(row, 1)
            label_item = self.item_table.item(row, 2)
            if target_item is None or reading_days is None or label_item is None:
                raise RuntimeError("記載項目の画面状態が不正です。")
            item_id = target_item.data(_ITEM_ID_ROLE)
            existing = next(
                (entry for entry in self._settings.items if entry.item_id == item_id),
                None,
            )
            if existing is None:
                raise RuntimeError("記載項目が見つかりません。")
            updated_items.append(
                ClientMeterItemRecord(
                    existing.item_id,
                    existing.client_id,
                    existing.source_series_id,
                    existing.target_type,
                    existing.target_id,
                    existing.value_kind,
                    reading_days.checkState() == Qt.CheckState.Checked,
                    label_item.text().strip(),
                    row,
                )
            )
        try:
            self._service.save_client_meter_settings(
                self._client_id,
                current_series,
                [definition_id for _, definition_id in sorted(selected_permission_keys)],
                updated_items,
            )
        except WorkLogError as error:
            QMessageBox.warning(self, "設定を保存できません", error.message)
            return
        self.accept()
