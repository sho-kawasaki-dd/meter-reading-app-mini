from __future__ import annotations

import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QComboBox, QFileDialog, QLineEdit, QMessageBox

from building_manager_mini.core.application_contracts import RegisteredDatabase
from building_manager_mini.core.backup_bundle import (
    BundleDatabasePreview,
    BundleLineageChoiceRequired,
    BundleRestorePreview,
)
from building_manager_mini.core.backup_restore_service import (
    BackupRestoreService,
    BackupRestoreSession,
    LegacyRestorePlan,
    LegacyRestorePreview,
    LegacyRestoreResult,
    LegacyRestoreSession,
    RestoreSession,
)
from building_manager_mini.core.legacy_restore import (
    LegacyRestoreContext,
    LegacyStaffRecord,
)
from building_manager_mini.core.settings_contracts import Staff
from building_manager_mini.db.backup_bundle import common_backup_database
from building_manager_mini.db.migrations import open_database, open_database_readonly
from building_manager_mini.entrypoint import create_backup_restore_service
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import validate_recovery_databases
from building_manager_mini.ui.backup_restore_dialog import (
    BackupRestoreDialog,
    LegacyRestoreDialog,
)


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


def test_dialog_refuses_backup_creation_when_database_state_is_abnormal(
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
    warnings: list[str] = []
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
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    requested: list[object] = []
    dialog = BackupRestoreDialog(
        _service(paths),
        request_restore=requested.append,
        restore_only_reason="移行状態が不整合です。",
    )

    assert not dialog.backup_button.isEnabled()
    assert dialog.inspect_button.isEnabled()
    dialog._run_guarded(dialog._save_backup)

    assert not destination.exists()
    assert messages == []
    assert warnings == ["DB 異常時はバックアップを作成できません。"]
    dialog.close()


@pytest.mark.parametrize(
    ("database_ids", "accepted"),
    [
        (("common",), False),
        (("common", "work-log", "meter-reading"), True),
    ],
)
def test_restore_only_requires_a_complete_phase3_bundle(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    database_ids: tuple[str, ...],
    accepted: bool,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir()
    source = tmp_path / "restore.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("payload", "test")
    discarded: list[bool] = []
    session = BackupRestoreSession(
        BundleRestorePreview(
            kind="user",
            created_at="2026-12-01 00:00:00",
            app_version="0.3.0",
            databases=tuple(
                BundleDatabasePreview(
                    database_id=database_id,
                    source_schema_version=1,
                    candidate_schema_version=1,
                    size=1,
                    record_counts=(),
                    warnings=(),
                    will_replace=True,
                )
                for database_id in database_ids
            ),
            replacement_database_ids=database_ids,
            preserved_database_ids=(),
            will_create_automatic_backup=False,
            archive_sha256="a" * 64,
        ),
        operation_id="operation",
        _discard=lambda: discarded.append(True),
        _restore=lambda: pytest.fail("The dialog must not restore during inspection"),
    )
    service = BackupRestoreService(
        paths,
        {},
        skip_automatic_backup=lambda _items: False,
        create_backup=lambda *_args: None,
        prepare_restore=lambda *_args: session,
        app_version="0.3.0",
    )
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    dialog = BackupRestoreDialog(
        service,
        request_restore=lambda _session: None,
        restore_only_reason="DB の状態を確認できません。",
        restore_only_required_database_ids=frozenset({"common", "work-log", "meter-reading"}),
    )
    dialog.source_edit.setText(str(source))
    dialog._run_guarded(dialog._inspect_source)

    assert dialog.restore_button.isEnabled() is accepted
    assert warnings == (
        []
        if accepted
        else [
            "DB 異常時は共通 DB・業務日誌 DB と既存の登録アプリ DB を含む "
            "完全なバックアップ ZIP のみ復元できます。"
        ]
    )
    if accepted:
        dialog.close()
        assert discarded == [True]
    else:
        assert discarded == [True]
        dialog.close()


def test_restore_only_rejects_legacy_database_sources(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir()
    source = tmp_path / "legacy.db"
    source.write_bytes(b"SQLite format 3\x00")
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    dialog = BackupRestoreDialog(
        _service(paths),
        request_restore=lambda _session: None,
        restore_only_reason="DB の状態に異常があります。",
        restore_only_required_database_ids=frozenset({"common", "work-log"}),
    )
    dialog.source_edit.setText(str(source))
    dialog._run_guarded(dialog._inspect_source)

    assert warnings == [
        "DB 異常時は共通 DB・業務日誌 DB と既存の登録アプリ DB を含む "
        "完全なバックアップ ZIP のみ復元できます。"
    ]
    dialog.close()


def test_dialog_rejects_v7_single_database_restore_as_zip_only(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir()
    paths.backup_root.mkdir()
    source = tmp_path / "meter_reading.db"
    source.write_bytes(b"SQLite format 3\x00")
    service = BackupRestoreService(
        paths,
        {},
        skip_automatic_backup=lambda _items: False,
        create_backup=lambda *_args: None,
        prepare_restore=lambda *_args: pytest.fail("ZIP restore must not be prepared"),
        inspect_legacy_restore=lambda _source: pytest.fail("v7 source must not be inspected"),
        read_legacy_schema_version=lambda _source: 7,
        app_version="0.3.0",
    )
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    dialog = BackupRestoreDialog(
        service,
        request_restore=lambda _session: None,
    )
    dialog.source_edit.setText(str(source))
    dialog._run_guarded(dialog._inspect_source)

    assert warnings == ["単体復元の対象外です。v7 以降は ZIP を使用してください。"]

    dialog.close()


def test_uuidless_zip_restore_cancellation_discards_without_retry(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir()
    source = tmp_path / "uuidless.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("payload", "placeholder")
    attempts: list[tuple[object, ...]] = []

    def require_lineage(*args: object) -> BackupRestoreSession:
        attempts.append(args)
        raise BundleLineageChoiceRequired("meter-reading", "current-series", "a" * 64)

    service = BackupRestoreService(
        paths,
        {},
        skip_automatic_backup=lambda _items: False,
        create_backup=lambda *_args: None,
        prepare_restore=require_lineage,
        app_version="0.3.0",
    )
    monkeypatch.setattr(QMessageBox, "exec", lambda _box: 0)
    dialog = BackupRestoreDialog(service, request_restore=lambda _session: None)
    dialog.source_edit.setText(str(source))

    dialog._run_guarded(dialog._inspect_source)

    assert len(attempts) == 1
    assert dialog._session is None
    assert not dialog.restore_button.isEnabled()
    dialog.close()


def test_legacy_restore_discards_only_unconfirmed_preview(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir()
    source = tmp_path / "legacy.db"
    source.write_bytes(b"SQLite format 3\x00")
    existing = Staff("79a3d786-bb36-42fa-80ef-fef2d4d8c1f3", "既存担当", True, "")
    context = LegacyRestoreContext(
        legacy_staff=(
            LegacyStaffRecord(1, "旧担当", True, 2),
            LegacyStaffRecord(2, "旧担当二", False, 0),
        ),
        legacy_timezone="Asia/Tokyo",
        meter_database_exists=False,
        current_series_id=None,
        common_staff=(existing,),
        legacy_staff_id_map={},
        current_timezone="Asia/Tokyo",
        business_date_dependencies=False,
    )
    sessions: list[LegacyRestoreSession] = []
    discarded: list[bool] = []
    requested: list[RestoreSession] = []
    service = _service(paths)
    monkeypatch.setattr(service, "inspect_legacy_restore_source", lambda _source: context)

    def prepare(_source: Path, plan: LegacyRestorePlan) -> LegacyRestoreSession:
        preview = LegacyRestorePreview(
            source_schema_version=6,
            source_sha256="a" * 64,
            source_timezone="Asia/Tokyo",
            source_record_counts=(("planned_readings", 1),),
            plan=plan,
            will_create_automatic_backup=False,
        )
        session = LegacyRestoreSession(
            preview=preview,
            operation_id="legacy-operation",
            _discard=lambda: discarded.append(True),
            _restore=lambda: LegacyRestoreResult(None, None, "separate", 0),
        )
        sessions.append(session)
        return session

    monkeypatch.setattr(service, "prepare_legacy_restore", prepare)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.No,
    )

    def request_restore(session: RestoreSession) -> None:
        requested.append(session)
        dialog.reject()

    dialog = LegacyRestoreDialog(
        service,
        source,
        request_restore=request_restore,
    )

    assert dialog.series_combo.count() == 2
    assert not dialog.next_button.isEnabled()
    dialog.series_combo.setCurrentIndex(1)
    dialog._next()
    assert not dialog.next_button.isEnabled()
    resolution = dialog.staff_table.cellWidget(0, 4)
    second_resolution = dialog.staff_table.cellWidget(1, 4)
    assert isinstance(resolution, QComboBox) and isinstance(second_resolution, QComboBox)
    resolution.setCurrentIndex(1)
    second_resolution.setCurrentIndex(1)
    assert not dialog.next_button.isEnabled()
    first_reason = dialog.staff_table.item(0, 6)
    second_reason = dialog.staff_table.item(1, 6)
    assert first_reason is not None and second_reason is not None
    assert "重複" in first_reason.text()
    assert "重複" in second_reason.text()
    second_name = dialog.staff_table.cellWidget(1, 5)
    assert isinstance(second_name, QLineEdit)
    assert not second_name.isEnabled()
    second_resolution.setCurrentIndex(2)
    assert second_name.isEnabled()
    second_resolution.setCurrentIndex(1)
    assert not second_name.isEnabled()
    second_resolution.setCurrentIndex(2)
    second_name.setText("既存担当")
    assert not dialog.next_button.isEnabled()
    second_name.setText("新規担当")
    assert dialog.next_button.isEnabled()
    dialog._next()

    assert dialog.pages.currentIndex() == 3
    assert dialog.restore_button.isEnabled()
    assert "旧 ID 1" in dialog.final_preview.toPlainText()
    assert existing.staff_id in dialog.final_preview.toPlainText()
    dialog._confirm()

    assert discarded == [True]
    assert requested == []
    assert len(sessions) == 1

    dialog._previous()
    dialog._next()
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    dialog._confirm()

    assert requested == sessions[1:]
    assert discarded == [True]
    dialog.close()
