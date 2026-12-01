from __future__ import annotations

from contextlib import closing
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from building_manager_mini.core.application_contracts import RegisteredDatabase
from building_manager_mini.core.backup_bundle import BackupBundleError
from building_manager_mini.core.backup_restore_service import BackupRestoreService
from building_manager_mini.db.backup_bundle import common_backup_database
from building_manager_mini.db.migrations import open_database, open_database_readonly
from building_manager_mini.entrypoint import create_backup_restore_service
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import validate_recovery_databases
from building_manager_mini.ui.backup_restore_dialog import BackupRestoreDialog


def _service(paths: AppPaths) -> BackupRestoreService:
    backup_databases = {"common": common_backup_database(paths.common_db_path)}
    recovery_databases = {"common": RegisteredDatabase(paths.common_db_path, _validate_common)}
    return create_backup_restore_service(
        paths,
        backup_databases,
        recovery_databases,
        business_date_dependencies={},
        skip_automatic_backup=lambda _snapshots: False,
        validate_set=lambda: validate_recovery_databases(recovery_databases),
        app_version="0.3.0",
    )


def _validate_common(path: Path) -> None:
    with closing(open_database_readonly(path)):
        pass


def test_dialog_saves_a_zip_and_only_offers_restore_when_database_state_is_abnormal(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir()
    paths.backup_root.mkdir()
    paths.common_db_path.parent.mkdir()
    with closing(open_database(paths.common_db_path)):
        pass
    destination = tmp_path / "user-backup.zip"
    messages: list[str] = []
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *_args, **_kwargs: (str(destination), ""),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda _parent, _title, text: messages.append(text),
    )
    requested: list[object] = []
    dialog = BackupRestoreDialog(
        _service(paths),
        request_restore=requested.append,
        restore_only_reason="移行状態が不整合です。",
    )

    assert not dialog.backup_button.isEnabled()
    assert dialog.inspect_button.isEnabled()
    dialog._save_backup()

    assert destination.is_file()
    assert messages == [f"ZIP を保存しました。\n{destination}"]
    dialog.close()


def test_dialog_rejects_single_database_restore(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir()
    paths.common_db_path.parent.mkdir()
    with closing(open_database(paths.common_db_path)):
        pass
    source = tmp_path / "meter_reading.db"
    source.touch()
    dialog = BackupRestoreDialog(
        _service(paths),
        request_restore=lambda _session: None,
    )
    dialog.source_edit.setText(str(source))

    with pytest.raises(BackupBundleError, match="単体 DB の復元は未対応"):
        dialog._inspect_source()

    dialog.close()
